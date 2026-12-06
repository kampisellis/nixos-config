"""Deterministic UI Prune Proposal Engine (rules + Deezer & ListenBrainz popularity, zero LLM)."""

from __future__ import annotations

import datetime
import json
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable


class PruneCancelledError(RuntimeError):
    """Raised when batch creation / prune proposal generation is cancelled cleanly."""

import requests

import re
import sqlite3

from ..config import (
    DEFAULT_DISCOVER_ARTIST_CAP,
    FULL_TITLE_NOISE_RE,
    HARD_NOISE_TOKEN_RE,
    MEGA_DISCOVER_ARTIST_CAP,
    MEGA_ROCK_CRATES,
    PRUNE_TSV_FIELDS,
    REMIX_EXEMPT_CRATE_PREFIXES,
    REMIX_EXEMPT_CRATES,
    SHORT_SKIT_KEYWORD_RE,
    VERSION_TAG_RE,
    YEAR_REMIX_RE,
    Settings,
    open_db_ro,
)
from ..normalize import (
    greek_to_greeklish,
    has_greek,
    is_needs_artist,
    loose_key,
    phonetic_key,
    slsk_greek_phonetic_key,
    strip_parens,
    track_norm_key,
)
from .api_cache import ApiCache
from .tsv_io import atomic_write_text, read_tsv, write_tsv

USER_AGENT = "dj-crates/1.0 (homelab-personal; contact=local)"

_BRACKET_SEG_RE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_REMIX_FAMILY_TOKENS = {"remix", "rmx", "club mix", "extended", "dub"}


def _title_tag_segments(title: str) -> list[str]:
    """Only the '(...)', '[...]' parts and the ' - suffix' parts of a title (never the bare title words)."""
    t = title or ""
    segs = [m.group(1) for m in _BRACKET_SEG_RE.finditer(t)]
    base = _BRACKET_SEG_RE.sub(" ", t)
    parts = base.split(" - ")
    segs.extend(p for p in parts[1:] if p.strip())
    return segs


def is_hard_noise_title(title: str) -> bool:
    if FULL_TITLE_NOISE_RE.search(title or ""):
        return True
    return any(HARD_NOISE_TOKEN_RE.search(seg) for seg in _title_tag_segments(title))


def _is_remix_exempt_crate(crate_rel: str) -> bool:
    return crate_rel in REMIX_EXEMPT_CRATES or any(crate_rel.startswith(p) for p in REMIX_EXEMPT_CRATE_PREFIXES)


def is_version_tag_title(title: str, crate_rel: str = "") -> bool:
    exempt = _is_remix_exempt_crate(crate_rel)
    for seg in _title_tag_segments(title):
        if YEAR_REMIX_RE.search(seg):
            continue
        for m in VERSION_TAG_RE.finditer(seg):
            tok = re.sub(r"\s+", " ", m.group(0).lower())
            if exempt and tok in _REMIX_FAMILY_TOKENS:
                continue
            return True
    return False


def _dup_base_title(title: str) -> str:
    """Title without (...)/[...] and without a trailing ' - <version suffix>'."""
    base = strip_parens(title or "") or (title or "")
    if " - " in base:
        head, tail = base.rsplit(" - ", 1)
        if head.strip() and (VERSION_TAG_RE.search(tail) or YEAR_REMIX_RE.search(tail)):
            base = head
    return base


def _dup_key(artist: str, title: str) -> str:
    return track_norm_key(artist, _dup_base_title(title))


def _cross_rank(c: dict) -> tuple:
    cr = c.get("crate_rel", "")
    return (
        0 if (c.get("quality") or "").upper() == "FLAC" else 1,
        cr,
        int(c.get("track_id") or 0),
    )


def _trim_lb_artist_top(raw_list: list) -> list[dict]:
    """Keep at most 300 ListenBrainz artist top recordings with only the 4 needed fields."""
    trimmed: list[dict] = []
    for rec in raw_list[:300]:
        if not isinstance(rec, dict):
            continue
        trimmed.append({
            "recording_name": str(rec.get("recording_name") or ""),
            "recording_mbid": str(rec.get("recording_mbid") or ""),
            "total_user_count": int(rec.get("total_user_count") or 0),
            "length": rec.get("length"),
        })
    return trimmed


def _compute_cross_crate_losers(settings: Settings, inv_rows: list[dict]) -> dict[str, str]:
    """track_id -> winner crate_rel, for every non-winning copy of a norm_key spread over >1 crates."""
    cands: dict[str, dict[str, dict]] = defaultdict(dict)
    crates_by_nk: dict[str, set[str]] = defaultdict(set)
    flagged: dict[str, set[str]] = defaultdict(set)
    flagged_quality: dict[str, str] = {}
    for r in inv_rows:
        nk = track_norm_key(r.get("artist", ""), r.get("title", ""))
        tid = str(r.get("track_id", ""))
        cr = r.get("crate_rel", "")
        cands[nk][tid] = {"track_id": tid, "crate_rel": cr, "quality": r.get("quality") or ""}
        crates_by_nk[nk].add(cr)
        flags = r.get("flags") or ""
        for part in flags.split(";"):
            if part.startswith("CROSS_CRATE_DUP:"):
                for oc in part.split(":", 1)[1].split("|"):
                    if oc.strip():
                        flagged[nk].add(oc.strip())
                flagged_quality.setdefault(nk, r.get("quality") or "")

    target = {nk for nk in flagged} | {nk for nk, s in crates_by_nk.items() if len(s) > 1}
    if not target:
        return {}

    if settings.db_path.is_file():
        try:
            conn = open_db_ro(settings.db_path)
            try:
                for row in conn.execute(
                    "SELECT id, crate_rel, quality, artist, title FROM tracks WHERE dest_path != ''"
                ):
                    nk = track_norm_key(row["artist"] or "", row["title"] or "")
                    if nk in target:
                        tid = str(row["id"])
                        cands[nk].setdefault(
                            tid,
                            {"track_id": tid, "crate_rel": row["crate_rel"] or "", "quality": row["quality"] or ""},
                        )
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    for nk, others in flagged.items():
        present = {c["crate_rel"] for c in cands[nk].values()}
        for oc in others:
            if oc not in present:
                cands[nk][f"virtual:{oc}"] = {"track_id": "0", "crate_rel": oc, "quality": flagged_quality.get(nk, "")}

    losers: dict[str, str] = {}
    for nk in target:
        group = list(cands[nk].values())
        if len({c["crate_rel"] for c in group}) < 2:
            continue
        winner = min(group, key=_cross_rank)
        for c in group:
            if c["crate_rel"] != winner["crate_rel"] and not str(c["track_id"]).startswith("virtual:"):
                losers[str(c["track_id"])] = winner["crate_rel"]
    return losers


def _load_json(path: Path) -> dict:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _load_authority_titles(settings: Settings) -> set[str]:
    """Return set of normalized 'artist||title' from authority_seeds.json."""
    seeds = _load_json(settings.authority_seeds_path)
    out: set[str] = set()
    for cr, items in seeds.items():
        if cr.startswith("_") or not isinstance(items, list):
            continue
        for it in items:
            a = str(it.get("artist") or "").strip()
            t = str(it.get("title") or "").strip()
            if a and t:
                out.add(track_norm_key(a, t))
    return out


def _load_pinned_titles(settings: Settings) -> set[str]:
    """Return set of normalized 'artist||title' from _tools/curation/pinned.json."""
    path = settings.pinned_path
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    out: set[str] = set()
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict) and v.get("artist") and v.get("title"):
                out.add(track_norm_key(str(v["artist"]), str(v["title"])))
            elif isinstance(k, str) and "||" in k:
                out.add(k.strip())
    elif isinstance(raw, list):
        for it in raw:
            if isinstance(it, str) and "||" in it:
                out.add(it.strip())
            elif isinstance(it, dict) and it.get("artist") and it.get("title"):
                out.add(track_norm_key(str(it["artist"]), str(it["title"])))
    return out


def _empty_popularity() -> dict:
    return {
        "lb_tracks": {},
        "top1_lb": 0,
        "dz_tracks": {},
        "top1_dz": 0,
    }


def _artist_matches(want: str, got: str) -> bool:
    """Strict script-insensitive exact artist equality (prevents homonym/remix pollution)."""
    if not want or not got:
        return False
    pk_gl = phonetic_key(greek_to_greeklish(want)) if has_greek(want) else ""
    pk_got = phonetic_key(got)
    return (
        (loose_key(want) != "" and loose_key(want) == loose_key(got))
        or (slsk_greek_phonetic_key(want) != "" and slsk_greek_phonetic_key(want) == slsk_greek_phonetic_key(got))
        or (phonetic_key(want) != "" and phonetic_key(want) == pk_got)
        or (pk_gl != "" and pk_gl == pk_got)
    )


def _fetch_deezer_artist_top(
    artist: str,
    sess: requests.Session | None,
    cache: ApiCache | None,
) -> tuple[dict[str, int], int]:
    """Resolve artist on Deezer (/search/artist) and fetch /artist/{id}/top?limit=100."""
    dz_tracks: dict[str, int] = {}
    if sess is None or not artist.strip():
        return dz_tracks, 0

    ak = loose_key(artist) or phonetic_key(artist)
    if not ak:
        return dz_tracks, 0

    entry = None
    if cache is not None:
        hit, cached_val = cache.get("deezer_artist", ak)
        if hit and isinstance(cached_val, dict):
            entry = cached_val

    if entry is None:
        queries = [artist]
        if has_greek(artist):
            gl = greek_to_greeklish(artist).strip()
            if gl and gl.casefold() != artist.casefold():
                queries.append(gl)
        cands: list[dict] = []
        any_200 = False
        for idx_q, q_str in enumerate(queries):
            if idx_q > 0 and max((int(a.get("nb_fan") or 0) for a in cands), default=0) >= 1000:
                break
            time.sleep(0.25)
            try:
                rs = sess.get(
                    "https://api.deezer.com/search/artist",
                    params={"q": q_str, "limit": "10"},
                    timeout=12,
                )
                if rs.status_code == 200:
                    any_200 = True
                    data = rs.json() or {}
                    cands.extend(
                        a for a in (data.get("data") or [])
                        if isinstance(a, dict) and _artist_matches(artist, str(a.get("name") or ""))
                    )
            except Exception:
                pass
        if any_200:
            if cands:
                best = max(cands, key=lambda a: int(a.get("nb_fan") or 0))
                entry = {
                    "id": int(best.get("id") or 0),
                    "name": str(best.get("name") or ""),
                    "nb_fan": int(best.get("nb_fan") or 0),
                }
                if cache is not None:
                    cache.set("deezer_artist", ak, entry, ok=True)
            else:
                entry = {"id": 0, "name": "", "nb_fan": 0}
                if cache is not None:
                    cache.set("deezer_artist", ak, entry, ok=False)

    dz_id = int((entry or {}).get("id") or 0)
    if dz_id <= 0:
        return dz_tracks, 0

    top_rows = None
    if cache is not None:
        hit, cached_top = cache.get("deezer_artist_top", str(dz_id))
        if hit and isinstance(cached_top, list):
            top_rows = cached_top

    if top_rows is None:
        time.sleep(0.25)
        try:
            rt = sess.get(
                f"https://api.deezer.com/artist/{dz_id}/top",
                params={"limit": "100"},
                timeout=12,
            )
            if rt.status_code == 200:
                payload = rt.json() or {}
                raw_top = payload.get("data")
                if isinstance(raw_top, list):
                    top_rows = [
                        {"title": str(t.get("title") or ""), "rank": int(t.get("rank") or 0)}
                        for t in raw_top[:100]
                        if isinstance(t, dict) and str(t.get("title") or "").strip()
                    ]
                    if cache is not None:
                        cache.set("deezer_artist_top", str(dz_id), top_rows, ok=bool(top_rows))
        except Exception:
            top_rows = None

    for tr in (top_rows or []):
        tname = str(tr.get("title") or "").strip()
        if not tname:
            continue
        rank = int(tr.get("rank") or 0)
        base = _dup_base_title(tname) or tname
        for tk in {phonetic_key(base), loose_key(base)}:
            if tk and rank > dz_tracks.get(tk, -1):
                dz_tracks[tk] = rank
    top1_dz = max(dz_tracks.values(), default=0)
    return dz_tracks, top1_dz


def _fetch_artist_popularity(
    artist: str,
    sess: requests.Session | None,
    cache: ApiCache | None,
) -> dict:
    """
    Return structured popularity for an artist:
      dz_tracks/top1_dz  (Deezer top 100 tracks by rank),
      lb_tracks/top1_lb  (ListenBrainz top 300 recordings, max total_user_count per title).
    """
    result = _empty_popularity()
    if sess is None or not artist.strip():
        return result

    # 1. Deezer artist + top 100 tracks (strong coverage for Greek & international hits)
    dz_tracks, top1_dz = _fetch_deezer_artist_top(artist, sess, cache)
    result["dz_tracks"] = dz_tracks
    result["top1_dz"] = top1_dz

    # 2. MusicBrainz artist MBID -> ListenBrainz top 300 recordings
    ak = phonetic_key(artist)
    ambid = ""
    if cache is not None:
        hit_mb, cached_mbid = cache.get("crates_mb_art", ak)
        if hit_mb and isinstance(cached_mbid, str):
            ambid = cached_mbid
    else:
        hit_mb = False

    if not hit_mb:
        time.sleep(1.1)
        got_200 = False
        try:
            r = sess.get(
                "https://musicbrainz.org/ws/2/artist",
                params={"query": f'artist:"{artist}"', "limit": "3", "fmt": "json"},
                timeout=12,
            )
            if r.status_code == 200:
                got_200 = True
                arts = (r.json() or {}).get("artists") or []
                chosen = next(
                    (a for a in arts if phonetic_key(str(a.get("name") or "")) == ak),
                    arts[0] if arts else None,
                )
                if chosen is not None:
                    ambid = str(chosen.get("id") or "")
        except Exception:
            ambid = ""
        if got_200 and cache is not None:
            cache.set("crates_mb_art", ak, ambid, ok=bool(ambid))

    if ambid:
        lb_data = None
        if cache is not None:
            hit_lb, cached_lb = cache.get("lb_artist_top", ambid)
            if hit_lb and isinstance(cached_lb, list):
                lb_data = cached_lb
        if lb_data is None:
            time.sleep(0.35)
            try:
                rl = sess.get(
                    f"https://api.listenbrainz.org/1/popularity/top-recordings-for-artist/{ambid}",
                    timeout=12,
                )
                if rl.status_code == 200 and isinstance(rl.json(), list):
                    lb_data = _trim_lb_artist_top(rl.json())
                    if cache is not None:
                        cache.set("lb_artist_top", ambid, lb_data, ok=bool(lb_data))
            except Exception:
                lb_data = None
        if isinstance(lb_data, list):
            for rec in lb_data[:300]:
                rname = str(rec.get("recording_name") or "").strip()
                if not rname:
                    continue
                base = _dup_base_title(rname) or rname
                users = int(rec.get("total_user_count") or 0)
                for tk in {phonetic_key(base), loose_key(base)}:
                    if tk and users > result["lb_tracks"].get(tk, -1):
                        result["lb_tracks"][tk] = users
    result["top1_lb"] = max(result["lb_tracks"].values(), default=0)
    return result



def generate_prune_proposals(
    settings: Settings,
    batch_id: str,
    crates: list[str],
    offline: bool = False,
    log_cb: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """
    Generate <batch>_prune.tsv from <batch>_inventory.tsv using deterministic DJ hygiene
    rules + ListenBrainz/Deezer popularity for bloat artists (with safe Greek fallback).
    """
    if cancel_event is not None and cancel_event.is_set():
        raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")
    bdir = settings.curation_dir / batch_id
    inv_path = bdir / f"{batch_id}_inventory.tsv"
    inv_rows = read_tsv(inv_path)
    if not inv_rows:
        raise RuntimeError(f"Κενό ή ανύπαρκτο inventory: {inv_path}")

    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    # Same-crate duplicates (also catches 'Song (Live)' / 'Song - Live' vs studio 'Song')
    by_crate_nk: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in inv_rows:
        nk = _dup_key(r.get("artist", ""), r.get("title", ""))
        by_crate_nk[(r.get("crate_rel", ""), nk)].append(r)

    def _is_studio(x: dict) -> bool:
        return not is_version_tag_title(x.get("title", ""), x.get("crate_rel", ""))

    def _dur(x: dict) -> float:
        return float(x.get("duration_sec") or 0.0)

    same_crate_dup_ids: dict[str, str] = {}
    for (_cr, _nk), group in by_crate_nk.items():
        if len(group) <= 1:
            continue
        ranked = sorted(
            group,
            key=lambda x: (
                0 if _is_studio(x) else 1,
                0 if (x.get("quality") or "").upper() == "FLAC" else 1,
                0 if 120.0 <= _dur(x) <= 420.0 else 1,
                -_dur(x),
                int(x.get("track_id") or 0),
            ),
        )
        winner = ranked[0]
        for loser in ranked[1:]:
            non_studio = _is_studio(winner) and not _is_studio(loser)
            same_crate_dup_ids[str(loser.get("track_id"))] = "NON_STUDIO_DUP" if non_studio else "SAME_CRATE_DUP"

    cross_crate_losers = _compute_cross_crate_losers(settings, inv_rows)

    # Detect bloat artists per crate (uniform across all tracks)
    catalog_by_crate_artist: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in inv_rows:
        if is_needs_artist(r.get("artist", "")):
            continue
        catalog_by_crate_artist[(r.get("crate_rel", ""), r.get("artist", ""))].append(r)

    auth_nks = _load_authority_titles(settings)
    pinned_nks = _load_pinned_titles(settings)
    cache = ApiCache(settings.api_cache_path) if not offline else None
    sess = None
    if not offline:
        sess = requests.Session()
        sess.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    # Decide bloat pruning per (crate, artist) — relative popularity with Safe Default (KEEP)
    bloat_prune_ids: dict[str, str] = {}
    bloat_keep_reason: dict[str, str] = {}
    try:
        for (cr, artist), rows in catalog_by_crate_artist.items():
            if cancel_event is not None and cancel_event.is_set():
                raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")
            thresh = 15 if cr in MEGA_ROCK_CRATES else 10
            if len(rows) < thresh:
                continue
            pop = _fetch_artist_popularity(artist, sess, cache) if sess else _empty_popularity()
            if cancel_event is not None and cancel_event.is_set():
                raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")

            lb_tracks = pop.get("lb_tracks") or {}
            dz_tracks = pop.get("dz_tracks") or {}
            top1_lb = int(pop.get("top1_lb") or 0)
            top1_dz = int(pop.get("top1_dz") or 0)
            lb_valid = top1_lb >= 500
            dz_valid = top1_dz >= 1000
            is_greek_crate = cr.startswith("Ελληνικά/")

            info: dict[str, dict] = {}
            matched_cnt = 0
            for r in rows:
                tid = str(r.get("track_id"))
                title = r.get("title", "")
                base_title = _dup_base_title(title) or title
                tk = phonetic_key(base_title)
                lk = loose_key(base_title)
                ratios: list[float] = []
                if lb_valid:
                    lb_val = lb_tracks.get(tk) if tk in lb_tracks else lb_tracks.get(lk)
                    if lb_val is not None:
                        ratios.append(lb_val / top1_lb)
                if dz_valid:
                    dz_val = dz_tracks.get(tk) if tk in dz_tracks else dz_tracks.get(lk)
                    if dz_val is not None:
                        ratios.append(dz_val / top1_dz)
                rel_pop = max(ratios) if ratios else None
                if rel_pop is not None:
                    matched_cnt += 1
                info[tid] = {"row": r, "rel_pop": rel_pop}

            gate_ok = (lb_valid or dz_valid) and matched_cnt > 0
            if gate_ok:
                matched_ratio = matched_cnt / len(rows)
                if is_greek_crate:
                    gate_ok = matched_ratio >= 0.60
                elif matched_ratio < 0.40:
                    gate_ok = False
            if not gate_ok:
                _log(f"[prune-proposals] KEEP_LOW_DATA: {artist} ({len(rows)} tracks in {cr}, matched={matched_cnt})")
                for r in rows:
                    bloat_keep_reason[str(r.get("track_id"))] = "KEEP_LOW_DATA"
                continue

            top_k = 8 if cr in MEGA_ROCK_CRATES else 5
            soft_ceiling = 25 if cr in MEGA_ROCK_CRATES else 15
            prune_thresh = 0.05 if is_greek_crate else 0.08

            matched_rows: list[tuple[tuple, str, float]] = []
            for tid, it in info.items():
                r = it["row"]
                if tid in same_crate_dup_ids:
                    continue
                nk = track_norm_key(artist, r.get("title", ""))
                if nk in pinned_nks:
                    bloat_keep_reason[tid] = "KEEP_PINNED"
                    continue
                if nk in auth_nks:
                    bloat_keep_reason[tid] = "KEEP_AUTHORITY"
                    continue
                if it["rel_pop"] is None:
                    bloat_keep_reason[tid] = "UNRECOGNIZED_SAFE"
                    continue
                is_flac = 1 if (r.get("quality") or "").upper() == "FLAC" else 0
                matched_rows.append(((-it["rel_pop"], -is_flac, (r.get("title") or "").casefold(), int(tid or 0)), tid, it["rel_pop"]))

            matched_rows.sort(key=lambda x: x[0])
            kept_matched = 0
            for _rank, tid, rel_pop in matched_rows:
                pct = round(rel_pop * 100, 1)
                if kept_matched < top_k:
                    kept_matched += 1
                    bloat_keep_reason[tid] = f"KEEP_TOP ({pct}%)"
                elif rel_pop < prune_thresh:
                    bloat_prune_ids[tid] = f"DISCOG_FILLER ({pct}% of #1)"
                elif kept_matched < soft_ceiling:
                    kept_matched += 1
                    bloat_keep_reason[tid] = f"KEEP_POPULAR ({pct}%)" if rel_pop >= 0.15 else f"KEEP_SAFE ({pct}%)"
                else:
                    bloat_prune_ids[tid] = f"DISCOG_FILLER ({pct}% of #1, >cap {soft_ceiling})"
    finally:
        if cache is not None:
            cache.close()

    # Build final PRUNE TSV rows
    out_rows: list[dict] = []
    for r in inv_rows:
        tid = str(r.get("track_id", ""))
        tier = r.get("tier") or "Catalog"
        title = r.get("title") or ""
        dur = float(r.get("duration_sec") or 0.0)
        flags = r.get("flags") or ""
        cnt = int(r.get("artist_crate_cnt") or 0)
        row_nk = track_norm_key(r.get("artist", ""), title)
        is_pinned_row = row_nk in pinned_nks
        is_auth_row = row_nk in auth_nks

        if is_pinned_row:
            decision = "KEEP"
            reason = "KEEP_PINNED"
        elif tid in same_crate_dup_ids:
            decision = "PRUNE"
            reason = same_crate_dup_ids[tid]
        elif tid in cross_crate_losers:
            decision = "PRUNE"
            reason = f"CROSS_CRATE_DUP -> keep in {cross_crate_losers[tid]}"
        elif 0 < dur < 45.0 and not is_auth_row:
            decision = "PRUNE"
            reason = "SKIT_INTERLUDE"
        elif 45.0 <= dur < 90.0 and SHORT_SKIT_KEYWORD_RE.search(title) and not is_auth_row:
            decision = "PRUNE"
            reason = "SKIT_INTERLUDE"
        elif is_hard_noise_title(title) and not is_auth_row:
            decision = "PRUNE"
            reason = "TITLE_NOISE"
        elif tid in bloat_prune_ids:
            decision = "PRUNE"
            reason = bloat_prune_ids[tid]
        elif tid in bloat_keep_reason:
            decision = "KEEP"
            reason = bloat_keep_reason[tid]
        elif cnt == 1:
            decision = "KEEP"
            reason = "VA_SINGLE"
        else:
            decision = "KEEP"
            reason = "KEEP"

        out_rows.append({
            "decision": decision,
            "tier": tier,
            "quality": r.get("quality") or "",
            "dur": r.get("duration_sec") or "0.0",
            "art_cnt": str(cnt),
            "artist": r.get("artist") or "",
            "title": title,
            "reason": reason,
            "crate_rel": r.get("crate_rel") or "",
            "track_id": tid,
        })

    # Sort PRUNE rows first, then KEEP
    out_rows.sort(
        key=lambda x: (
            0 if x["decision"] == "PRUNE" else 1,
            x["crate_rel"],
            x["artist"].casefold(),
            x["title"].casefold(),
        )
    )
    if cancel_event is not None and cancel_event.is_set():
        raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")
    prune_path = bdir / f"{batch_id}_prune.tsv"
    write_tsv(prune_path, PRUNE_TSV_FIELDS, out_rows)

    meta_path = bdir / f"{batch_id}_meta.json"
    atomic_write_text(
        meta_path,
        json.dumps(
            {
                "batch_id": batch_id,
                "origin": "ui_auto",
                "crates": crates,
                "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )

    prune_cnt = sum(1 for r in out_rows if r["decision"] == "PRUNE")
    _log(f"[prune-proposals] batch={batch_id}: total={len(out_rows)}, proposed_prune={prune_cnt}")
    return {"total": len(out_rows), "proposed_prune": prune_cnt}
