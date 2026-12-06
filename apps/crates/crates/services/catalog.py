"""Read-only catalog queries, 41-crate metrics, track search, and dedup checks."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from ..config import (
    CRATE_TIERS,
    EXCLUDED_CURATION_CRATES,
    MEGA_ROCK_CRATES,
    SHORT_SKIT_KEYWORD_RE,
    Settings,
    open_db_ro,
)
from ..normalize import find_near_matches, has_greek, track_norm_key
from .prune_proposals import is_hard_noise_title


def load_crates_schema(settings: Settings) -> list[dict]:
    """Load crates_schema.json and enrich each crate with canonical grouping and Tier."""
    if not settings.crates_schema_path.is_file():
        return []
    data = json.loads(settings.crates_schema_path.read_text(encoding="utf-8"))
    out: list[dict] = []
    for c in data.get("crates", []):
        cr = c["rel_path"]
        rhythms = c.get("rhythms") or []
        leaf = re.sub(r"^\d+_", "", cr.split("/")[-1]).strip()
        if not rhythms:
            canon_grp = ""
        elif (
            len(rhythms) == 1
            or cr.startswith("Ελληνικά/05_Παραδοσιακό & Νησιώτικα/01_")
            or cr == "Ελληνικά/06_Ποπ & Ελαφρολαϊκό"
        ):
            canon_grp = rhythms[0]
        else:
            canon_grp = leaf
        tier = CRATE_TIERS.get(cr, "C")
        out.append({
            "crate_rel": cr,
            "short_name": leaf if cr != "_Προς_Έλεγχο" else "_Προς_Έλεγχο",
            "language": c.get("language", ""),
            "genre": c.get("genre", ""),
            "rhythm": canon_grp,
            "tier": tier,
            "locked": cr in EXCLUDED_CURATION_CRATES,
            "group_label": "Ελληνικά" if cr.startswith("Ελληνικά/") else ("Ξένα" if cr.startswith("Ξένα/") else "Έλεγχος"),
        })
    return out


def get_crate_meta_map(settings: Settings) -> dict[str, tuple[str, str, str]]:
    """Map crate_rel -> (language, genre, canonical_rhythm)."""
    return {
        c["crate_rel"]: (c["language"], c["genre"], c["rhythm"])
        for c in load_crates_schema(settings)
    }


def get_overview_stats(settings: Settings) -> dict:
    """Compute library-wide summary metrics read-only from music_catalog.db."""
    empty = {
        "db_available": False,
        "total_rows": 0,
        "total_active": 0,
        "flac": 0,
        "lossy": 0,
        "flac_pct": 0.0,
        "mp3": 0,
        "opus": 0,
        "m4a": 0,
        "coredj": 0,
        "catalog": 0,
        "artists": 0,
        "pruned": 0,
        "queued": 0,
        "needs_review": 0,
    }
    if not settings.db_path.is_file():
        return empty
    conn = open_db_ro(settings.db_path)
    try:
        r = conn.execute(
            """
            SELECT
              count(*) AS total_rows,
              coalesce(sum(case when dest_path != '' then 1 else 0 end), 0) AS total_active,
              coalesce(sum(case when dest_path != '' and upper(coalesce(quality,'')) = 'FLAC' then 1 else 0 end), 0) AS flac,
              coalesce(sum(case when dest_path != '' and upper(coalesce(quality,'')) != 'FLAC' then 1 else 0 end), 0) AS lossy,
              coalesce(sum(case when dest_path != '' and upper(coalesce(quality,'')) = 'MP3' then 1 else 0 end), 0) AS mp3,
              coalesce(sum(case when dest_path != '' and upper(coalesce(quality,'')) = 'OPUS' then 1 else 0 end), 0) AS opus,
              coalesce(sum(case when dest_path != '' and upper(coalesce(quality,'')) = 'M4A' then 1 else 0 end), 0) AS m4a,
              coalesce(sum(case when dest_path != '' and tier = 'CoreDJ' then 1 else 0 end), 0) AS coredj,
              coalesce(sum(case when dest_path != '' and tier != 'CoreDJ' then 1 else 0 end), 0) AS catalog,
              count(distinct case when dest_path != '' and trim(coalesce(artist,'')) != '' then artist end) AS artists,
              coalesce(sum(case when status = 'PRUNED' then 1 else 0 end), 0) AS pruned,
              coalesce(sum(case when status = 'QUEUED' then 1 else 0 end), 0) AS queued,
              coalesce(sum(case when status = 'NEEDS_CRATE_REVIEW' then 1 else 0 end), 0) AS needs_review
            FROM tracks
            """
        ).fetchone()
        d = dict(r)
        active = int(d["total_active"] or 0)
        flac = int(d["flac"] or 0)
        d["flac_pct"] = round((flac / active) * 100.0, 1) if active > 0 else 0.0
        d["db_available"] = True
        return d
    finally:
        conn.close()


def get_crates_overview(settings: Settings) -> list[dict]:
    """Return all 41 crates with FLAC/Lossy breakdown, CoreDJ counts, and bloat indicators."""
    crates = load_crates_schema(settings)
    if not crates:
        return []
    stats_by_crate: dict[str, dict] = {}
    bloat_artists_by_crate: dict[str, Counter] = defaultdict(Counter)
    noise_by_crate: Counter = Counter()

    if settings.db_path.is_file():
        conn = open_db_ro(settings.db_path)
        try:
            for row in conn.execute(
                """
                SELECT crate_rel,
                       count(*) AS total,
                       coalesce(sum(case when upper(coalesce(quality,'')) = 'FLAC' then 1 else 0 end), 0) AS flac,
                       coalesce(sum(case when upper(coalesce(quality,'')) != 'FLAC' then 1 else 0 end), 0) AS lossy,
                       coalesce(sum(case when tier = 'CoreDJ' then 1 else 0 end), 0) AS coredj,
                       count(distinct artist) AS artists
                FROM tracks
                WHERE dest_path != ''
                GROUP BY crate_rel
                """
            ):
                stats_by_crate[row["crate_rel"]] = dict(row)

            for row in conn.execute(
                """
                SELECT crate_rel, artist, title, tier, duration_sec
                FROM tracks
                WHERE dest_path != ''
                """
            ):
                cr = row["crate_rel"]
                bloat_artists_by_crate[cr][(row["artist"] or "").strip()] += 1
                dur = float(row["duration_sec"] or 0.0)
                title = row["title"] or ""
                if (
                    (0 < dur < 45.0)
                    or (45.0 <= dur < 90.0 and bool(SHORT_SKIT_KEYWORD_RE.search(title)))
                    or is_hard_noise_title(title)
                ):
                    noise_by_crate[cr] += 1
        finally:
            conn.close()

    enriched: list[dict] = []
    for c in crates:
        cr = c["crate_rel"]
        st = stats_by_crate.get(cr, {})
        total = int(st.get("total") or 0)
        flac = int(st.get("flac") or 0)
        lossy = int(st.get("lossy") or 0)
        coredj = int(st.get("coredj") or 0)
        artists = int(st.get("artists") or 0)
        thresh = 15 if cr in MEGA_ROCK_CRATES else 10
        bloat_counts = [cnt for _art, cnt in bloat_artists_by_crate.get(cr, Counter()).items() if cnt >= thresh]
        enriched.append({
            **c,
            "total": total,
            "flac": flac,
            "lossy": lossy,
            "flac_pct": round((flac / total) * 100.0, 1) if total > 0 else 0.0,
            "coredj": coredj,
            "catalog": max(0, total - coredj),
            "artists": artists,
            "bloat_artists": len(bloat_counts),
            "bloat_tracks": sum(bloat_counts),
            "noise_or_short": int(noise_by_crate.get(cr, 0)),
        })
    return enriched


def search_tracks(
    settings: Settings,
    q: str = "",
    crate_rel: str = "",
    tier: str = "",
    quality: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Search active library tracks read-only."""
    if not settings.db_path.is_file():
        return {"total": 0, "items": []}
    limit = max(1, min(300, int(limit)))
    offset = max(0, int(offset))

    where = ["dest_path != ''"]
    params: list[object] = []
    if crate_rel:
        where.append("crate_rel = ?")
        params.append(crate_rel)
    if tier in {"CoreDJ", "Catalog"}:
        where.append("tier = ?")
        params.append(tier)
    if quality.upper() == "FLAC":
        where.append("upper(coalesce(quality,'')) = 'FLAC'")
    elif quality.upper() == "LOSSY":
        where.append("upper(coalesce(quality,'')) != 'FLAC'")
    q_clean = (q or "").strip()
    if q_clean:
        like = f"%{q_clean}%"
        where.append("(artist LIKE ? OR title LIKE ? OR mb_album LIKE ?)")
        params.extend([like, like, like])

    where_sql = " AND ".join(where)
    conn = open_db_ro(settings.db_path)
    try:
        total = int(conn.execute(f"SELECT count(*) FROM tracks WHERE {where_sql}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"""
            SELECT id, artist, title, crate_rel, tier, quality, bitrate_kbps,
                   duration_sec, status, mb_album, source
            FROM tracks
            WHERE {where_sql}
            ORDER BY artist COLLATE NOCASE, title COLLATE NOCASE
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["crate_tier"] = CRATE_TIERS.get(d["crate_rel"], "C")
            d["crate_locked"] = d["crate_rel"] in EXCLUDED_CURATION_CRATES
            items.append(d)
        return {"total": total, "items": items, "limit": limit, "offset": offset}
    finally:
        conn.close()


def check_dedup(
    settings: Settings,
    artist: str,
    title: str,
    wishlist_items: list[dict],
    backlog_rows: list[dict],
) -> dict:
    """Check whether artist - title already exists in DB, wishlist.md, or active backlog."""
    artist = (artist or "").strip()
    title = (title or "").strip()
    if not artist or not title:
        return {"duplicate": False, "matches": []}

    matches: list[dict] = []
    if settings.db_path.is_file():
        conn = open_db_ro(settings.db_path)
        try:
            db_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, norm_key, artist, title, crate_rel, quality, status, tier, dest_path
                    FROM tracks
                    WHERE dest_path != '' OR status IN ('HAVE_LOSSLESS','HAVE_LOSSY_UPGRADE','QUEUED','NEEDS_CRATE_REVIEW','PRUNED')
                    """
                )
            ]
        finally:
            conn.close()
        for m in find_near_matches(db_rows, artist, title):
            matches.append({
                "source": "library_pruned" if m.get("status") == "PRUNED" else "library",
                "match_type": m.get("match_type", "exact"),
                "artist": m.get("artist", ""),
                "title": m.get("title", ""),
                "crate_rel": m.get("crate_rel", ""),
                "quality": m.get("quality") or "",
                "status": m.get("status") or "",
            })

    wl_rows = [
        {"id": f"wl-{i}", "artist": it.get("artist", ""), "title": it.get("title", ""), "raw_line": it.get("raw_line", "")}
        for i, it in enumerate(wishlist_items)
    ]
    for m in find_near_matches(wl_rows, artist, title):
        matches.append({
            "source": "wishlist",
            "match_type": m.get("match_type", "exact"),
            "artist": m.get("artist", ""),
            "title": m.get("title", ""),
            "crate_rel": "",
            "quality": "",
            "status": "IN_WISHLIST_MD",
        })

    bl_active = [
        {
            "id": f"bl-{i}",
            "artist": b.get("artist", ""),
            "title": b.get("title", ""),
            "norm_key": b.get("norm_key", ""),
            "target_crate": b.get("target_crate", ""),
            "status": b.get("status", ""),
            "batch_id": b.get("batch_id", ""),
        }
        for i, b in enumerate(backlog_rows)
        if b.get("status") in {"PENDING", "IN_WISHLIST"}
    ]
    for m in find_near_matches(bl_active, artist, title):
        matches.append({
            "source": "backlog",
            "match_type": m.get("match_type", "exact"),
            "artist": m.get("artist", ""),
            "title": m.get("title", ""),
            "crate_rel": m.get("target_crate", ""),
            "quality": "",
            "status": f"{m.get('batch_id','')}:{m.get('status','')}",
        })

    return {
        "duplicate": len(matches) > 0,
        "norm_key": track_norm_key(artist, title),
        "language": "Ελληνικά" if (has_greek(artist) or has_greek(title)) else "Ξένα",
        "matches": matches,
    }
