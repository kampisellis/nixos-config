"""Atomic wishlist.md, wishlist_backlog.tsv, and wishlist_stalled.tsv operations."""

from __future__ import annotations

import datetime
import fcntl
import re
from contextlib import contextmanager
from pathlib import Path

from ..config import BACKLOG_FIELDS, Settings
from ..normalize import has_greek, is_needs_artist
from .catalog import check_dedup, get_crate_meta_map
from .tsv_io import atomic_write_text, read_tsv, write_tsv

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


def read_backlog(settings: Settings, batch: str = "", status: str = "") -> list[dict[str, str]]:
    rows = read_tsv(settings.backlog_path)
    out = []
    for r in rows:
        if batch and r.get("batch_id", "") != batch:
            continue
        if status and r.get("status", "") != status:
            continue
        out.append(r)
    return out


def read_stalled(settings: Settings, batch: str = "") -> list[dict[str, str]]:
    rows = read_tsv(settings.stalled_path)
    if not batch:
        return rows
    return [r for r in rows if r.get("batch_id", "") == batch]


def add_to_wishlist(
    settings: Settings,
    artist: str,
    title: str,
    target_crate: str = "",
    force: bool = False,
) -> dict:
    """Validate, dedup-check, and atomically append a track line to wishlist.md."""
    artist_c = re.sub(r"\s+", " ", (artist or "").strip())
    title_c = re.sub(r"\s+", " ", (title or "").strip())
    if not artist_c or not title_c or is_needs_artist(artist_c):
        raise ValueError("Συμπλήρωσε έγκυρο Καλλιτέχνη και Τίτλο.")

    crate_meta = get_crate_meta_map(settings)
    if target_crate:
        if target_crate not in crate_meta:
            raise ValueError(f"Άγνωστος φάκελος: {target_crate}")
        _lang, genre, rhythm = crate_meta[target_crate]
        if genre and rhythm:
            line = f"{artist_c} - {title_c} [{genre} | {rhythm}]"
        elif genre:
            line = f"{artist_c} - {title_c} [{genre}]"
        else:
            line = f"{artist_c} - {title_c}"
    else:
        line = f"{artist_c} - {title_c}"

    with _wishlist_flock(settings.wishlist_lock_path):
        wl_items = parse_wishlist_items(settings)
        backlog = read_backlog(settings)
        dedup = check_dedup(settings, artist_c, title_c, wl_items, backlog)
        if dedup["duplicate"] and not force:
            return {"added": False, "duplicate": True, "line": line, "dedup": dedup}

        existing = settings.wishlist_path.read_text(encoding="utf-8") if settings.wishlist_path.is_file() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        atomic_write_text(settings.wishlist_path, existing + line + "\n")
    return {"added": True, "duplicate": dedup["duplicate"], "line": line, "dedup": dedup}


def remove_from_wishlist(settings: Settings, raw_line: str) -> bool:
    """Atomically remove a single matching line from wishlist.md."""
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
    """Reset STALLED rows back to PENDING in wishlist_backlog.tsv and remove them from wishlist_stalled.tsv."""
    if _probe_flock_busy(settings.drain_lock_path):
        raise RuntimeError("Υπάρχει ενεργό drain session — περίμενε ή κάνε παύση πριν την επαναφορά stalled.")

    nk_filter = set(norm_keys) if norm_keys else None
    ts = datetime.datetime.now().isoformat(timespec="seconds")

    with _wishlist_flock(settings.wishlist_lock_path):
        backlog = read_tsv(settings.backlog_path)
        stalled = read_tsv(settings.stalled_path)

        requeued = 0
        requeued_keys: set[tuple[str, str]] = set()
        for b in backlog:
            if b.get("status") != "STALLED":
                continue
            if batch and b.get("batch_id", "") != batch:
                continue
            nk = b.get("norm_key", "")
            if nk_filter is not None and nk not in nk_filter:
                continue
            b["status"] = "PENDING"
            b["runs_in_wishlist"] = "0"
            b["updated_at"] = ts
            requeued += 1
            requeued_keys.add((b.get("batch_id", ""), nk))

        new_stalled = []
        for s in stalled:
            key = (s.get("batch_id", ""), s.get("norm_key", ""))
            matches_filter = (not batch or s.get("batch_id", "") == batch) and (
                nk_filter is None or s.get("norm_key", "") in nk_filter
            )
            if key in requeued_keys or matches_filter:
                continue
            new_stalled.append(s)

        if requeued > 0 or len(new_stalled) != len(stalled):
            write_tsv(settings.backlog_path, BACKLOG_FIELDS, backlog)
            write_tsv(settings.stalled_path, BACKLOG_FIELDS, new_stalled)

    return {"requeued": requeued, "remaining_stalled": len(new_stalled)}
