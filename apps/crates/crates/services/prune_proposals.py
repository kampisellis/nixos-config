"""Deterministic UI Prune Proposal Engine (rules + ListenBrainz/Last.fm popularity, zero LLM)."""

from __future__ import annotations

import datetime
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable

import requests

import re
import sqlite3

from ..config import (
    DEFAULT_DISCOVER_ARTIST_CAP,
    FULL_TITLE_NOISE_RE,
    HARD_NOISE_TOKEN_RE,
    LASTFM_FATAL_ERRORS,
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
    read_credential_key,
)
from ..normalize import has_greek, is_needs_artist, phonetic_key, strip_parens, track_norm_key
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


def _get_lfm_state(sess: requests.Session | None) -> dict:
    if sess is not None:
        st = getattr(sess, "_lfm_state", None)
        if isinstance(st, dict):
            return st
    return {"disabled": False, "warned": False, "log": None}


def _trip_lfm_breaker(state: dict, err_code: int, message: str = "") -> None:
    state["disabled"] = True
    if not state.get("warned"):
        state["warned"] = True
        msg = f"[prune-proposals warn] Last.fm disabled for this run (API error {err_code}: {message})"
        log_fn = state.get("log")
        if callable(log_fn):
            log_fn(msg)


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


def _empty_popularity(artist: str = "") -> dict:
    return {
        "lb_tracks": {},
        "top1_lb": 0,
        "lfm_tracks": {},
        "top1_lfm": 0,
        "lfm_artist_names": [artist] if artist else [],
    }


def _pick_aliases(artist: str, names: list[str], limit: int = 2) -> list[str]:
    """Distinct aliases written in a different script than the primary artist name."""
    want_greek = not has_greek(artist)
    seen = {artist.casefold()}
    out: list[str] = []
    for n in names:
        n = str(n or "").strip()
        if not n or n.casefold() in seen:
            continue
        if has_greek(n) != want_greek:
            continue
        seen.add(n.casefold())
        out.append(n)
        if len(out) >= limit:
            break
    return out


def _fetch_artist_popularity(
    artist: str,
    sess: requests.Session | None,
    cache: dict,
    lastfm_key: str,
) -> dict:
    """
    Return structured popularity for an artist:
      lb_tracks/top1_lb  (ListenBrainz top 300 recordings, max total_user_count per title),
      lfm_tracks/top1_lfm (Last.fm top 200 tracks, max listeners, incl. MB-alias fallback),
      lfm_artist_names   ([artist, up to 2 alias spellings]).
    """
    result = _empty_popularity(artist)
    if sess is None or not artist.strip():
        return result

    ak = phonetic_key(artist)
    # 1. MusicBrainz artist MBID (+ aliases)
    mbid_ckey = f"crates_mb_art|{ak}"
    ambid = cache.get(mbid_ckey, "")
    search_names: list[str] = []
    if mbid_ckey not in cache:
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
                chosen = None
                for a in arts:
                    if phonetic_key(str(a.get("name") or "")) == ak:
                        chosen = a
                        break
                if chosen is None and arts:
                    chosen = arts[0]
                if chosen is not None:
                    ambid = str(chosen.get("id") or "")
                    search_names = [str(chosen.get("name") or "")] + [
                        str(al.get("name") or "") for al in (chosen.get("aliases") or [])
                    ]
        except Exception:
            ambid = ""
        if got_200:
            cache[mbid_ckey] = ambid

    mb_names: list[str] = []
    if ambid:
        alias_ckey = f"crates_mb_aliases|{ambid}"
        if alias_ckey not in cache:
            names = [n for n in search_names if n]
            if has_greek(artist):
                time.sleep(1.1)
                try:
                    ra = sess.get(
                        f"https://musicbrainz.org/ws/2/artist/{ambid}",
                        params={"inc": "aliases", "fmt": "json"},
                        timeout=12,
                    )
                    if ra.status_code == 200:
                        j = ra.json() or {}
                        names = [str(j.get("name") or "")] + [str(al.get("name") or "") for al in (j.get("aliases") or [])]
                        names = [n for n in names if n]
                        cache[alias_ckey] = names
                except Exception:
                    pass
            elif names:
                cache[alias_ckey] = names
        mb_names = [n for n in (cache.get(alias_ckey) or []) if isinstance(n, str)]
    result["lfm_artist_names"] = [artist] + _pick_aliases(artist, mb_names)

    # 2. ListenBrainz top recordings (up to 300, dedup by normalized title, max users)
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
                    lb_data = _trim_lb_artist_top(rl.json())
                    cache[lb_ckey] = lb_data
            except Exception:
                lb_data = None
        if isinstance(lb_data, list):
            for rec in lb_data[:300]:
                rname = str(rec.get("recording_name") or "").strip()
                if not rname:
                    continue
                tk = phonetic_key(_dup_base_title(rname) or rname)
                users = int(rec.get("total_user_count") or 0)
                if tk and users > result["lb_tracks"].get(tk, -1):
                    result["lb_tracks"][tk] = users
    result["top1_lb"] = max(result["lb_tracks"].values(), default=0)

    # 3. Last.fm artist.getTopTracks (limit 200) with alias fallback + circuit-breaker
    lfm_state = _get_lfm_state(sess)
    if lastfm_key and not lfm_state.get("disabled"):
        def _query(name: str) -> int:
            if lfm_state.get("disabled"):
                return max(result["lfm_tracks"].values(), default=0)
            ckey = f"crates_lfm_art200|{phonetic_key(name)}|{name.casefold()}"
            data = cache.get(ckey)
            if data is None:
                time.sleep(0.3)
                try:
                    rf = sess.get(
                        "https://ws.audioscrobbler.com/2.0/",
                        params={
                            "method": "artist.gettoptracks",
                            "artist": name,
                            "api_key": lastfm_key,
                            "format": "json",
                            "limit": "200",
                        },
                        timeout=12,
                    )
                    if rf.status_code == 200:
                        payload = rf.json()
                        if isinstance(payload, dict) and payload.get("error") is not None:
                            err_raw = payload.get("error")
                            err_code = int(err_raw) if str(err_raw).isdigit() else 0
                            if err_code in LASTFM_FATAL_ERRORS:
                                _trip_lfm_breaker(lfm_state, err_code, str(payload.get("message") or ""))
                            return max(result["lfm_tracks"].values(), default=0)
                        data = payload
                        cache[ckey] = data
                except Exception:
                    data = None
            tracks = ((data or {}).get("toptracks") or {}).get("track") or [] if isinstance(data, dict) else []
            for tr in tracks[:200]:
                tname = str(tr.get("name") or "").strip()
                if not tname:
                    continue
                tk = phonetic_key(_dup_base_title(tname) or tname)
                listeners = int(tr.get("listeners") or 0)
                if tk and listeners > result["lfm_tracks"].get(tk, -1):
                    result["lfm_tracks"][tk] = listeners
            return max(result["lfm_tracks"].values(), default=0)

        names = result["lfm_artist_names"]
        best = _query(names[0])
        if (has_greek(artist) or best < 5000) and not lfm_state.get("disabled"):
            for alt in names[1:3]:
                if lfm_state.get("disabled"):
                    break
                best = _query(alt)
    result["top1_lfm"] = max(result["lfm_tracks"].values(), default=0)
    return result


def _fetch_lastfm_track_listeners(
    artist_names: list[str],
    title: str,
    sess: requests.Session | None,
    cache: dict,
    lastfm_key: str,
) -> tuple[int | None, bool]:
    """Return (listeners_or_None, made_network_call). Caches hits and genuine misses (-1), never API/network errors."""
    if not artist_names:
        return None, False
    clean = _dup_base_title(title) or title
    ckey = f"crates_lfm_trk|{phonetic_key(artist_names[0])}|{phonetic_key(clean)}"
    if ckey in cache:
        val = cache[ckey]
        if isinstance(val, int) and val >= 0:
            return val, False
        return None, False
    lfm_state = _get_lfm_state(sess)
    if sess is None or not lastfm_key or lfm_state.get("disabled"):
        return None, False
    saw_200_miss = False
    made_call = False
    for name in artist_names[:2]:
        if lfm_state.get("disabled"):
            break
        time.sleep(0.25)
        made_call = True
        try:
            rt = sess.get(
                "https://ws.audioscrobbler.com/2.0/",
                params={
                    "method": "track.getInfo",
                    "artist": name,
                    "track": clean,
                    "api_key": lastfm_key,
                    "format": "json",
                    "autocorrect": "1",
                },
                timeout=12,
            )
            if rt.status_code != 200:
                continue
            j = rt.json() or {}
            if isinstance(j, dict) and j.get("error") is not None:
                err_raw = j.get("error")
                err_code = int(err_raw) if str(err_raw).isdigit() else 0
                if err_code in LASTFM_FATAL_ERRORS:
                    _trip_lfm_breaker(lfm_state, err_code, str(j.get("message") or ""))
                    return None, True
                saw_200_miss = True
                continue
            if isinstance(j, dict):
                listeners = (j.get("track") or {}).get("listeners")
                if listeners not in (None, ""):
                    val = int(listeners)
                    cache[ckey] = val
                    return val, True
                saw_200_miss = True
        except Exception:
            continue
    if saw_200_miss and not lfm_state.get("disabled"):
        cache[ckey] = -1
    return None, made_call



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

    cache = _load_json(settings.discover_cache_path)
    cache_dirty = False
    auth_nks = _load_authority_titles(settings)
    pinned_nks = _load_pinned_titles(settings)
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
        sess._lfm_state = {"disabled": False, "warned": False, "log": _log}  # type: ignore[attr-defined]

    # Decide bloat pruning per (crate, artist) — relative popularity with Safe Default (KEEP)
    bloat_prune_ids: dict[str, str] = {}
    bloat_keep_reason: dict[str, str] = {}
    for (cr, artist), rows in catalog_by_crate_artist.items():
        thresh = 15 if cr in MEGA_ROCK_CRATES else 10
        if len(rows) < thresh:
            continue
        pop = _fetch_artist_popularity(artist, sess, cache, lastfm_key) if sess else _empty_popularity(artist)
        if sess:
            cache_dirty = True

        lb_tracks = pop.get("lb_tracks") or {}
        lfm_tracks = pop.get("lfm_tracks") or {}
        top1_lb = int(pop.get("top1_lb") or 0)
        top1_lfm = int(pop.get("top1_lfm") or 0)
        lfm_names = list(pop.get("lfm_artist_names") or [artist])
        lb_valid = top1_lb >= 500
        lfm_valid = top1_lfm >= 5000
        is_greek_crate = cr.startswith("Ελληνικά/")

        info: dict[str, dict] = {}
        matched_cnt = 0
        for r in rows:
            tid = str(r.get("track_id"))
            title = r.get("title", "")
            tk = phonetic_key(_dup_base_title(title) or title)
            ratios: list[float] = []
            if lb_valid and tk in lb_tracks:
                ratios.append(lb_tracks[tk] / top1_lb)
            if lfm_valid and tk in lfm_tracks:
                ratios.append(lfm_tracks[tk] / top1_lfm)
            rel_pop = max(ratios) if ratios else None
            if rel_pop is not None:
                matched_cnt += 1
            info[tid] = {"row": r, "rel_pop": rel_pop}

        gate_ok = (lb_valid or lfm_valid) and matched_cnt > 0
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

        # Targeted Last.fm track.getInfo for unmatched tracks (persistent cache; <=25 new HTTP calls/artist)
        if lfm_valid and sess is not None and lastfm_key and not _get_lfm_state(sess).get("disabled"):
            budget = 25
            for tid, it in info.items():
                if _get_lfm_state(sess).get("disabled"):
                    break
                if it["rel_pop"] is not None or tid in same_crate_dup_ids:
                    continue
                r = it["row"]
                nk_u = track_norm_key(artist, r.get("title", ""))
                if nk_u in pinned_nks or nk_u in auth_nks:
                    continue
                listeners, made_call = _fetch_lastfm_track_listeners(
                    lfm_names, r.get("title", ""), sess if budget > 0 else None, cache, lastfm_key
                )
                if made_call:
                    budget -= 1
                    cache_dirty = True
                if listeners is not None:
                    it["rel_pop"] = listeners / top1_lfm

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
