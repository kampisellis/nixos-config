"""Deterministic UI Prune Proposal Engine (rules + ListenBrainz/Last.fm popularity, zero LLM)."""

from __future__ import annotations

import datetime
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable

import requests

from ..config import (
    DEFAULT_DISCOVER_ARTIST_CAP,
    MEGA_DISCOVER_ARTIST_CAP,
    MEGA_ROCK_CRATES,
    PRUNE_TSV_FIELDS,
    SHORT_NOISE_RE,
    TITLE_NOISE_RE,
    Settings,
    read_credential_key,
)
from ..normalize import phonetic_key, strip_parens, track_norm_key
from .tsv_io import atomic_write_text, read_tsv, write_tsv

USER_AGENT = "dj-crates/1.0 (homelab-personal; contact=local)"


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


def _fetch_artist_popularity(
    artist: str,
    sess: requests.Session | None,
    cache: dict,
    lastfm_key: str,
) -> dict[str, tuple[int, str]]:
    """
    Return normalized_title_key -> (rank_score, source_tag) for an artist using
    ListenBrainz artist top recordings + Last.fm artist.getTopTracks (both cached).
    """
    pop: dict[str, tuple[int, str]] = {}
    if sess is None or not artist.strip():
        return pop

    ak = phonetic_key(artist)
    # 1. MusicBrainz artist MBID -> ListenBrainz top-recordings-for-artist
    mbid_ckey = f"crates_mb_art|{ak}"
    ambid = cache.get(mbid_ckey, "")
    if mbid_ckey not in cache:
        time.sleep(1.1)
        try:
            r = sess.get(
                "https://musicbrainz.org/ws/2/artist",
                params={"query": f'artist:"{artist}"', "limit": "3", "fmt": "json"},
                timeout=12,
            )
            if r.status_code == 200:
                arts = (r.json() or {}).get("artists") or []
                for a in arts:
                    if phonetic_key(str(a.get("name") or "")) == ak:
                        ambid = str(a.get("id") or "")
                        break
                if not ambid and arts:
                    ambid = str(arts[0].get("id") or "")
        except Exception:
            ambid = ""
        cache[mbid_ckey] = ambid

    if ambid:
        lb_ckey = f"lb_artist_top|{ambid}"
        lb_data = cache.get(lb_ckey)
        if lb_data is None:
            time.sleep(0.35)
            try:
                rl = sess.get(
                    f"https://api.listenbrainz.org/1/popularity/top-recordings-for-artist/{ambid}",
                    timeout=12,
                )
                if rl.status_code == 200 and isinstance(rl.json(), list):
                    lb_data = rl.json()
                    cache[lb_ckey] = lb_data
            except Exception:
                lb_data = None
        if isinstance(lb_data, list):
            for idx, rec in enumerate(lb_data[:40], start=1):
                rname = str(rec.get("recording_name") or "").strip()
                if not rname:
                    continue
                tk = phonetic_key(strip_parens(rname) or rname)
                users = int(rec.get("total_user_count") or 0)
                score = max(1, 100000 - idx * 1000) + min(999, users // 100)
                if tk and (tk not in pop or score > pop[tk][0]):
                    pop[tk] = (score, f"LB#{idx}")

    # 2. Last.fm artist.getTopTracks (if LASTFM_API_KEY configured)
    if lastfm_key:
        lfm_ckey = f"crates_lfm_art|{ak}"
        lfm_data = cache.get(lfm_ckey)
        if lfm_data is None:
            time.sleep(0.3)
            try:
                rf = sess.get(
                    "https://ws.audioscrobbler.com/2.0/",
                    params={
                        "method": "artist.gettoptracks",
                        "artist": artist,
                        "api_key": lastfm_key,
                        "format": "json",
                        "limit": "40",
                    },
                    timeout=12,
                )
                if rf.status_code == 200:
                    lfm_data = rf.json()
                    cache[lfm_ckey] = lfm_data
            except Exception:
                lfm_data = None
        tracks = ((lfm_data or {}).get("toptracks") or {}).get("track") or [] if isinstance(lfm_data, dict) else []
        for idx, tr in enumerate(tracks[:40], start=1):
            tname = str(tr.get("name") or "").strip()
            if not tname:
                continue
            tk = phonetic_key(strip_parens(tname) or tname)
            listeners = int(tr.get("listeners") or 0)
            score = max(1, 90000 - idx * 1000) + min(999, listeners // 500)
            if tk and (tk not in pop or score > pop[tk][0]):
                pop[tk] = (score, f"LFM#{idx}")

    return pop


def generate_prune_proposals(
    settings: Settings,
    batch_id: str,
    crates: list[str],
    offline: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Generate <batch>_prune.tsv from <batch>_inventory.tsv using deterministic DJ hygiene
    rules + ListenBrainz/Last.fm popularity for bloat artists (with safe Greek fallback).
    """
    bdir = settings.curation_dir / batch_id
    inv_path = bdir / f"{batch_id}_inventory.tsv"
    inv_rows = read_tsv(inv_path)
    if not inv_rows:
        raise RuntimeError(f"Κενό ή ανύπαρκτο inventory: {inv_path}")

    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    # Identify same-crate norm_key duplicates (prefer FLAC > lossy, CoreDJ > Catalog)
    by_crate_nk: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in inv_rows:
        nk = track_norm_key(r.get("artist", ""), r.get("title", ""))
        by_crate_nk[(r.get("crate_rel", ""), nk)].append(r)

    same_crate_dup_ids: set[str] = set()
    for (_cr, _nk), group in by_crate_nk.items():
        if len(group) <= 1:
            continue
        ranked = sorted(
            group,
            key=lambda x: (
                0 if (x.get("tier") or "") == "CoreDJ" else 1,
                0 if (x.get("quality") or "").upper() == "FLAC" else 1,
                -float(x.get("duration_sec") or 0.0),
                int(x.get("track_id") or 0),
            ),
        )
        for loser in ranked[1:]:
            if (loser.get("tier") or "") != "CoreDJ":
                same_crate_dup_ids.add(str(loser.get("track_id")))

    # Detect bloat Catalog artists per crate
    catalog_by_crate_artist: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in inv_rows:
        if (r.get("tier") or "Catalog") != "CoreDJ":
            catalog_by_crate_artist[(r.get("crate_rel", ""), r.get("artist", ""))].append(r)

    cache = _load_json(settings.discover_cache_path)
    cache_dirty = False
    auth_nks = _load_authority_titles(settings)
    lastfm_key = "" if offline else read_credential_key(
        "lastfm_env",
        "LASTFM_API_KEY",
        settings.credentials_dir,
        "/var/lib/secrets/lastfm.env",
    )
    sess = None
    if not offline:
        sess = requests.Session()
        sess.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    # Decide bloat pruning per (crate, artist)
    bloat_prune_ids: dict[str, str] = {}
    bloat_keep_reason: dict[str, str] = {}
    for (cr, artist), rows in catalog_by_crate_artist.items():
        thresh = 15 if cr in MEGA_ROCK_CRATES else 10
        if len(rows) < thresh:
            continue
        keep_cap = MEGA_DISCOVER_ARTIST_CAP if cr in MEGA_ROCK_CRATES else DEFAULT_DISCOVER_ARTIST_CAP
        pop_map = _fetch_artist_popularity(artist, sess, cache, lastfm_key) if sess else {}
        if sess:
            cache_dirty = True

        matched_cnt = 0
        scored_rows: list[tuple[tuple, dict, str]] = []
        for r in rows:
            tid = str(r.get("track_id"))
            title = r.get("title", "")
            nk = track_norm_key(artist, title)
            tk = phonetic_key(strip_parens(title) or title)
            pop_entry = pop_map.get(tk)
            is_auth = nk in auth_nks
            if pop_entry is not None:
                matched_cnt += 1
            pop_score = pop_entry[0] if pop_entry else (80000 if is_auth else 0)
            pop_tag = pop_entry[1] if pop_entry else ("authority" if is_auth else "")
            is_flac = 1 if (r.get("quality") or "").upper() == "FLAC" else 0
            # Higher pop_score & FLAC rank first
            rank = (-pop_score, -is_flac, title.casefold(), int(tid or 0))
            scored_rows.append((rank, r, pop_tag))

        if matched_cnt == 0 and not any(track_norm_key(artist, r.get("title", "")) in auth_nks for r in rows):
            # Safe fallback (e.g. Greek regional artists absent from LB/Last.fm): NEVER blind-prune
            _log(f"[prune-proposals] REVIEW_BLOAT (no popularity data): {artist} ({len(rows)} tracks in {cr})")
            for r in rows:
                bloat_keep_reason[str(r.get("track_id"))] = "REVIEW_BLOAT"
            continue

        scored_rows.sort(key=lambda x: x[0])
        kept = 0
        for _rank, r, pop_tag in scored_rows:
            tid = str(r.get("track_id"))
            if tid in same_crate_dup_ids:
                continue
            nk = track_norm_key(artist, r.get("title", ""))
            if kept < keep_cap or nk in auth_nks:
                kept += 1
                bloat_keep_reason[tid] = f"KEEP_TOP ({pop_tag})" if pop_tag else "KEEP_TOP"
            else:
                bloat_prune_ids[tid] = "DISCOG_FILLER"

    if cache_dirty:
        try:
            atomic_write_text(settings.discover_cache_path, json.dumps(cache, ensure_ascii=False))
        except Exception:
            pass

    # Build final PRUNE TSV rows
    out_rows: list[dict] = []
    for r in inv_rows:
        tid = str(r.get("track_id", ""))
        tier = r.get("tier") or "Catalog"
        title = r.get("title") or ""
        dur = float(r.get("duration_sec") or 0.0)
        flags = r.get("flags") or ""
        cnt = int(r.get("artist_crate_cnt") or 0)

        if tier == "CoreDJ":
            decision = "KEEP"
            reason = flags or "CORE_DJ"
        elif tid in same_crate_dup_ids:
            decision = "PRUNE"
            reason = "SAME_CRATE_DUP"
        elif "CROSS_CRATE_DUP:" in flags:
            decision = "PRUNE"
            reason = "CROSS_CRATE_DUP"
        elif (0 < dur < 90.0) or SHORT_NOISE_RE.search(title):
            decision = "PRUNE"
            reason = "SKIT_INTERLUDE"
        elif TITLE_NOISE_RE.search(title):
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
