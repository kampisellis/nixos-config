"""Batch management, TSV atomic updates, crate validation, and undo inspection."""

from __future__ import annotations

import datetime
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from ..config import ADD_TSV_FIELDS, PRUNE_TSV_FIELDS, TIER_C_CRATES, Settings
from .catalog import load_crates_schema
from .tsv_io import read_tsv, write_tsv
from .wishlist import read_backlog

BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,23}$")


def validate_batch_id(batch_id: str) -> str:
    bid = (batch_id or "").strip()
    if not BATCH_ID_RE.match(bid):
        raise ValueError("Μη έγκυρο Batch ID (επιτρέπονται 1–24 χαρακτήρες: A-Z, 0-9, _, -).")
    return bid


def validate_batch_crates(settings: Settings, crates: list[str]) -> list[str]:
    """Validate 1..5 crates against crates_schema.json and hard-reject any Tier C crate."""
    cleaned = [c.strip().strip("/") for c in crates if c and c.strip()]
    # Deduplicate preserving order
    unique: list[str] = []
    for c in cleaned:
        if c not in unique:
            unique.append(c)
    if not (1 <= len(unique) <= 5):
        raise ValueError("Επίλεξε από 1 έως 5 φακέλους (crates) ανά batch.")
    known = {c["crate_rel"] for c in load_crates_schema(settings)}
    for cr in unique:
        if cr not in known:
            raise ValueError(f"Άγνωστος φάκελος εκτός crates_schema.json: {cr}")
        if cr in TIER_C_CRATES:
            raise ValueError(f"Ο φάκελος '{cr}' είναι Tier C (σκληρά κλειδωμένος για auto-curation).")
    return unique


def suggest_next_batch_id(settings: Settings) -> str:
    existing = set()
    if settings.curation_dir.is_dir():
        existing = {p.name for p in settings.curation_dir.iterdir() if p.is_dir()}
    n = 1
    while f"B{n}" in existing:
        n += 1
    return f"B{n}"


def _read_undo_info(settings: Settings, batch_id: str) -> dict:
    manifest_path = settings.trash_pruned_root / batch_id / "undo_manifest.json"
    if not manifest_path.is_file():
        return {"exists": False, "restorable": 0, "restored": 0, "quarantine_until": ""}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = data.get("entries") or []
        restorable = [e for e in entries if not e.get("restored")]
        restored = [e for e in entries if e.get("restored")]
        q_dates = [str(e.get("quarantine_until") or "") for e in restorable if e.get("quarantine_until")]
        return {
            "exists": True,
            "restorable": len(restorable),
            "restored": len(restored),
            "quarantine_until": min(q_dates) if q_dates else "",
            "updated_at": str(data.get("updated_at") or ""),
        }
    except Exception:
        return {"exists": False, "restorable": 0, "restored": 0, "quarantine_until": ""}


def _infer_batch_crates(bdir: Path, batch_id: str, prune_rows: list[dict], add_rows: list[dict], meta: dict) -> list[str]:
    if meta.get("crates"):
        return list(meta["crates"])
    crates_set: list[str] = []
    for r in prune_rows:
        cr = r.get("crate_rel", "")
        if cr and cr not in crates_set:
            crates_set.append(cr)
    for r in add_rows:
        cr = r.get("target_crate", "")
        if cr and cr not in crates_set:
            crates_set.append(cr)
    if not crates_set:
        idx_path = bdir / f"{batch_id}_global_index.json"
        if idx_path.is_file():
            try:
                crates_set = list(json.loads(idx_path.read_text(encoding="utf-8")).get("crates_exported") or [])
            except Exception:
                pass
    return crates_set


def list_batches(settings: Settings) -> list[dict]:
    """List all curation batches under _tools/curation/ with summary stats."""
    if not settings.curation_dir.is_dir():
        return []
    backlog = read_backlog(settings)
    bl_by_batch: dict[str, Counter] = defaultdict(Counter)
    for b in backlog:
        bl_by_batch[b.get("batch_id", "")][b.get("status", "")] += 1

    batches: list[dict] = []
    for entry in sorted(settings.curation_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        bid = entry.name
        prune_rows = read_tsv(entry / f"{bid}_prune.tsv")
        add_rows = read_tsv(entry / f"{bid}_add.tsv")
        rej_rows = read_tsv(entry / f"{bid}_rejected_adds.tsv")
        meta_path = entry / f"{bid}_meta.json"
        meta = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}

        origin = "Auto-Rules" if meta.get("origin") == "ui_auto" else "Agent-curated"
        prune_marked = sum(1 for r in prune_rows if (r.get("decision") or "").upper() == "PRUNE")
        add_marked = sum(1 for r in add_rows if (r.get("decision") or "").upper() == "ADD")
        bl_c = dict(bl_by_batch.get(bid, Counter()))
        undo = _read_undo_info(settings, bid)
        has_summary = (entry / f"{bid}_summary.md").is_file()
        crates = _infer_batch_crates(entry, bid, prune_rows, add_rows, meta)

        pending_cnt = bl_c.get("PENDING", 0) + bl_c.get("IN_WISHLIST", 0)
        completed_cnt = bl_c.get("COMPLETED", 0)
        stalled_cnt = bl_c.get("STALLED", 0)
        if pending_cnt > 0:
            status = "Draining"
        elif (completed_cnt + stalled_cnt) > 0 or undo["exists"]:
            status = "Completed" if pending_cnt == 0 and (completed_cnt + stalled_cnt) > 0 else "Applied"
        else:
            status = "Draft"

        batches.append({
            "batch_id": bid,
            "origin": origin,
            "crates": crates,
            "prune_total": len(prune_rows),
            "prune_marked": prune_marked,
            "add_total": len(add_rows),
            "add_marked": add_marked,
            "rejected_total": len(rej_rows),
            "backlog_counts": {
                "PENDING": bl_c.get("PENDING", 0),
                "IN_WISHLIST": bl_c.get("IN_WISHLIST", 0),
                "COMPLETED": completed_cnt,
                "STALLED": stalled_cnt,
            },
            "undo": undo,
            "has_summary": has_summary,
            "status": status,
            "mtime": datetime.datetime.fromtimestamp(entry.stat().st_mtime).isoformat(timespec="seconds"),
        })
    return batches


def get_batch_detail(settings: Settings, batch_id: str) -> dict | None:
    """Load full curation detail (prune rows, add rows, rejected, summary, artist groups, undo)."""
    bid = validate_batch_id(batch_id)
    bdir = settings.curation_dir / bid
    if not bdir.is_dir():
        return None

    prune_rows = read_tsv(bdir / f"{bid}_prune.tsv")
    add_rows = read_tsv(bdir / f"{bid}_add.tsv")
    rej_rows = read_tsv(bdir / f"{bid}_rejected_adds.tsv")
    summary_path = bdir / f"{bid}_summary.md"
    summary_md = summary_path.read_text(encoding="utf-8") if summary_path.is_file() else ""

    meta_path = bdir / f"{bid}_meta.json"
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    # Build artist grouping for Prune review
    artist_groups_map: dict[tuple[str, str], dict] = {}
    for r in prune_rows:
        cr = r.get("crate_rel", "")
        art = r.get("artist", "")
        key = (cr, art)
        grp = artist_groups_map.setdefault(key, {
            "crate_rel": cr,
            "artist": art,
            "total": 0,
            "coredj": 0,
            "catalog_keep": 0,
            "catalog_prune": 0,
        })
        grp["total"] += 1
        dec = (r.get("decision") or "KEEP").upper()
        if (r.get("tier") or "") == "CoreDJ":
            grp["coredj"] += 1
        elif dec == "PRUNE":
            grp["catalog_prune"] += 1
        else:
            grp["catalog_keep"] += 1

    artist_groups = sorted(
        artist_groups_map.values(),
        key=lambda g: (-g["catalog_prune"], -g["total"], g["artist"].casefold()),
    )

    backlog = [b for b in read_backlog(settings) if b.get("batch_id") == bid]
    bl_counts = dict(Counter(b.get("status", "") for b in backlog))
    undo = _read_undo_info(settings, bid)
    crates = _infer_batch_crates(bdir, bid, prune_rows, add_rows, meta)

    return {
        "batch_id": bid,
        "origin": "Auto-Rules" if meta.get("origin") == "ui_auto" else "Agent-curated",
        "crates": crates,
        "summary_md": summary_md,
        "prune_rows": prune_rows,
        "prune_total": len(prune_rows),
        "prune_marked": sum(1 for r in prune_rows if (r.get("decision") or "").upper() == "PRUNE"),
        "coredj_count": sum(1 for r in prune_rows if (r.get("tier") or "") == "CoreDJ"),
        "artist_groups": artist_groups,
        "add_rows": add_rows,
        "add_total": len(add_rows),
        "add_marked": sum(1 for r in add_rows if (r.get("decision") or "").upper() == "ADD"),
        "rejected_rows": rej_rows,
        "backlog_counts": bl_counts,
        "undo": undo,
    }


def _preserve_fields(rows: list[dict], default_fields: list[str]) -> list[str]:
    if not rows:
        return default_fields
    keys = list(rows[0].keys())
    return keys if keys else default_fields


def update_prune_decisions(
    settings: Settings,
    batch_id: str,
    updates: list[dict],
    allow_coredj_single: bool = False,
) -> dict:
    """Atomically toggle KEEP / PRUNE decisions in <batch>_prune.tsv."""
    bid = validate_batch_id(batch_id)
    prune_path = settings.curation_dir / bid / f"{bid}_prune.tsv"
    if not prune_path.is_file():
        raise FileNotFoundError(f"Δεν βρέθηκε {prune_path.name}")

    rows = read_tsv(prune_path)
    by_tid = {str(r.get("track_id", "")): r for r in rows}
    changed = 0
    protected_skipped = 0

    for upd in updates:
        tid = str(upd.get("track_id") or "").strip()
        dec = str(upd.get("decision") or "").strip().upper()
        if dec not in {"KEEP", "PRUNE"} or tid not in by_tid:
            continue
        row = by_tid[tid]
        is_core = (row.get("tier") or "") == "CoreDJ"
        if is_core and dec == "PRUNE" and not allow_coredj_single:
            protected_skipped += 1
            continue
        if (row.get("decision") or "").upper() != dec:
            row["decision"] = dec
            if upd.get("reason"):
                row["reason"] = str(upd["reason"]).strip()
            changed += 1

    if changed > 0:
        write_tsv(prune_path, _preserve_fields(rows, PRUNE_TSV_FIELDS), rows)

    return {
        "changed": changed,
        "protected_skipped": protected_skipped,
        "prune_marked": sum(1 for r in rows if (r.get("decision") or "").upper() == "PRUNE"),
        "total": len(rows),
    }


def update_prune_by_artist(
    settings: Settings,
    batch_id: str,
    crate_rel: str,
    artist: str,
    decision: str,
) -> dict:
    """Bulk-toggle KEEP / PRUNE for Catalog tracks of an artist in a crate (CoreDJ is NEVER flipped)."""
    bid = validate_batch_id(batch_id)
    dec = (decision or "").strip().upper()
    if dec not in {"KEEP", "PRUNE"}:
        raise ValueError("Μη έγκυρη απόφαση (KEEP/PRUNE).")

    prune_path = settings.curation_dir / bid / f"{bid}_prune.tsv"
    if not prune_path.is_file():
        raise FileNotFoundError(f"Δεν βρέθηκε {prune_path.name}")

    rows = read_tsv(prune_path)
    changed = 0
    protected = 0
    for r in rows:
        if r.get("crate_rel", "") != crate_rel or r.get("artist", "") != artist:
            continue
        if (r.get("tier") or "") == "CoreDJ":
            if dec == "PRUNE":
                protected += 1
            continue
        if (r.get("decision") or "").upper() != dec:
            r["decision"] = dec
            changed += 1

    if changed > 0:
        write_tsv(prune_path, _preserve_fields(rows, PRUNE_TSV_FIELDS), rows)

    return {
        "changed": changed,
        "protected_coredj": protected,
        "prune_marked": sum(1 for r in rows if (r.get("decision") or "").upper() == "PRUNE"),
    }


def update_add_decisions(
    settings: Settings,
    batch_id: str,
    updates: list[dict],
) -> dict:
    """Atomically toggle ADD / SKIP decisions in <batch>_add.tsv."""
    bid = validate_batch_id(batch_id)
    add_path = settings.curation_dir / bid / f"{bid}_add.tsv"
    if not add_path.is_file():
        raise FileNotFoundError(f"Δεν βρέθηκε {add_path.name}")

    rows = read_tsv(add_path)
    changed = 0
    for upd in updates:
        dec = str(upd.get("decision") or "").strip().upper()
        if dec not in {"ADD", "SKIP"}:
            continue
        idx = upd.get("index")
        target_row = None
        if isinstance(idx, int) and 0 <= idx < len(rows):
            target_row = rows[idx]
        else:
            art = str(upd.get("artist") or "").strip()
            tit = str(upd.get("title") or "").strip()
            tc = str(upd.get("target_crate") or "").strip()
            for r in rows:
                if r.get("artist", "") == art and r.get("title", "") == tit and (not tc or r.get("target_crate", "") == tc):
                    target_row = r
                    break
        if target_row is not None and (target_row.get("decision") or "").upper() != dec:
            target_row["decision"] = dec
            changed += 1

    if changed > 0:
        write_tsv(add_path, _preserve_fields(rows, ADD_TSV_FIELDS), rows)

    return {
        "changed": changed,
        "add_marked": sum(1 for r in rows if (r.get("decision") or "").upper() == "ADD"),
        "total": len(rows),
    }
