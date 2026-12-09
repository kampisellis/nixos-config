"""FastAPI routers for the 4 Crates tabs and JSON APIs, plus view-formatting helpers."""

from __future__ import annotations

import re

_LEADING_NUM_RE = re.compile(r"^\d+_")
_SYSTEMD_TS_RE = re.compile(r"^([A-Za-z]{3})\s+(\d{4})-(\d{2})-(\d{2})\s+(\d{2}:\d{2})")
_ISO_DT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s](\d{2}:\d{2}))?")
_REASON_PAREN_RE = re.compile(r"^([A-Z0-9_]+)\s*\(([^)]+)\)$")

_WEEKDAYS_EL = {
    "Mon": "Δευ",
    "Tue": "Τρι",
    "Wed": "Τετ",
    "Thu": "Πεμ",
    "Fri": "Παρ",
    "Sat": "Σαβ",
    "Sun": "Κυρ",
}

_PRUNE_REASON_MAP = {
    "WRONG_GENRE_VA": "Λάθος είδος",
    "LB_TAGS_NOISE": "Εκτός είδους",
    "DISCOG_FILLER": "Filler δισκογραφίας",
    "SKIT_INTERLUDE": "Skit / Μικρό",
    "TITLE_NOISE": "Θόρυβος / Demo",
    "ANOMALY:TITLE_NOISE": "Θόρυβος / Demo",
    "SHORT<90s": "Μικρό (<1:30)",
    "CROSS_CRATE_DUP": "Διπλότυπο",
    "SAME_CRATE_DUP": "Διπλότυπο",
    "NON_STUDIO_DUP": "Μη-studio διπλότυπο",
    "REVIEW_BLOAT": "Προς έλεγχο",
    "VA_OR_LOW_VALUE": "Συλλογή / Χαμηλή αξία",
    "VA_SINGLE": "Μεμονωμένο VA",
    "CORE_DJ": "Διατήρηση",
    "KEEP": "Διατήρηση",
    "KEEP_TOP": "Δημοφιλές",
    "KEEP_POPULAR": "Δημοφιλές",
    "KEEP_SAFE": "Ασφαλής διατήρηση",
    "KEEP_LOW_DATA": "Ασφαλής διατήρηση (ελλιπή δεδομένα)",
    "UNRECOGNIZED_SAFE": "Ασφαλής διατήρηση (μη αναγνωρισμένο)",
    "KEEP_AUTHORITY": "Επιλογή αναφοράς",
    "KEEP_PINNED": "Καρφιτσωμένο",
}

_REJECTED_REASON_MAP = {
    "DUP_IN_DB": "Ήδη στη βιβλιοθήκη",
    "MB_MISS_AUTO_REJECT": "Δεν βρέθηκε στο MusicBrainz",
    "DJ_FILTER_REJECTED": "Απορρίφθηκε (DJ φίλτρο)",
    "DUP_IN_WISHLIST": "Ήδη στην ουρά",
    "DUP_IN_BACKLOG": "Ήδη στην ουρά",
}

_VERIFY_STATUS_MAP = {
    "AUTHORITY_VERIFIED": ("Επιβεβαιωμένο", "ok"),
    "DEEZER_VERIFIED": ("Επιβεβαιωμένο (Deezer)", "ok"),
    "MB_OK": ("Επιβεβαιωμένο", "ok"),
    "OK": ("Επιβεβαιωμένο", "ok"),
    "MB_MISS": ("Χωρίς αντιστοίχιση MB", "warn"),
    "MB_UNAVAILABLE": ("MB μη διαθέσιμο", "warn"),
    "SEED_ONLY": ("Από authority seeds", "neutral"),
}

_SLUG_ERR_RE = re.compile(r"^[a-z][a-z0-9_]+$")
_SCORE_TOKEN_RE = re.compile(r"\bscore\s*=\s*\d+(?:\.\d+)?\b", re.IGNORECASE)

_GROUP_ORDER = [
    "Ελληνικά",
    "Ξένα",
    "Staging",
    "Λοιπά",
]


def format_duration(val: object) -> str:
    """Format seconds into mm:ss (or h:mm:ss for >= 1 hour)."""
    try:
        sec = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "—"
    if sec <= 0:
        return "—"
    total = round(sec)
    if total >= 3600:
        hours = total // 3600
        mins = (total % 3600) // 60
        secs = total % 60
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{total // 60}:{total % 60:02d}"


def format_number(val: object) -> str:
    """Format integer counts with dot thousands separator (e.g. 12.621)."""
    try:
        return f"{int(val):,}".replace(",", ".")  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "0"


def short_crate_name(crate_rel: str) -> str:
    """Return a clean human-readable folder name without numeric prefixes."""
    cr = (crate_rel or "").strip()
    if not cr:
        return "—"
    if cr == "_Προς_Έλεγχο":
        return "Προς Έλεγχο"
    leaf = cr.split("/")[-1]
    clean = _LEADING_NUM_RE.sub("", leaf).strip()
    return clean or leaf


def _crate_parent_group(crate_rel: str) -> str:
    if crate_rel.startswith("Ελληνικά/"):
        return "Ελληνικά"
    if crate_rel.startswith("Ξένα/"):
        return "Ξένα"
    if crate_rel == "_Προς_Έλεγχο":
        return "Staging"
    return "Λοιπά"


def group_crates(crates_list: list[dict]) -> list[dict]:
    """Group crates by parent category in a predictable logical order."""
    buckets: dict[str, list[dict]] = {name: [] for name in _GROUP_ORDER}
    for c in crates_list:
        cr = c.get("crate_rel", "")
        grp = _crate_parent_group(cr)
        item = dict(c)
        if not item.get("short_name") or item.get("short_name") == "_Προς_Έλεγχο":
            item["short_name"] = short_crate_name(cr)
        buckets.setdefault(grp, []).append(item)

    groups: list[dict] = []
    for name in _GROUP_ORDER:
        items = buckets.get(name) or []
        if not items:
            continue
        groups.append({
            "title": name,
            "crates": items,
            "total_tracks": sum(int(x.get("total", 0) or 0) for x in items),
        })
    return groups


def _map_prune_token(token: str) -> str:
    t = token.strip()
    if not t:
        return ""
    if t.startswith("CROSS_CRATE_DUP"):
        if "-> keep in " in t:
            winner = t.split("-> keep in ", 1)[1].strip()
            return f"Διπλότυπο (μένει: {short_crate_name(winner)})"
        return "Διπλότυπο"
    m = _REASON_PAREN_RE.match(t)
    if m:
        code = m.group(1).upper()
        detail = m.group(2).strip()
        if code == "KEEP_TOP" and detail.lower() == "authority":
            return "Επιλογή αναφοράς"
        base = _PRUNE_REASON_MAP.get(code, code)
        return f"{base} ({detail})"
    return _PRUNE_REASON_MAP.get(t, t)


def format_prune_reason(reason: str) -> str:
    """Translate raw prune reason codes into concise Greek labels."""
    raw = (reason or "").strip()
    if not raw:
        return "—"
    parts = [p for chunk in raw.split("|") for p in chunk.split(";")]
    mapped: list[str] = []
    for part in parts:
        label = _map_prune_token(part)
        if label and label not in mapped:
            mapped.append(label)
    return " · ".join(mapped) if mapped else "—"


def format_rejected_reason(reason: str) -> str:
    """Translate auto-rejected add reason codes into Greek."""
    raw = (reason or "").strip()
    return _REJECTED_REASON_MAP.get(raw, raw or "—")


def format_batch_status(status: str) -> dict[str, str]:
    """Return Greek label and subtle visual tone for a batch status."""
    mapping = {
        "Completed": {"label": "Ολοκληρώθηκε", "tone": "ok"},
        "Applied": {"label": "Εφαρμόστηκε", "tone": "neutral"},
        "Draining": {"label": "Σε λήψη", "tone": "live"},
        "Draft": {"label": "Πρόχειρο", "tone": "neutral"},
    }
    return mapping.get(status, {"label": status or "—", "tone": "neutral"})


def format_batch_origin(origin: str) -> str:
    """Return short Greek label for batch origin."""
    if origin == "Agent-curated":
        return "Agent"
    if origin == "Auto-Rules":
        return "Αυτόματο"
    return origin or "—"


def format_backlog_parts(counts: dict | None) -> list[dict[str, str]]:
    """Build ordered non-zero human-readable backlog progress segments."""
    c = counts or {}
    parts: list[dict[str, str]] = []
    pending = int(c.get("PENDING") or 0)
    in_wl = int(c.get("IN_WISHLIST") or 0)
    completed = int(c.get("COMPLETED") or 0)
    stalled = int(c.get("STALLED") or 0)

    if pending > 0:
        parts.append({"text": f"{pending} σε αναμονή", "tone": "neutral"})
    if completed > 0:
        word = "ολοκληρώθηκε" if completed == 1 else "ολοκληρώθηκαν"
        parts.append({"text": f"{completed} {word}", "tone": "neutral"})
    if stalled > 0:
        parts.append({"text": f"{stalled} stalled", "tone": "warn"})
    return parts


def format_backlog_summary(counts: dict | None) -> str:
    """Return single-line human summary for backlog counts."""
    parts = format_backlog_parts(counts)
    return " · ".join(p["text"] for p in parts) if parts else "—"


def format_backlog_status(status: str) -> dict[str, str]:
    """Return Greek label and tone for backlog item status."""
    mapping = {
        "PENDING": {"label": "Σε αναμονή", "tone": "neutral"},
        "IN_WISHLIST": {"label": "Σε λήψη", "tone": "live"},
        "COMPLETED": {"label": "Ολοκληρώθηκε", "tone": "neutral"},
        "STALLED": {"label": "Stalled", "tone": "warn"},
    }
    return mapping.get(status, {"label": status or "—", "tone": "neutral"})


def format_slskd_state(state: str) -> dict[str, str]:
    """Return Greek label and tone for an slskd transfer state string."""
    s = state or ""
    if "InProgress" in s or "Initializing" in s:
        return {"label": "Λήψη", "tone": "live"}
    if "Succeeded" in s:
        return {"label": "Ολοκληρώθηκε", "tone": "neutral"}
    if "Queued" in s or "Requested" in s:
        return {"label": "Σε ουρά", "tone": "neutral"}
    if any(k in s for k in ("Errored", "Rejected", "TimedOut", "Aborted", "Cancelled")):
        return {"label": "Αποτυχία", "tone": "bad"}
    return {"label": s or "—", "tone": "neutral"}


def format_sync_next_run(raw: str) -> str:
    """Format systemd NextElapse timestamp like 'Sun 2026-12-06 05:34:32 EET' -> 'Κυρ 06/12, 05:34'."""
    val = (raw or "").strip()
    if not val or val == "-":
        return "—"
    m = _SYSTEMD_TS_RE.match(val)
    if not m:
        return val
    day_en, _yr, mm, dd, hhmm = m.groups()
    day_gr = _WEEKDAYS_EL.get(day_en, day_en)
    return f"{day_gr} {dd}/{mm}, {hhmm}"


def format_short_datetime(iso_str: str, date_only: bool = False) -> str:
    """Format ISO date/timestamp into compact DD/MM/YYYY or DD/MM HH:MM."""
    val = (iso_str or "").strip()
    if not val:
        return "—"
    m = _ISO_DT_RE.match(val)
    if not m:
        return val
    yr, mm, dd, hhmm = m.groups()
    if date_only or not hhmm:
        return f"{dd}/{mm}/{yr}"
    return f"{dd}/{mm} {hhmm}"


def format_verify_status(val: str) -> dict[str, str]:
    """Map raw verify status codes into clean Greek labels with tooltip raw code."""
    raw = (val or "").strip()
    if not raw:
        return {"label": "—", "tone": "neutral", "raw": ""}
    if raw in _VERIFY_STATUS_MAP:
        label, tone = _VERIFY_STATUS_MAP[raw]
        return {"label": label, "tone": tone, "raw": raw}
    return {"label": raw, "tone": "neutral", "raw": raw}


def format_route_check(val: str) -> dict[str, str]:
    """Map route_check values (e.g. OK, DRIFT→...) into clean Greek labels."""
    raw = (val or "").strip()
    if not raw or raw == "OK":
        return {"label": "Σωστός φάκελος", "tone": "ok", "raw": raw or "OK"}
    if raw.startswith("DRIFT→") or raw.startswith("DRIFT->"):
        sep = "→" if "→" in raw else "->"
        dest = raw.split(sep, 1)[1].strip()
        return {"label": f"Αλλαγή φακέλου ({short_crate_name(dest)})", "tone": "warn", "raw": raw}
    return {"label": raw, "tone": "warn", "raw": raw}


def format_album_year(val: str) -> str:
    """Return album/year string when valid; hide raw MusicBrainz error slugs."""
    raw = (val or "").strip()
    if not raw or raw.startswith("mb_") or _SLUG_ERR_RE.match(raw):
        return "—"
    return raw


def clean_add_why(why: str) -> str:
    """Strip redundant score=<n> from why notes and humanize known raw tokens."""
    raw = (why or "").strip()
    if not raw:
        return "—"
    cleaned = _SCORE_TOKEN_RE.sub("", raw)
    parts: list[str] = []
    for chunk in re.split(r"[;|]+", cleaned):
        item = chunk.strip(" ,·\t")
        if not item:
            continue
        item = _PRUNE_REASON_MAP.get(item, item)
        if item not in parts:
            parts.append(item)
    return " · ".join(parts) if parts else "—"


def format_short_crates(crates: list[str] | None, max_items: int = 3) -> str:
    """Format short crate names subtitle for Overview batch table."""
    items = [short_crate_name(c) for c in (crates or []) if c and c.strip()]
    if not items:
        return "—"
    head = items[:max_items]
    extra = len(items) - len(head)
    text = " · ".join(head)
    return f"{text} +{extra}" if extra > 0 else text


def sort_zfs_pools(pools: list[dict]) -> list[dict]:
    """Order ZFS pools with 'tank' first, 'backup' second, then alphabetically."""
    priority = {"tank": 0, "backup": 1}
    return sorted(pools, key=lambda p: (priority.get(p.get("name", ""), 2), p.get("name", "")))


VIEW_HELPERS = {
    "format_duration": format_duration,
    "format_number": format_number,
    "short_crate_name": short_crate_name,
    "format_short_crates": format_short_crates,
    "format_prune_reason": format_prune_reason,
    "format_rejected_reason": format_rejected_reason,
    "format_verify_status": format_verify_status,
    "format_route_check": format_route_check,
    "format_album_year": format_album_year,
    "clean_add_why": clean_add_why,
    "format_batch_status": format_batch_status,
    "format_batch_origin": format_batch_origin,
    "format_backlog_parts": format_backlog_parts,
    "format_backlog_summary": format_backlog_summary,
    "format_backlog_status": format_backlog_status,
    "format_slskd_state": format_slskd_state,
    "format_sync_next_run": format_sync_next_run,
    "format_short_datetime": format_short_datetime,
}
