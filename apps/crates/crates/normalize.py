"""Pure-stdlib Greek/Latin phonetic normalization mirroring dj_manager.py."""

from __future__ import annotations

import re
import unicodedata

DIGRAPHS_PHONETIC = [
    ("ου", "ou"), ("αι", "e"), ("ει", "i"), ("οι", "i"), ("υι", "i"),
    ("μπ", "b"), ("ντ", "d"), ("γκ", "g"), ("γγ", "g"), ("τσ", "ts"), ("τζ", "tz"),
]

GREEK_PHONETIC = {
    "α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th",
    "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p",
    "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "i", "φ": "f", "χ": "h", "ψ": "ps", "ω": "o",
}

GREEK_RANGES_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
STOPWORDS = {
    "o", "i", "to", "oi", "ta", "ke", "kai", "the", "and", "of",
    "in", "on", "a", "an", "feat", "ft", "vs", "dj", "mc",
}

_G2GR = [
    ("th", "θ"), ("ps", "ψ"), ("ks", "ξ"), ("mp", "μπ"), ("nt", "ντ"), ("gk", "γκ"), ("gg", "γγ"),
    ("ou", "ου"), ("oy", "ου"), ("ai", "αι"), ("ei", "ει"), ("oi", "οι"), ("ch", "χ"), ("kh", "χ"),
    ("ts", "τσ"), ("tz", "τζ"),
]
_G2GR_SINGLE = {
    "a": "α", "b": "μπ", "c": "κ", "d": "δ", "e": "ε", "f": "φ", "g": "γ", "h": "η", "i": "ι",
    "j": "ξ", "k": "κ", "l": "λ", "m": "μ", "n": "ν", "o": "ο", "p": "π", "q": "θ", "r": "ρ",
    "s": "σ", "t": "τ", "u": "υ", "v": "β", "w": "ω", "x": "ξ", "y": "υ", "z": "ζ",
}
_GR2LAT_DIGRAPHS = [
    ("ου", "ou"), ("αυ", "av"), ("ευ", "ev"), ("αι", "ai"), ("ει", "ei"), ("οι", "oi"), ("υι", "yi"),
    ("μπ", "mp"), ("ντ", "nt"), ("γκ", "gk"), ("γγ", "ng"), ("τσ", "ts"), ("τζ", "tz"),
]
_GR2LAT_SINGLE = {
    "α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th",
    "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p",
    "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "i", "φ": "f", "χ": "h", "ψ": "ps", "ω": "o",
}


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s or "") if unicodedata.category(c) != "Mn")


def norm_gr(s: str) -> str:
    s = strip_accents((s or "").lower()).replace("ς", "σ")
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def has_greek(s: str) -> bool:
    return bool(GREEK_RANGES_RE.search(s or ""))


def strip_parens(s: str) -> str:
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]\s*", " ", s or "").strip()


def phonetic_key(s: str) -> str:
    s = strip_accents((s or "").lower())
    for gr, lat in DIGRAPHS_PHONETIC:
        s = s.replace(gr, lat)
    s = "".join(GREEK_PHONETIC.get(ch, ch) for ch in s)
    s = s.replace("ch", "h").replace("kh", "h").replace("ph", "f").replace("ks", "x")
    s = s.replace("y", "i").replace("w", "o")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"([a-z])\1+", r"\1", s)


def track_norm_key(artist: str, title: str) -> str:
    return f"{phonetic_key(artist)}||{phonetic_key(strip_parens(title) or title)}"


def slsk_greek_phonetic_key(s: str) -> str:
    """Symmetric phonetic key mapping Greek and Greeklish variants to one form (including oy -> u)."""
    s = strip_accents((s or "").lower())
    s = re.sub(r"αυ(?=[θκξπστφχψ])", "af", s)
    s = re.sub(r"ευ(?=[θκξπστφχψ])", "ef", s)
    s = s.replace("αυ", "av").replace("ευ", "ev")
    s = s.replace("νγκ", "g").replace("νγ", "g")
    for gr, lat in DIGRAPHS_PHONETIC:
        s = s.replace(gr, lat)
    s = "".join(GREEK_PHONETIC.get(ch, ch) for ch in s)
    s = re.sub(r"(?<=[a-z])8|8(?=[a-z])", "th", s)
    s = re.sub(r"a[uy](?=[tkxpsfch])", "af", s)
    s = re.sub(r"e[uy](?=[tkxpsfch])", "ef", s)
    s = s.replace("au", "av").replace("ay", "av").replace("eu", "ev").replace("ey", "ev")
    s = s.replace("ou", "u").replace("oy", "u")
    s = s.replace("ai", "e").replace("ei", "i").replace("oi", "i").replace("yi", "i").replace("ui", "i")
    s = s.replace("mp", "b").replace("nt", "d").replace("gk", "g").replace("ng", "g")
    s = s.replace("ch", "h").replace("kh", "h").replace("ks", "h").replace("ph", "f")
    s = s.replace("x", "h").replace("c", "k").replace("y", "i").replace("w", "o")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"([a-z])\1+", r"\1", s)


def greeklish_to_greek(s: str) -> str:
    """Heuristic (unaccented, lowercase) Greeklish -> Greek transliteration."""
    s = strip_accents((s or "").lower())
    out: list[str] = []
    i = 0
    while i < len(s):
        for lat, gr in _G2GR:
            if s.startswith(lat, i):
                out.append(gr)
                i += len(lat)
                break
        else:
            out.append(_G2GR_SINGLE.get(s[i], s[i]))
            i += 1
    txt = "".join(out)
    return re.sub(r"σ(?=$|[^\w])", "ς", txt)


def greek_to_greeklish(s: str) -> str:
    """Transliterate Greek script to standard search-friendly Latin Greeklish (e.g. 'Haris Alexiou')."""
    txt = strip_accents((s or "").lower())
    for gr, lat in _GR2LAT_DIGRAPHS:
        txt = txt.replace(gr, lat)
    return "".join(_GR2LAT_SINGLE.get(ch, ch) for ch in txt)


def loose_key(s: str) -> str:
    """Script-insensitive artist/title key: Greeklish and Greek spellings collapse together."""
    base = s if has_greek(s) else greeklish_to_greek(s)
    return phonetic_key(base).replace("v", "b")


def tokens(s: str) -> set[str]:
    pk = phonetic_key(s)
    return {t for t in pk.split() if (len(t) >= 2 or t.isdigit()) and t not in STOPWORDS}


def is_needs_artist(artist: str) -> bool:
    n = norm_gr(artist)
    return not n or n in {"προσ ελεγχο", "unknown", "unknown artist", "various", "various artists", "va"}


def find_near_matches(
    rows: list[dict],
    artist: str,
    title: str,
    exclude_id: int | None = None,
) -> list[dict]:
    """Find exact norm_key or phonetic token near-duplicates across candidate track dicts."""
    nk = track_norm_key(artist, title)
    a_toks = tokens(artist)
    t_clean = strip_parens(title) or title
    t_toks = tokens(t_clean)
    t_base = phonetic_key(t_clean)

    matches: list[dict] = []
    seen_ids: set[int | str] = set()

    for idx, row in enumerate(rows):
        rid = row.get("id", f"row-{idx}")
        if exclude_id is not None and row.get("id") == exclude_id:
            continue
        rnk = row.get("norm_key") or track_norm_key(row.get("artist") or "", row.get("title") or "")
        if rnk == nk and rid not in seen_ids:
            matches.append({**row, "match_type": "exact"})
            seen_ids.add(rid)
            continue
        if not t_base or not t_toks or not a_toks:
            continue
        rt_clean = strip_parens(row.get("title") or "") or (row.get("title") or "")
        if phonetic_key(rt_clean) != t_base:
            continue
        ca_toks = tokens(row.get("artist") or "")
        ct_toks = tokens(rt_clean)
        if not ca_toks or not ct_toks:
            continue
        a_ov = len(a_toks & ca_toks) / min(len(a_toks), len(ca_toks))
        t_jacc = len(t_toks & ct_toks) / len(t_toks | ct_toks)
        if a_ov >= 0.50 and t_jacc >= 0.75 and rid not in seen_ids:
            matches.append({**row, "match_type": "near"})
            seen_ids.add(rid)
    return matches
