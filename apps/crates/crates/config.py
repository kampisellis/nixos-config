"""Configuration, path resolution, credentials, and read-only SQLite access."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

ZFS_BRAKE_PCT = 72
BACKUP_WINDOW_START = (2, 15)
BACKUP_WINDOW_END = (8, 0)
DEFAULT_DISCOVER_ARTIST_CAP = 5
MEGA_DISCOVER_ARTIST_CAP = 12
MEGA_ROCK_CRATES = frozenset({
    "Ξένα/01_Rock & Classic Rock",
    "Ελληνικά/04_Ελληνικό Ροκ",
})
EXCLUDED_CURATION_CRATES = frozenset({"_Προς_Έλεγχο"})
LASTFM_FATAL_ERRORS = frozenset({10, 26, 33})

CRATE_TIERS: dict[str, str] = {
    # Tier A (12)
    "Ελληνικά/04_Ελληνικό Ροκ": "A",
    "Ελληνικά/06_Ποπ & Ελαφρολαϊκό": "A",
    "Ξένα/01_Rock & Classic Rock": "A",
    "Ξένα/02_Pop & 80s-90s Classics": "A",
    "Ξένα/03_Funk - Disco - Soul": "A",
    "Ξένα/04_Jazz - Blues - Lounge": "A",
    "Ξένα/05_Hip-Hop & R&B": "A",
    "Ξένα/06_Reggae - Dub - Ska": "A",
    "Ξένα/07_Electronic - Club/01_House & Dance-Eurodance": "A",
    "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop": "A",
    "Ξένα/08_World - Balkan": "A",
    "Ξένα/09_Soundtracks & Ambient": "A",
    # Tier B (15)
    "Ελληνικά/01_Έντεχνο/01_Μπαλάντες & Βαλς-Ταγκό": "B",
    "Ελληνικά/01_Έντεχνο/02_Ρυθμικά & 8άρια": "B",
    "Ελληνικά/01_Έντεχνο/03_Ζεϊμπέκικα & Χασάπικα": "B",
    "Ελληνικά/01_Έντεχνο/04_Χορευτικά": "B",
    "Ελληνικά/02_Λαϊκό/01_Ζεϊμπέκικα": "B",
    "Ελληνικά/02_Λαϊκό/02_Χασάπικα": "B",
    "Ελληνικά/02_Λαϊκό/03_Χασαποσέρβικα": "B",
    "Ελληνικά/02_Λαϊκό/04_Ρούμπες": "B",
    "Ελληνικά/02_Λαϊκό/05_Τσιφτετέλια": "B",
    "Ελληνικά/02_Λαϊκό/06_Καρσιλαμάδες & Λοιπά": "B",
    "Ελληνικά/03_Ρεμπέτικο/01_Ζεϊμπέκικα": "B",
    "Ελληνικά/03_Ρεμπέτικο/02_Χασάπικα": "B",
    "Ελληνικά/03_Ρεμπέτικο/03_Χασαποσέρβικα": "B",
    "Ελληνικά/03_Ρεμπέτικο/04_Καρσιλαμάδες & Λοιπά": "B",
    "Ξένα/07_Electronic - Club/02_Techno": "B",
    # Tier C (14) — hard-locked against auto-curation
    "Ελληνικά/05_Παραδοσιακό & Νησιώτικα/01_Νησιώτικα & Συρτά": "C",
    "Ελληνικά/05_Παραδοσιακό & Νησιώτικα/02_Τσάμικα & Λοιπά": "C",
    "Ελληνικά/05_Παραδοσιακό & Νησιώτικα/03_Λέρικα & Τοπικά": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/01_Παλιοί": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/02_Boom Bap": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/03_DJ Δουλειές": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/04_ΚΝ(Ε)ιτοράπ": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/05_Πειραματισμοί": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/06_Fem Rap": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/07_Ποιητικά": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/08_Drill": "C",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap/09_Λοιπά": "C",
    "Ξένα/07_Electronic - Club/04_Psytrance & Trance": "C",
    "_Προς_Έλεγχο": "C",
}

TIER_C_CRATES = frozenset(k for k, v in CRATE_TIERS.items() if v == "C")

TITLE_NOISE_RE = re.compile(
    r"\b(skit|intro|outro|interlude|prelude|reprise|bonus|hidden\s*track|commentary|"
    r"interview|spoken|silence|dj\s*tool|acapella|instrumental|karaoke|demo|rough\s*mix|"
    r"alternate|alt\s*take|remix|rmx|club\s*mix|radio\s*edit|live|unplugged|acoustic|"
    r"medley|megamix|mashup)\b",
    re.IGNORECASE,
)

SHORT_NOISE_RE = re.compile(
    r"\b(skit|intro|outro|interlude|prelude|commentary|interview|spoken|silence|karaoke)\b",
    re.IGNORECASE,
)

REMIX_EXEMPT_CRATE_PREFIXES = ("Ξένα/07_Electronic - Club/",)
REMIX_EXEMPT_CRATES = frozenset({"Ξένα/06_Reggae - Dub - Ska"})

# Studio remasters / album remixes, e.g. "(Remix 2019)", "(2018 Remix)", "(Remastered 2011)"
YEAR_REMIX_RE = re.compile(
    r"\b((19|20)\d{2}\s+remix|remix\s+(19|20)\d{2}|remaster(ed)?)\b",
    re.IGNORECASE,
)

HARD_NOISE_TOKEN_RE = re.compile(
    r"\b(skit|interlude|commentary|interview|spoken\s*word|spoken|karaoke|hidden\s*track|"
    r"silence|rough\s*mix|demo|dj\s*tool|acapella)\b",
    re.IGNORECASE,
)

FULL_TITLE_NOISE_RE = re.compile(
    r"^\s*(intro|outro|skit|interlude|prelude|silence)\s*$",
    re.IGNORECASE,
)

SHORT_SKIT_KEYWORD_RE = re.compile(
    r"\b(skit|intro|outro|interlude|prelude|commentary|interview|spoken|silence)\b",
    re.IGNORECASE,
)

VERSION_TAG_RE = re.compile(
    r"\b(live|unplugged|acoustic|alternate|alt\s*take|remix|rmx|club\s*mix|radio\s*edit|"
    r"instrumental|extended|dub)\b",
    re.IGNORECASE,
)

PRUNE_TSV_FIELDS = [
    "decision", "tier", "quality", "dur", "art_cnt", "artist", "title", "reason", "crate_rel", "track_id",
]

ADD_TSV_FIELDS = [
    "decision", "verify", "route_check", "target_crate", "artist", "title",
    "mb_album_year", "mb_recording_id", "sources", "score", "wishlist_line", "why",
]

BACKLOG_FIELDS = [
    "batch_id", "status", "runs_in_wishlist", "target_crate",
    "artist", "title", "norm_key", "wishlist_line", "added_at", "updated_at",
]


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings for the Crates web app."""

    audio_root: Path
    dj_curate_bin: str
    slskd_url: str
    origin: str
    credentials_dir: str
    port: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            audio_root=Path(os.environ.get("CRATES_AUDIO_ROOT", "/mnt/nas-data/Giannis/Library/Audio")),
            dj_curate_bin=os.environ.get("CRATES_DJ_CURATE_BIN", "dj-curate"),
            slskd_url=os.environ.get("CRATES_SLSKD_URL", "http://127.0.0.1:5030").rstrip("/"),
            origin=os.environ.get("CRATES_ORIGIN", "https://crates.kampisellis.com").rstrip("/"),
            credentials_dir=os.environ.get("CREDENTIALS_DIRECTORY", ""),
            port=int(os.environ.get("CRATES_PORT", "5040")),
        )

    @property
    def tools_dir(self) -> Path:
        return self.audio_root / "_tools"

    @property
    def db_path(self) -> Path:
        return self.tools_dir / "music_catalog.db"

    @property
    def crates_schema_path(self) -> Path:
        return self.tools_dir / "crates_schema.json"

    @property
    def curation_dir(self) -> Path:
        return self.tools_dir / "curation"

    @property
    def authority_seeds_path(self) -> Path:
        return self.curation_dir / "authority_seeds.json"

    @property
    def pinned_path(self) -> Path:
        return self.curation_dir / "pinned.json"

    @property
    def discover_cache_path(self) -> Path:
        return self.curation_dir / "discover_cache.json"

    @property
    def backlog_path(self) -> Path:
        return self.curation_dir / "wishlist_backlog.tsv"

    @property
    def stalled_path(self) -> Path:
        return self.curation_dir / "wishlist_stalled.tsv"

    @property
    def drain_log_path(self) -> Path:
        return self.curation_dir / "drain.log"

    @property
    def drain_lock_path(self) -> Path:
        return self.tools_dir / ".drain.lock"

    @property
    def pipeline_lock_path(self) -> Path:
        return self.tools_dir / ".pipeline.lock"

    @property
    def wishlist_lock_path(self) -> Path:
        return self.tools_dir / ".wishlist.lock"

    @property
    def wishlist_path(self) -> Path:
        return self.audio_root / "wishlist.md"

    @property
    def trash_pruned_root(self) -> Path:
        return self.audio_root / "_Trash_Review" / "curation_pruned"


def read_credential_key(
    cred_filename: str,
    env_name: str,
    credentials_dir: str = "",
    fallback_path: str = "",
) -> str:
    """Read a secret value from env, systemd LoadCredential, or readable fallback file without logging."""
    direct = os.environ.get(env_name, "").strip()
    if direct:
        if env_name == "SLSKD_API_KEY" and ";" in direct:
            return direct.split(";")[-1].strip()
        return direct

    candidates: list[Path] = []
    if credentials_dir:
        candidates.append(Path(credentials_dir) / cred_filename)
    if fallback_path:
        candidates.append(Path(fallback_path))

    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == env_name:
                val = v.strip().strip('"').strip("'")
                if env_name == "SLSKD_API_KEY" and ";" in val:
                    val = val.split(";")[-1].strip()
                return val
    return ""


def open_db_ro(db_path: Path) -> sqlite3.Connection:
    """Open music_catalog.db strictly read-only via SQLite URI."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn
