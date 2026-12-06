"""Unified download_queue operations via RO SQLite reads and dj-curate CLI subprocess writes."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path

from ..config import Settings, open_db_ro
from ..normalize import has_greek, is_needs_artist
from .catalog import get_crate_meta_map
from .tsv_io import atomic_write_text

BRACKET_HINT_RE = re.compile(r"^(.*?)\s*\[([^\]]+)\]\s*$")


@contextmanager
def _wishlist_flock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)


def _probe_flock_busy(lock_path: Path) -> bool:
    if not lock_path.exists():
        return False
    with open(lock_path, "a+", encoding="utf-8") as lockf:
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lockf, fcntl.LOCK_UN)
    return False


def parse_wishlist_items(settings: Settings) -> list[dict]:
    """Parse wishlist.md using the exact same line rules as dj_manager.parse_wishlist_items."""
    if not settings.wishlist_path.is_file():
        return []
    items: list[dict] = []
    for raw_line in settings.wishlist_path.read_text(encoding="utf-8").splitlines():
        raw = raw_line.strip()
        if not raw or raw.startswith("#") or " - " not in raw:
            continue
        main_part = raw
        hint_genre = ""
        hint_rhythm = ""
        m = BRACKET_HINT_RE.match(raw)
        if m:
            main_part = m.group(1).strip()
            inner = m.group(2).strip()
            if "|" in inner:
                hint_genre, hint_rhythm = [x.strip() for x in inner.split("|", 1)]
            else:
                hint_genre = inner
        artist, title = [x.strip() for x in main_part.split(" - ", 1)]
        if not is_needs_artist(artist) and title:
            items.append({
                "raw_line": raw,
                "artist": artist,
                "title": title,
                "genre": hint_genre,
                "rhythm": hint_rhythm,
                "language": "Ελληνικά" if (has_greek(artist) or has_greek(title)) else "Ξένα",
            })
    return items


def _subprocess_env(settings: Settings) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("DJ_AUDIO_ROOT", str(settings.audio_root))
    env.setdefault("DJ_TOOLS_DIR", str(settings.tools_dir))
    env.setdefault("DJ_DB_PATH", str(settings.db_path))
    return env


def _row_to_queue_dict(r: sqlite3.Row) -> dict[str, str]:
    attempts = int(r["attempts"] or 0)
    return {
        "id": str(r["id"]),
        "batch_id": str(r["batch_id"] or ""),
        "status": str(r["status"] or "PENDING"),
        "attempts": str(attempts),
        "runs_in_wishlist": str(attempts),
        "target_crate": str(r["target_crate"] or ""),
        "artist": str(r["artist"] or ""),
        "title": str(r["title"] or ""),
        "norm_key": str(r["norm_key"] or ""),
        "source": str(r["source"] or "curation"),
        "last_error": str(r["last_error"] or ""),
        "added_at": str(r["created_at"] or ""),
        "updated_at": str(r["updated_at"] or ""),
    }


def read_backlog(settings: Settings, batch: str = "", status: str = "") -> list[dict[str, str]]:
    if not settings.db_path.is_file():
        return []
    clauses: list[str] = []
    params: list[str] = []
    if batch:
        clauses.append("batch_id = ?")
        params.append(batch)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    conn = open_db_ro(settings.db_path)
    try:
        rows = conn.execute(
            f"""
            SELECT id, norm_key, artist, title, target_crate, batch_id, source,
                   status, attempts, last_error, created_at, updated_at
            FROM download_queue
            {where}
            ORDER BY CASE status WHEN 'PENDING' THEN 0 WHEN 'STALLED' THEN 1 ELSE 2 END, updated_at DESC, id DESC
            """,
            params,
        ).fetchall()
        return [_row_to_queue_dict(r) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def read_stalled(settings: Settings, batch: str = "") -> list[dict[str, str]]:
    return read_backlog(settings, batch=batch, status="STALLED")


def _run_queue_cli(settings: Settings, args: list[str]) -> dict:
    proc = subprocess.run(
        [settings.dj_curate_bin, *args],
        env=_subprocess_env(settings),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip() or f"dj-curate {' '.join(args[:1])} failed (exit {proc.returncode})"
        raise ValueError(msg)
    out = (proc.stdout or "").strip()
    if not out:
        return {}
    try:
        return json.loads(out.splitlines()[-1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON from dj-curate: {out[:200]}") from exc


def add_to_wishlist(
    settings: Settings,
    artist: str,
    title: str,
    target_crate: str = "",
    force: bool = False,
) -> dict:
    """Validate, dedup-check, and enqueue a track into download_queue via dj-curate queue-add."""
    artist_c = re.sub(r"\s+", " ", (artist or "").strip())
    title_c = re.sub(r"\s+", " ", (title or "").strip())
    if not artist_c or not title_c or is_needs_artist(artist_c):
        raise ValueError("Συμπλήρωσε έγκυρο Καλλιτέχνη και Τίτλο.")

    if target_crate:
        crate_meta = get_crate_meta_map(settings)
        if target_crate not in crate_meta:
            raise ValueError(f"Άγνωστος φάκελος: {target_crate}")

    args = ["queue-add", "--artist", artist_c, "--title", title_c]
    if target_crate:
        args.extend(["--target-crate", target_crate])
    if force:
        args.append("--force")
    data = _run_queue_cli(settings, args)
    matches = list(data.get("matches") or [])
    return {
        "added": bool(data.get("added")),
        "duplicate": bool(data.get("duplicate")),
        "id": data.get("id"),
        "norm_key": data.get("norm_key", ""),
        "target_crate": data.get("target_crate", target_crate),
        "line": f"{artist_c} - {title_c}",
        "dedup": {
            "duplicate": bool(data.get("duplicate")),
            "matches": matches,
            "language": "Ελληνικά" if (has_greek(artist_c) or has_greek(title_c)) else "Ξένα",
        },
    }


def remove_from_wishlist(
    settings: Settings,
    raw_line: str = "",
    item_id: int | None = None,
    norm_key: str = "",
) -> bool:
    """Remove an item from download_queue (by id/norm_key) or drop-in wishlist.md (by raw_line)."""
    if item_id is not None or (norm_key or "").strip():
        args = ["queue-remove"]
        if item_id is not None:
            args.extend(["--id", str(int(item_id))])
        else:
            args.extend(["--norm-key", norm_key.strip()])
        data = _run_queue_cli(settings, args)
        return bool(data.get("removed"))

    target = (raw_line or "").strip()
    if not target:
        return False
    with _wishlist_flock(settings.wishlist_lock_path):
        if not settings.wishlist_path.is_file():
            return False
        lines = settings.wishlist_path.read_text(encoding="utf-8").splitlines(keepends=True)
        removed = False
        kept = []
        for ln in lines:
            if not removed and ln.strip() == target:
                removed = True
                continue
            kept.append(ln)
        if removed:
            atomic_write_text(settings.wishlist_path, "".join(kept))
        return removed


def requeue_stalled(
    settings: Settings,
    batch: str = "",
    norm_keys: list[str] | None = None,
) -> dict:
    """Reset STALLED rows back to PENDING in download_queue via dj-curate queue-requeue."""
    if _probe_flock_busy(settings.drain_lock_path):
        raise RuntimeError("Υπάρχει ενεργό drain session — περίμενε ή κάνε παύση πριν την επαναφορά stalled.")

    args = ["queue-requeue"]
    if batch:
        args.extend(["--batch", batch])
    if norm_keys:
        args.extend(["--norm-keys", ",".join(norm_keys)])
    data = _run_queue_cli(settings, args)
    return {
        "requeued": int(data.get("requeued") or 0),
        "remaining_stalled": int(data.get("remaining_stalled") or 0),
    }


def bulk_remove_queue_items(
    settings: Settings,
    ids: list[int] | None = None,
    batch: str = "",
    status: str = "",
) -> dict:
    """Bulk-remove PENDING/STALLED rows from download_queue via dj-curate queue-remove."""
    clean_ids = [int(x) for x in (ids or []) if int(x) > 0]
    batch_c = (batch or "").strip()
    status_c = (status or "").strip().upper()
    if status_c and status_c not in {"PENDING", "STALLED"}:
        raise ValueError("Μπορούν να αφαιρεθούν μόνο εκκρεμή (PENDING) ή stalled (STALLED) κομμάτια.")
    if not clean_ids and not batch_c:
        raise ValueError("Επίλεξε τουλάχιστον ένα κομμάτι ή ένα batch για αφαίρεση.")

    args = ["queue-remove"]
    if clean_ids:
        args.extend(["--ids", ",".join(str(x) for x in clean_ids)])
    if batch_c:
        args.extend(["--batch", batch_c])
    if status_c:
        args.extend(["--status", status_c])
    data = _run_queue_cli(settings, args)
    return {
        "removed": bool(data.get("removed")),
        "deleted": int(data.get("deleted") or 0),
    }
