"""Offline pytest suite for Crates web app (0 real network calls, temp DB/files)."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

APPS_DIR = Path(__file__).resolve().parent.parent
if str(APPS_DIR) not in sys.path:
    sys.path.insert(0, str(APPS_DIR))

from crates.config import Settings  # noqa: E402
from crates.main import create_app  # noqa: E402
from crates.services.prune_proposals import generate_prune_proposals  # noqa: E402

_V2_CRATES = [
    "Ελληνικά/01_Έντεχνο",
    "Ελληνικά/02_Λαϊκό",
    "Ελληνικά/03_Ρεμπέτικο",
    "Ελληνικά/04_Ελληνικό Ροκ",
    "Ελληνικά/05_Παραδοσιακό & Νησιώτικα",
    "Ελληνικά/06_Ποπ & Ελαφρολαϊκό",
    "Ελληνικά/07_Ελληνικό Hip-Hop & Rap",
    "Ξένα/01_Classic, Psychedelic & Garage Rock",
    "Ξένα/02_Alternative, Indie & New Wave",
    "Ξένα/03_Hard Rock, Punk & Metal",
    "Ξένα/04_Pop & 80s-90s Classics",
    "Ξένα/05_Funk - Disco - Soul",
    "Ξένα/06_Jazz - Blues - Lounge",
    "Ξένα/07_Hip-Hop & R&B",
    "Ξένα/08_Reggae - Dub - Ska",
    "Ξένα/09_House & Dance-Eurodance",
    "Ξένα/10_Techno",
    "Ξένα/11_Downtempo, Trip-Hop & Breakbeat",
    "Ξένα/12_Psytrance & Trance",
    "Ξένα/13_World - Balkan",
    "Ξένα/14_Soundtracks & Ambient",
    "_Προς_Έλεγχο",
]

SCHEMA_SQL = """
CREATE TABLE tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    norm_key TEXT UNIQUE NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    language TEXT DEFAULT '',
    genre TEXT DEFAULT '',
    rhythm TEXT DEFAULT '',
    energy TEXT DEFAULT '',
    tier TEXT DEFAULT 'Catalog',
    crate_rel TEXT DEFAULT '_Προς_Έλεγχο',
    dest_path TEXT DEFAULT '',
    status TEXT NOT NULL,
    quality TEXT,
    upgrade_wanted INTEGER DEFAULT 0,
    sha256 TEXT DEFAULT '',
    fp_hash TEXT DEFAULT '',
    duration_sec REAL DEFAULT 0.0,
    bitrate_kbps INTEGER DEFAULT 0,
    sample_rate INTEGER DEFAULT 0,
    bits_per_sample INTEGER DEFAULT 0,
    source TEXT DEFAULT '',
    youtube_url TEXT DEFAULT '',
    priority INTEGER DEFAULT 30,
    attempts INTEGER DEFAULT 0,
    next_retry_at TEXT,
    last_error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    integrity_status TEXT DEFAULT '',
    authenticity_status TEXT DEFAULT '',
    mb_recording_id TEXT DEFAULT '',
    mb_release_id TEXT DEFAULT '',
    mb_album TEXT DEFAULT '',
    lossless_only INTEGER DEFAULT 0
);
CREATE TABLE download_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    norm_key TEXT NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    target_crate TEXT DEFAULT '',
    batch_id TEXT DEFAULT '',
    source TEXT DEFAULT 'curation',
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER DEFAULT 0,
    lossless_only INTEGER DEFAULT 0,
    youtube_url TEXT DEFAULT '',
    last_error TEXT DEFAULT '',
    next_retry_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(norm_key, batch_id)
);
CREATE INDEX idx_dq_status ON download_queue(status, batch_id);
"""


def _seed_crates_schema(path: Path) -> None:
    crates = []
    for cr in _V2_CRATES:
        if cr == "_Προς_Έλεγχο":
            crates.append({"rel_path": cr, "language": "", "genre": "", "rhythms": []})
        else:
            lang = "Ελληνικά" if cr.startswith("Ελληνικά/") else "Ξένα"
            leaf = cr.split("/")[-1].split("_", 1)[-1]
            crates.append({"rel_path": cr, "language": lang, "genre": leaf, "rhythms": [leaf]})
    path.write_text(json.dumps({"crates": crates}, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def env_fixture(tmp_path: Path, monkeypatch):
    audio_root = tmp_path / "Audio"
    tools_dir = audio_root / "_tools"
    curation_dir = tools_dir / "curation"
    trash_root = audio_root / "_Trash_Review" / "curation_pruned"
    for d in (audio_root, tools_dir, curation_dir, trash_root):
        d.mkdir(parents=True, exist_ok=True)

    _seed_crates_schema(tools_dir / "crates_schema.json")
    (curation_dir / "authority_seeds.json").write_text(
        json.dumps({
            "Ξένα/13_World - Balkan": [
                {"artist": "Goran Bregović", "title": "Ederlezi", "year": 1988, "source": "authority"}
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    db_path = tools_dir / "music_catalog.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_SQL)
    ts = "2026-12-01T10:00:00"
    rows = [
        ("masive atack||teardrop", "Massive Attack", "Teardrop", "Ξένα", "Downtempo", "Downtempo", "CoreDJ", "Ξένα/11_Downtempo, Trip-Hop & Breakbeat", "/tmp/t1.flac", "HAVE_LOSSLESS", "FLAC", 329.0, "Dummy", ts, ts),
        ("portishead||glori box", "Portishead", "Glory Box", "Ξένα", "Downtempo", "Downtempo", "Catalog", "Ξένα/11_Downtempo, Trip-Hop & Breakbeat", "/tmp/t2.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 306.0, "Dummy", ts, ts),
        ("sokratis malamas||prigkipesa", "Σωκράτης Μάλαμας", "Πριγκιπέσα", "Ελληνικά", "Έντεχνο", "Ζεϊμπέκικο", "CoreDJ", "Ελληνικά/01_Έντεχνο", "/tmp/t3.flac", "HAVE_LOSSLESS", "FLAC", 240.0, "", ts, ts),
        ("balkan||skit", "Unknown", "Album Intro", "Ξένα", "World", "World", "Catalog", "Ξένα/13_World - Balkan", "/tmp/t4.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 45.0, "", ts, ts),
    ]
    conn.executemany(
        """
        INSERT INTO tracks(norm_key, artist, title, language, genre, rhythm, tier, crate_rel, dest_path, status, quality, duration_sec, mb_album, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        rows,
    )
    conn.execute(
        """
        INSERT INTO download_queue(norm_key, artist, title, target_crate, batch_id, source, status, attempts, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        """,
        ("goran bregovits||kalashnikov", "Goran Bregović", "Kalashnikov", "Ξένα/13_World - Balkan", "B_STALL", "curation", "STALLED", 2, ts, ts),
    )
    conn.commit()
    conn.close()

    # Seed B0 batch
    b0 = curation_dir / "B0"
    b0.mkdir()
    (b0 / "B0_summary.md").write_text("# B0 Summary\nPilot batch.", encoding="utf-8")
    (b0 / "B0_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n"
        "PRUNE\tCatalog\tMP3\t306.0\t1\tPortishead\tGlory Box\tDISCOG_FILLER\tΞένα/11_Downtempo, Trip-Hop & Breakbeat\t2\n"
        "KEEP\tCoreDJ\tFLAC\t329.0\t1\tMassive Attack\tTeardrop\tCORE_DJ\tΞένα/11_Downtempo, Trip-Hop & Breakbeat\t1\n",
        encoding="utf-8",
    )
    (b0 / "B0_add.tsv").write_text(
        "decision\tverify\troute_check\ttarget_crate\tartist\ttitle\tmb_album_year\tmb_recording_id\tsources\tscore\twishlist_line\twhy\n"
        "ADD\tMB_OK\tOK\tΞένα/13_World - Balkan\tShantel\tDisko Partizani\tDisko Partizani (2007)\tmb-1\tauthority:test\t90.0\tShantel - Disko Partizani [World - Balkan | World - Balkan]\tTest\n",
        encoding="utf-8",
    )
    (b0 / "B0_rejected_adds.tsv").write_text("reason\ttarget_crate\tartist\ttitle\tdetail\n", encoding="utf-8")
    (audio_root / "wishlist.md").write_text("# Wishlist\n", encoding="utf-8")

    # Mock dj-curate binary that handles export/discover/apply/undo/drain/queue-* against the test DB
    mock_bin = tmp_path / "mock-dj-curate"
    mock_log = tmp_path / "mock_calls.log"
    mock_bin.write_text(
        f"""#!/usr/bin/env python3
import fcntl, json, os, signal, sqlite3, sys, time
from pathlib import Path

sys.path.insert(0, {str(APPS_DIR)!r})
from crates.normalize import track_norm_key

log_file = Path({str(mock_log)!r})
with open(log_file, "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")

cmd = sys.argv[1]
tools_dir = Path({str(tools_dir)!r})
curation_dir = Path({str(curation_dir)!r})
db_path = Path({str(db_path)!r})

def _arg_val(flag, default=""):
    if flag in sys.argv:
        idx = sys.argv.index(flag)
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return default

if cmd == "apply":
    if "--dry-run" in sys.argv:
        print("[apply --dry-run] batch=B0: would_prune=1, would_enqueue=1/1")
    else:
        print("[apply] ok")
elif cmd == "undo":
    print("[undo --dry-run] batch=B0: would_restore=1" if "--dry-run" in sys.argv else "[undo] restored=1")
elif cmd == "queue-add":
    art = _arg_val("--artist")
    tit = _arg_val("--title")
    tc = _arg_val("--target-crate")
    force = "--force" in sys.argv
    nk = track_norm_key(art, tit)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    matches = [dict(r) for r in conn.execute("SELECT artist, title, crate_rel, quality, status FROM tracks WHERE norm_key=?", (nk,)).fetchall()]
    if matches and not force:
        conn.close()
        print(json.dumps({{"added": False, "duplicate": True, "id": None, "norm_key": nk, "target_crate": tc, "matches": matches}}))
        sys.exit(0)
    ts = "2026-12-06T12:00:00"
    cur = conn.execute(
        \"\"\"INSERT INTO download_queue(norm_key, artist, title, target_crate, batch_id, source, status, attempts, created_at, updated_at)
           VALUES (?, ?, ?, ?, 'MANUAL', 'ui', 'PENDING', 0, ?, ?)
           ON CONFLICT(norm_key, batch_id) DO UPDATE SET status='PENDING', target_crate=excluded.target_crate, updated_at=excluded.updated_at\"\"\",
        (nk, art, tit, tc, ts, ts),
    )
    conn.commit()
    qid = conn.execute("SELECT id FROM download_queue WHERE norm_key=? AND batch_id='MANUAL'", (nk,)).fetchone()[0]
    conn.close()
    print(json.dumps({{"added": True, "duplicate": bool(matches), "id": qid, "norm_key": nk, "target_crate": tc, "matches": matches}}))
elif cmd == "queue-remove":
    qid = _arg_val("--id")
    raw_ids = _arg_val("--ids")
    nk = _arg_val("--norm-key")
    batch = _arg_val("--batch")
    status_f = _arg_val("--status").upper()
    conn = sqlite3.connect(str(db_path))
    where = [f"status = '{{status_f}}'" if status_f in {{"PENDING", "STALLED"}} else "status IN ('PENDING', 'STALLED')"]
    params = []
    ids_list = []
    if qid:
        ids_list.append(int(qid))
    if raw_ids:
        ids_list.extend(int(x) for x in raw_ids.split(",") if x.strip())
    if ids_list:
        where.append("id IN (" + ",".join("?" for _ in ids_list) + ")")
        params.extend(ids_list)
    if nk:
        where.append("norm_key=?")
        params.append(nk)
    if batch:
        where.append("batch_id=?")
        params.append(batch)
    cur = conn.execute(f"DELETE FROM download_queue WHERE {{' AND '.join(where)}}", tuple(params))
    conn.commit()
    deleted = int(cur.rowcount or 0)
    conn.close()
    print(json.dumps({{"removed": deleted > 0, "deleted": deleted}}))
elif cmd == "move-track":
    tid = int(_arg_val("--track-id"))
    tc = _arg_val("--target-crate")
    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT crate_rel, quality, status FROM tracks WHERE id=?", (tid,)).fetchone()
    if not row:
        conn.close()
        print("Track not found", file=sys.stderr)
        sys.exit(1)
    lang = "Ελληνικά" if tc.startswith("Ελληνικά/") else ("Ξένα" if tc.startswith("Ξένα/") else "")
    new_st = "NEEDS_CRATE_REVIEW" if tc == "_Προς_Έλεγχο" else ("HAVE_LOSSLESS" if row[1] == "FLAC" else "HAVE_LOSSY_UPGRADE")
    conn.execute("UPDATE tracks SET crate_rel=?, language=?, status=? WHERE id=?", (tc, lang, new_st, tid))
    conn.commit()
    conn.close()
    print(json.dumps({{"moved": True, "track_id": tid, "from_crate": row[0], "to_crate": tc, "status": new_st}}, ensure_ascii=False))
elif cmd == "queue-requeue":
    batch = _arg_val("--batch")
    conn = sqlite3.connect(str(db_path))
    if batch:
        cur = conn.execute("UPDATE download_queue SET status='PENDING', attempts=0 WHERE status='STALLED' AND batch_id=?", (batch,))
    else:
        cur = conn.execute("UPDATE download_queue SET status='PENDING', attempts=0 WHERE status='STALLED'")
    conn.commit()
    req = int(cur.rowcount or 0)
    rem = int(conn.execute("SELECT count(*) FROM download_queue WHERE status='STALLED'").fetchone()[0])
    conn.close()
    print(json.dumps({{"requeued": req, "remaining_stalled": rem}}))
elif cmd == "export":
    b = sys.argv[sys.argv.index("--batch") + 1]
    bdir = curation_dir / b
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / f"{{b}}_inventory.tsv").write_text(
        "track_id\\tcrate_rel\\ttier\\tquality\\tduration_sec\\tartist\\ttitle\\tsource\\tartist_crate_cnt\\tflags\\n"
        "2\\tΞένα/11_Downtempo, Trip-Hop & Breakbeat\\tCatalog\\tMP3\\t306.0\\tPortishead\\tGlory Box\\ttest\\t1\\tVA_SINGLE\\n",
        encoding="utf-8",
    )
elif cmd == "discover":
    b = sys.argv[sys.argv.index("--batch") + 1]
    bdir = curation_dir / b
    (bdir / f"{{b}}_add.tsv").write_text(
        "decision\\tverify\\troute_check\\ttarget_crate\\tartist\\ttitle\\tmb_album_year\\tmb_recording_id\\tsources\\tscore\\twishlist_line\\twhy\\n",
        encoding="utf-8",
    )
elif cmd == "drain":
    lock_fp = open(tools_dir / ".drain.lock", "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("LOCK_CONFLICT", file=sys.stderr)
        sys.exit(2)
    stop = [False]
    def _sig(_s, _f):
        stop[0] = True
    signal.signal(signal.SIGTERM, _sig)
    print("[drain] started", flush=True)
    for _ in range(40):
        if stop[0]:
            print("[drain] Paused cleanly by SIGTERM.", flush=True)
            break
        time.sleep(0.05)
    fcntl.flock(lock_fp, fcntl.LOCK_UN)
    lock_fp.close()
""",
        encoding="utf-8",
    )
    mock_bin.chmod(mock_bin.stat().st_mode | stat.S_IXUSR)

    settings = Settings(
        audio_root=audio_root,
        dj_curate_bin=str(mock_bin),
        slskd_url="http://127.0.0.1:59999",
        origin="https://crates.kampisellis.com",
        credentials_dir="",
        port=5040,
    )

    monkeypatch.setattr("crates.services.jobs.get_zfs_status", lambda: {
        "available": True, "brake_threshold": 72, "brake_tripped": False,
        "pools": [{"name": "tank", "capacity_pct": 57, "health": "ONLINE", "level": "ok", "size_h": "928G", "alloc_h": "530G", "free_h": "398G"}],
    })
    monkeypatch.setattr("crates.routers.overview.get_zfs_status", lambda: {
        "available": True, "brake_threshold": 72, "brake_tripped": False,
        "pools": [{"name": "tank", "capacity_pct": 57, "health": "ONLINE", "level": "ok", "size_h": "928G", "alloc_h": "530G", "free_h": "398G"}],
    })
    _real_subprocess_run = subprocess.run
    monkeypatch.setattr(
        "crates.services.system.subprocess.run",
        lambda cmd, *a, **kw: (
            mock.MagicMock(returncode=1, stdout="")
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] in {"systemctl", "zpool"}
            else _real_subprocess_run(cmd, *a, **kw)
        ),
    )
    monkeypatch.setattr("crates.services.system.requests.get", mock.MagicMock(side_effect=RuntimeError("offline")))

    app = create_app(settings)
    client = TestClient(app)
    return {
        "client": client,
        "settings": settings,
        "mock_log": mock_log,
        "curation_dir": curation_dir,
        "db_path": db_path,
    }


def test_01_health_tabs_and_csrf_origin_guard(env_fixture):
    c: TestClient = env_fixture["client"]
    assert c.get("/health").json() == {"status": "ok"}
    for path in ("/overview", "/crates", "/curation", "/downloads"):
        r = c.get(path)
        assert r.status_code == 200

    # Rejects missing Origin / bad Origin on POST
    r_bad = c.post("/api/wishlist/add", json={"artist": "A", "title": "B"})
    assert r_bad.status_code == 403

    r_evil = c.post(
        "/api/wishlist/add",
        headers={"Origin": "https://evil.example.com"},
        json={"artist": "A", "title": "B"},
    )
    assert r_evil.status_code == 403

    # Accepts configured Origin and Referer+X-Requested-With
    r_ok = c.post(
        "/api/wishlist/add",
        headers={"Origin": "https://crates.kampisellis.com"},
        json={"artist": "Morcheeba", "title": "The Sea", "target_crate": "Ξένα/11_Downtempo, Trip-Hop & Breakbeat"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["added"] is True


def test_02_crates_unlocked_and_batch_bounds(env_fixture):
    from crates.services.curation import validate_batch_crates

    c: TestClient = env_fixture["client"]
    mock_log: Path = env_fixture["mock_log"]
    h = {"Origin": "https://crates.kampisellis.com"}

    crates_data = c.get("/api/crates").json()["crates"]
    assert len(crates_data) == 22
    music_crates = [x for x in crates_data if x["crate_rel"] != "_Προς_Έλεγχο"]
    staging_crates = [x for x in crates_data if x["crate_rel"] == "_Προς_Έλεγχο"]
    assert len(music_crates) == 21
    assert all(not x["locked"] for x in music_crates)
    assert len(staging_crates) == 1 and staging_crates[0]["locked"] is True

    res_c = validate_batch_crates(
        env_fixture["settings"],
        ["Ελληνικά/07_Ελληνικό Hip-Hop & Rap"],
    )
    assert res_c == ["Ελληνικά/07_Ελληνικό Hip-Hop & Rap"]

    # _Προς_Έλεγχο staging crate must still be rejected
    r_stg = c.post("/api/batches/create", headers=h, json={"crates": ["_Προς_Έλεγχο"]})
    assert r_stg.status_code == 400

    # Reject >15 crates or 0 crates
    r_0 = c.post("/api/batches/create", headers=h, json={"crates": []})
    assert r_0.status_code == 400

    sixteen = [x["crate_rel"] for x in music_crates][:16]
    r_16 = c.post("/api/batches/create", headers=h, json={"crates": sixteen})
    assert r_16.status_code == 400

    # include_lb defaults to False (authority-only); opt-in passes --include-lb
    for bid, inc_lb in [("B_DEF", False), ("B_LB", True)]:
        rb = c.post(
            "/api/batches/create",
            headers=h,
            json={"crates": ["Ξένα/13_World - Balkan"], "batch_id": bid, "offline": True, "include_lb": inc_lb},
        )
        assert rb.status_code == 200
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if not c.get("/api/jobs").json()["pipeline_running"]:
                break
            time.sleep(0.05)

    calls = mock_log.read_text(encoding="utf-8").splitlines()
    disc_def = [ln for ln in calls if ln.startswith("discover ") and "--batch B_DEF" in ln][0]
    disc_lb = [ln for ln in calls if ln.startswith("discover ") and "--batch B_LB" in ln][0]
    assert "--include-lb" not in disc_def
    assert "--include-lb" in disc_lb


def test_03_deterministic_prune_proposals_and_greek_safeguard(env_fixture):
    settings: Settings = env_fixture["settings"]
    bdir = settings.curation_dir / "B_PROP"
    bdir.mkdir(parents=True)
    cr_en = "Ξένα/13_World - Balkan"
    cr_gr = "Ελληνικά/01_Έντεχνο"

    inv_rows = [
        # CoreDJ protected even with noise title
        {"track_id": "10", "crate_rel": cr_en, "tier": "CoreDJ", "quality": "FLAC", "duration_sec": "240.0", "artist": "Goran Bregović", "title": "Intro Live", "source": "s", "artist_crate_cnt": "1", "flags": "CORE_DJ"},
        # Short skit -> PRUNE
        {"track_id": "11", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "42.0", "artist": "Random", "title": "Skit", "source": "s", "artist_crate_cnt": "1", "flags": "SHORT<90s;TITLE_NOISE"},
        # Same crate dup -> keep 12 (FLAC), prune 13 (MP3)
        {"track_id": "12", "crate_rel": cr_en, "tier": "Catalog", "quality": "FLAC", "duration_sec": "210.0", "artist": "Shantel", "title": "Disko Boy", "source": "s", "artist_crate_cnt": "2", "flags": ""},
        {"track_id": "13", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "210.0", "artist": "Shantel", "title": "Disko Boy", "source": "s", "artist_crate_cnt": "2", "flags": ""},
        # Cross crate dup -> PRUNE
        {"track_id": "14", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "200.0", "artist": "Manu Dibango", "title": "Soul Makossa", "source": "s", "artist_crate_cnt": "1", "flags": "CROSS_CRATE_DUP:Ξένα/05_Funk - Disco - Soul"},
        # VA Single -> KEEP
        {"track_id": "15", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "220.0", "artist": "One Hit", "title": "Good Track", "source": "s", "artist_crate_cnt": "1", "flags": "VA_SINGLE"},
    ]
    # 10 Greek bloat tracks with 0 LB/Last.fm matches -> safe REVIEW_BLOAT KEEP
    for i in range(10):
        inv_rows.append({
            "track_id": str(20 + i), "crate_rel": cr_gr, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "215.0", "artist": "Έλληνας Καλλιτέχνης", "title": f"Τραγούδι {i}",
            "source": "s", "artist_crate_cnt": "10", "flags": "",
        })
    # 10 Foreign bloat tracks with LB popularity -> keep top 5, prune 5
    for i in range(10):
        inv_rows.append({
            "track_id": str(40 + i), "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "215.0", "artist": "Bloat Band", "title": f"Track {i}",
            "source": "s", "artist_crate_cnt": "10", "flags": "",
        })

    from crates.services.tsv_io import write_tsv
    write_tsv(
        bdir / "B_PROP_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv_rows,
    )

    fake_pop = {
        "lb_tracks": {f"track {i}": (100000 - i * 5000 if i < 5 else 3000) for i in range(10)},
        "top1_lb": 100000,
        "dz_tracks": {},
        "top1_dz": 0,
    }
    empty_pop = {"lb_tracks": {}, "top1_lb": 0, "dz_tracks": {}, "top1_dz": 0}

    def _mock_pop(artist, sess, cache):
        return fake_pop if artist == "Bloat Band" else empty_pop

    with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", side_effect=_mock_pop):
        res = generate_prune_proposals(settings, "B_PROP", [cr_en, cr_gr], offline=False)

    assert res["total"] == len(inv_rows)
    from crates.services.tsv_io import read_tsv
    out = {r["track_id"]: r for r in read_tsv(bdir / "B_PROP_prune.tsv")}
    assert out["10"]["decision"] == "KEEP"
    assert out["11"]["decision"] == "PRUNE"
    assert out["12"]["decision"] == "KEEP"
    assert out["13"]["decision"] == "PRUNE" and out["13"]["reason"] == "SAME_CRATE_DUP"
    assert out["14"]["decision"] == "PRUNE" and out["14"]["reason"] == "CROSS_CRATE_DUP -> keep in Ξένα/05_Funk - Disco - Soul"
    assert out["15"]["decision"] == "KEEP" and out["15"]["reason"] == "VA_SINGLE"
    # Greek bloat kept safely
    assert all(out[str(20 + i)]["decision"] == "KEEP" and out[str(20 + i)]["reason"] == "KEEP_LOW_DATA" for i in range(10))
    # Foreign bloat trimmed to 5
    kept_bloat = [i for i in range(10) if out[str(40 + i)]["decision"] == "KEEP"]
    pruned_bloat = [i for i in range(10) if out[str(40 + i)]["decision"] == "PRUNE"]
    assert kept_bloat == [0, 1, 2, 3, 4]
    assert pruned_bloat == [5, 6, 7, 8, 9]


def test_04_curation_uniform_toggles_legacy_compat_and_reason_labels(env_fixture):
    c: TestClient = env_fixture["client"]
    h = {"Origin": "https://crates.kampisellis.com"}

    # Legacy B0 batch loads cleanly and former CoreDJ tracks can now be toggled uniformly
    page = c.get("/curation?batch=B0")
    assert page.status_code == 200
    assert "CoreDJ" not in page.text

    r1 = c.post("/api/batches/B0/prune", headers=h, json={"updates": [{"track_id": "1", "decision": "PRUNE"}]})
    assert r1.status_code == 200
    assert r1.json()["changed"] == 1 and r1.json()["protected_skipped"] == 0

    r2 = c.post(
        "/api/batches/B0/prune-artist",
        headers=h,
        json={"crate_rel": "Ξένα/11_Downtempo, Trip-Hop & Breakbeat", "artist": "Massive Attack", "decision": "KEEP"},
    )
    assert r2.status_code == 200
    assert r2.json()["changed"] == 1 and r2.json()["protected_coredj"] == 0

    # Can toggle other tracks and ADD/SKIP
    r3 = c.post("/api/batches/B0/prune", headers=h, json={"updates": [{"track_id": "2", "decision": "KEEP"}]})
    assert r3.json()["changed"] == 1 and r3.json()["prune_marked"] == 0

    r4 = c.post("/api/batches/B0/add", headers=h, json={"updates": [{"index": 0, "decision": "SKIP"}]})
    assert r4.json()["changed"] == 1 and r4.json()["add_marked"] == 0

    # Verify Greek formatting for new Safe Default & Hard Rule reason codes
    from crates.routers import format_prune_reason
    assert format_prune_reason("NON_STUDIO_DUP") == "Μη-studio διπλότυπο"
    assert format_prune_reason("KEEP_LOW_DATA") == "Ασφαλής διατήρηση (ελλιπή δεδομένα)"
    assert format_prune_reason("UNRECOGNIZED_SAFE") == "Ασφαλής διατήρηση (μη αναγνωρισμένο)"
    assert format_prune_reason("KEEP_SAFE (10.0%)") == "Ασφαλής διατήρηση (10.0%)"
    assert format_prune_reason("DISCOG_FILLER (3.0% of #1)") == "Filler δισκογραφίας (3.0% of #1)"
    assert "Funk - Disco - Soul" in format_prune_reason("CROSS_CRATE_DUP -> keep in Ξένα/05_Funk - Disco - Soul")


def test_05_drain_zero_self_deadlock_mutual_exclusion_and_pause(env_fixture):
    c: TestClient = env_fixture["client"]
    settings: Settings = env_fixture["settings"]
    h = {"Origin": "https://crates.kampisellis.com"}

    # Start drain — child itself acquires .drain.lock without deadlocking
    r = c.post("/api/drain/start", headers=h, json={"batch": "B0", "lossless_only": True})
    assert r.status_code == 200
    time.sleep(0.25)

    # While running, a second drain or execute or requeue-stalled is blocked (409)
    assert c.post("/api/drain/start", headers=h, json={"batch": "B0"}).status_code == 409
    assert c.post("/api/batches/B0/execute", headers=h, json={"prune_only": True}).status_code == 409
    assert c.post("/api/stalled/requeue", headers=h, json={}).status_code == 409

    # Pause cleanly via SIGTERM
    rp = c.post("/api/drain/pause", headers=h, json={})
    assert rp.status_code == 200

    deadline = time.time() + 5.0
    while time.time() < deadline:
        st = c.get("/api/jobs").json()
        if not st["drain_running"] and not st["drain_locked"]:
            break
        time.sleep(0.1)
    st = c.get("/api/jobs").json()
    assert st["drain_running"] is False
    assert st["drain_locked"] is False

    # External lock simulation: pause must return 409 and NOT kill external lock
    with open(settings.drain_lock_path, "a+", encoding="utf-8") as ext_fp:
        fcntl.flock(ext_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            st_ext = c.get("/api/jobs").json()
            assert st_ext["external_drain_active"] is True
            assert c.post("/api/drain/pause", headers=h, json={}).status_code == 409
        finally:
            fcntl.flock(ext_fp, fcntl.LOCK_UN)


def test_06_execute_prune_only_and_wishlist_dedup_and_requeue(env_fixture):
    c: TestClient = env_fixture["client"]
    mock_log: Path = env_fixture["mock_log"]
    h = {"Origin": "https://crates.kampisellis.com"}

    # Prune-only passes --prune-only and does NOT spawn drain
    re = c.post(
        "/api/batches/B0/execute",
        headers=h,
        json={"prune_only": True, "start_drain_after": True},
    )
    assert re.status_code == 200
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not c.get("/api/jobs").json()["pipeline_running"]:
            break
        time.sleep(0.05)

    calls = mock_log.read_text(encoding="utf-8")
    assert "apply --batch B0 --confirm --prune-only" in calls
    assert "drain" not in calls

    # Greek phonetic dedup check ("Σωκράτης Μάλαμας - Πριγκιπέσα" already in DB)
    dd = c.get("/api/wishlist/dedup", params={"artist": "Σωκρατης Μαλαμας", "title": "Πριγκιπεσα"}).json()
    assert dd["duplicate"] is True
    assert dd["matches"][0]["source"] == "library"

    # Requeue stalled resets STALLED -> PENDING in download_queue
    rq = c.post("/api/stalled/requeue", headers=h, json={})
    assert rq.status_code == 200
    assert rq.json()["requeued"] == 1
    assert rq.json()["remaining_stalled"] == 0

    # Queue add & remove by id
    qa = c.post(
        "/api/wishlist/add",
        headers=h,
        json={"artist": "Bonobo", "title": "Cirrus", "target_crate": "Ξένα/11_Downtempo, Trip-Hop & Breakbeat"},
    )
    assert qa.status_code == 200
    assert qa.json()["added"] is True
    qid = qa.json()["id"]
    assert qid is not None

    qr = c.post("/api/wishlist/remove", headers=h, json={"id": qid})
    assert qr.status_code == 200
    assert qr.json()["removed"] is True


def test_07_hard_rules_safe_defaults_and_cross_crate_winner(env_fixture):
    settings: Settings = env_fixture["settings"]
    bdir = settings.curation_dir / "B_HARD"
    bdir.mkdir(parents=True)
    cr_rock = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    cr_house = "Ξένα/09_House & Dance-Eurodance"
    cr_pop = "Ξένα/04_Pop & 80s-90s Classics"
    cr_funk = "Ξένα/05_Funk - Disco - Soul"

    def row(tid, cr, artist, title, dur, quality="MP3", cnt=1, flags=""):
        return {
            "track_id": str(tid), "crate_rel": cr, "tier": "Catalog", "quality": quality,
            "duration_sec": str(dur), "artist": artist, "title": title, "source": "s",
            "artist_crate_cnt": str(cnt), "flags": flags,
        }

    inv_rows = [
        # 1. Must all stay KEEP
        row(100, cr_rock, "Opus", "Live Is Life", 257.0),
        row(101, cr_rock, "Guns N' Roses", "Live and Let Die", 184.0),
        row(102, cr_rock, "Pink Floyd", "Time (Remix 2019)", 413.0),
        row(103, cr_house, "Alice Deejay", "Better Off Alone (Signum Remix)", 215.0),
        row(104, cr_rock, "Some Folk Singer", "A Short Song", 75.0),
        # 2. Skits
        row(110, cr_rock, "Skit Maker", "Whatever", 38.0),
        row(111, cr_rock, "Interlude Maker", "Bridge (Interlude)", 65.0),
        # 3. Studio vs live duplicate in same crate (live is FLAC, longer)
        row(120, cr_rock, "Band", "Song", 210.0, "MP3", 2),
        row(121, cr_rock, "Band", "Song (Live)", 320.0, "FLAC", 2),
        # 4. Cross-crate duplicate, both crates in the batch
        row(130, cr_funk, "Dupe Artist", "Dupe Song", 200.0, "MP3", 1, f"CROSS_CRATE_DUP:{cr_pop}"),
        row(131, cr_pop, "Dupe Artist", "Dupe Song", 200.0, "FLAC", 1, f"CROSS_CRATE_DUP:{cr_funk}"),
    ]
    # 5. Various Artists must never trigger bloat pruning
    for i in range(12):
        inv_rows.append(row(200 + i, cr_funk, "Various Artists", f"Comp Track {i}", 215.0, "MP3", 12))

    from crates.services.tsv_io import read_tsv, write_tsv
    write_tsv(
        bdir / "B_HARD_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv_rows,
    )

    seen_artists: list[str] = []

    def _mock_pop(artist, sess, cache, lfm_key):
        seen_artists.append(artist)
        return {}

    with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", side_effect=_mock_pop):
        generate_prune_proposals(settings, "B_HARD", [cr_rock, cr_house, cr_pop, cr_funk], offline=False)

    out = {r["track_id"]: r for r in read_tsv(bdir / "B_HARD_prune.tsv")}
    for tid in ("100", "101", "102", "103", "104"):
        assert out[tid]["decision"] == "KEEP", (tid, out[tid]["reason"])

    assert out["110"]["decision"] == "PRUNE" and out["110"]["reason"] == "SKIT_INTERLUDE"
    assert out["111"]["decision"] == "PRUNE" and out["111"]["reason"] == "SKIT_INTERLUDE"

    assert out["120"]["decision"] == "KEEP"
    assert out["121"]["decision"] == "PRUNE" and out["121"]["reason"] == "NON_STUDIO_DUP"

    assert out["131"]["decision"] == "KEEP"
    assert out["130"]["decision"] == "PRUNE"
    assert out["130"]["reason"] == f"CROSS_CRATE_DUP -> keep in {cr_pop}"

    assert "Various Artists" not in seen_artists
    assert all(out[str(200 + i)]["decision"] == "KEEP" for i in range(12))


def test_08_safe_default_rel_pop_confidence_gate_and_deezer_signal(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.services.tsv_io import read_tsv, write_tsv

    cr_en = "Ξένα/06_Jazz - Blues - Lounge"
    cr_gr_b = "Ελληνικά/02_Λαϊκό"

    def pop(lb=None, top1_lb=0, dz=None, top1_dz=0, dz_pos=None):
        if dz and dz_pos is None:
            dz_pos = {k: i + 1 for i, (k, _v) in enumerate(sorted(dz.items(), key=lambda kv: -kv[1]))}
        return {
            "lb_tracks": lb or {}, "top1_lb": top1_lb,
            "dz_tracks": dz or {}, "dz_pos": dz_pos or {}, "top1_dz": top1_dz,
        }

    def run(batch, cr, artist, titles, pop_data):
        bdir = settings.curation_dir / batch
        bdir.mkdir(parents=True)
        inv = [
            {
                "track_id": str(i + 1), "crate_rel": cr, "tier": "Catalog", "quality": "MP3",
                "duration_sec": "215.0", "artist": artist, "title": t, "source": "s",
                "artist_crate_cnt": str(len(titles)), "flags": "",
            }
            for i, t in enumerate(titles)
        ]
        write_tsv(
            bdir / f"{batch}_inventory.tsv",
            ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
            inv,
        )
        with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", return_value=pop_data):
            generate_prune_proposals(settings, batch, [cr], offline=False)
        out = {r["track_id"]: r for r in read_tsv(bdir / f"{batch}_prune.tsv")}
        return [out[str(i + 1)] for i in range(len(titles))]

    # 1. Only 1/10 matched (10% < 40%) -> everything KEEP_LOW_DATA
    titles = [f"Song {i:02d}" for i in range(1, 11)]
    rows = run("B_G1", cr_en, "Artist One", titles, pop(lb={"song 01": 90000}, top1_lb=100000))
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 2. Low artist volume (top1_lb=200 < 500, top1_dz=400 < 1000) -> KEEP_LOW_DATA
    rows = run(
        "B_G2", cr_en, "Artist Two", titles,
        pop(lb={f"song {i:02d}": 200 - i for i in range(1, 11)}, top1_lb=200,
            dz={f"song {i:02d}": 400 - i for i in range(1, 11)}, top1_dz=400),
    )
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 3. Deezer 1-based position: #1-#5 KEEP_TOP, #6-#15 KEEP_POPULAR, #16-#25 KEEP_SAFE, >#25 PRUNE, missing -> UNRECOGNIZED_SAFE
    titles12 = [f"Song {i:02d}" for i in range(1, 13)]
    dz = {f"song {i:02d}": 900000 - i * 10000 for i in range(1, 11)}
    dz_pos = {
        "song 01": 1, "song 02": 2, "song 03": 3, "song 04": 4, "song 05": 5,
        "song 06": 10, "song 07": 12, "song 08": 20, "song 09": 28, "song 10": 35,
    }
    rows = run("B_G3", cr_en, "Artist Three", titles12, pop(dz=dz, top1_dz=900000, dz_pos=dz_pos))
    for r in rows[:5]:
        assert r["decision"] == "KEEP" and r["reason"].startswith("KEEP_TOP")
    for r in rows[5:7]:
        assert r["decision"] == "KEEP" and r["reason"].startswith("KEEP_POPULAR")
    assert rows[7]["decision"] == "KEEP" and rows[7]["reason"].startswith("KEEP_SAFE")
    for r in rows[8:10]:
        assert r["decision"] == "PRUNE" and r["reason"].startswith("DISCOG_FILLER")
    assert rows[10]["decision"] == "KEEP" and rows[10]["reason"] == "UNRECOGNIZED_SAFE"
    assert rows[11]["decision"] == "KEEP" and rows[11]["reason"] == "UNRECOGNIZED_SAFE"

    # 4a. Greek crate: 3/10 matched (30% < 35% and < 8) -> KEEP_LOW_DATA
    gr_titles = [f"Τραγούδι {i:02d}" for i in range(1, 11)]
    from crates.normalize import phonetic_key
    gk = [phonetic_key(t) for t in gr_titles]
    lb3 = {gk[i]: 100000 - i * 1000 for i in range(3)}
    rows = run("B_G4A", cr_gr_b, "Ελληνας Α", gr_titles, pop(lb=lb3, top1_lb=100000))
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 4b. Greek crate: 7/10 matched (70%): 6% stays KEEP (>= 5%), 3% is PRUNE
    lb7 = {gk[i]: 100000 - i * 10000 for i in range(5)}
    lb7[gk[5]] = 6000
    lb7[gk[6]] = 3000
    rows = run("B_G4B", cr_gr_b, "Ελληνας Β", gr_titles, pop(lb=lb7, top1_lb=100000))
    assert rows[5]["decision"] == "KEEP" and rows[5]["reason"].startswith("KEEP_SAFE")
    assert rows[6]["decision"] == "PRUNE" and rows[6]["reason"].startswith("DISCOG_FILLER")
    assert all(r["decision"] == "KEEP" and r["reason"] == "UNRECOGNIZED_SAFE" for r in rows[7:])

def test_09_pinned_tracks_toggle_protection_and_persistence(env_fixture):
    c: TestClient = env_fixture["client"]
    settings: Settings = env_fixture["settings"]
    h = {"Origin": "https://crates.kampisellis.com"}

    assert not settings.pinned_path.exists()
    assert c.get("/api/pinned").json()["count"] == 0

    # Pinning a PRUNE-marked track in B0 creates pinned.json and flips it to KEEP (KEEP_PINNED)
    rp = c.post(
        "/api/pinned/toggle",
        headers=h,
        json={
            "artist": "Portishead",
            "title": "Glory Box",
            "batch_id": "B0",
            "track_id": "2",
        },
    )
    assert rp.status_code == 200
    body = rp.json()
    assert body["pinned"] is True
    assert body["pinned_count"] == 1
    assert body["flipped_to_keep"] is True
    assert body["prune_marked"] == 0
    assert settings.pinned_path.is_file()

    # Bulk artist PRUNE must skip pinned tracks
    rb = c.post(
        "/api/batches/B0/prune-artist",
        headers=h,
        json={
            "crate_rel": "Ξένα/11_Downtempo, Trip-Hop & Breakbeat",
            "artist": "Portishead",
            "decision": "PRUNE",
        },
    )
    assert rb.status_code == 200
    assert rb.json()["changed"] == 0 and rb.json()["protected_pinned"] == 1

    # Pinned tracks must never be proposed for PRUNE by short/noise/bloat rules
    bdir = settings.curation_dir / "B_PIN"
    bdir.mkdir(parents=True)
    cr = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    inv_rows = [
        {
            "track_id": "101", "crate_rel": cr, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "32.0", "artist": "Portishead", "title": "Glory Box (Demo)",
            "source": "s", "artist_crate_cnt": "1", "flags": "",
        },
    ]
    for i in range(15):
        inv_rows.append({
            "track_id": str(200 + i), "crate_rel": cr, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Mega Band", "title": f"Cut {i}",
            "source": "s", "artist_crate_cnt": "15", "flags": "",
        })
    # Pin low-popularity deep cut #14 of Mega Band
    rp2 = c.post("/api/pinned/toggle", headers=h, json={"artist": "Mega Band", "title": "Cut 14"})
    assert rp2.status_code == 200 and rp2.json()["pinned"] is True

    from crates.services.tsv_io import read_tsv, write_tsv
    write_tsv(
        bdir / "B_PIN_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv_rows,
    )
    fake_pop = {
        "lb_tracks": {f"cut {i}": (100000 - i * 3000 if i < 8 else 1500) for i in range(15)},
        "top1_lb": 100000,
        "lfm_tracks": {},
        "top1_lfm": 0,
        "lfm_artist_names": ["Mega Band"],
    }
    with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", return_value=fake_pop):
        generate_prune_proposals(settings, "B_PIN", [cr], offline=False)

    out = {r["track_id"]: r for r in read_tsv(bdir / "B_PIN_prune.tsv")}
    assert out["101"]["decision"] == "KEEP" and out["101"]["reason"] == "KEEP_PINNED"
    assert out["214"]["decision"] == "KEEP" and out["214"]["reason"] == "KEEP_PINNED"
    assert out["213"]["decision"] == "PRUNE" and out["213"]["reason"].startswith("DISCOG_FILLER")

    # Unpin removes from pinned.json
    ru = c.post("/api/pinned/toggle", headers=h, json={"artist": "Mega Band", "title": "Cut 14"})
    assert ru.status_code == 200 and ru.json()["pinned"] is False and ru.json()["pinned_count"] == 1


def test_10_deezer_strict_match_listenbrainz_and_api_cache(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.normalize import loose_key, phonetic_key
    from crates.services.api_cache import ApiCache
    from crates.services.tsv_io import read_tsv, write_tsv

    cr_rock = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    cr_gr = "Ελληνικά/01_Έντεχνο"
    bdir = settings.curation_dir / "B_DZ"
    bdir.mkdir(parents=True)

    inv_rows = []
    # 15 tracks for Beta Band (Rock) + 10 tracks for Greek artist (Σωκράτης Μάλαμας -> Deezer strict pick)
    for i in range(15):
        inv_rows.append({
            "track_id": str(100 + i), "crate_rel": cr_rock, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Beta Band", "title": f"Song {i:02d}",
            "source": "s", "artist_crate_cnt": "15", "flags": "",
        })
    for i in range(15):
        inv_rows.append({
            "track_id": str(200 + i), "crate_rel": cr_rock, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Alpha Band", "title": f"Alpha {i:02d}",
            "source": "s", "artist_crate_cnt": "15", "flags": "",
        })
    for i in range(10):
        inv_rows.append({
            "track_id": str(300 + i), "crate_rel": cr_gr, "tier": "Catalog", "quality": "FLAC",
            "duration_sec": "220.0", "artist": "Σωκράτης Μάλαμας", "title": f"Κομμάτι {i:02d}",
            "source": "s", "artist_crate_cnt": "10", "flags": "",
        })
    write_tsv(
        bdir / "B_DZ_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv_rows,
    )

    sleeps: list[float] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: object):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    def fake_get(self, url, params=None, timeout=12):
        if "api.deezer.com/search/artist" in url:
            q = (params or {}).get("q", "")
            if "Μάλαμας" in q:
                # Wrong high-fan tribute band + 2 matching variants -> must pick highest nb_fan strict match (777)
                return FakeResp(200, {
                    "data": [
                        {"id": 999, "name": "Sokratis Malamas Tribute", "nb_fan": 999999},
                        {"id": 555, "name": "Σωκράτης Μάλαμας", "nb_fan": 1200},
                        {"id": 777, "name": "Sokratis Malamas", "nb_fan": 90000},
                    ]
                })
            return FakeResp(200, {"data": []})
        if "api.deezer.com/artist/777/top" in url:
            top_data = [{"title": f"Κομμάτι {i:02d}", "rank": 900000 - i * 10000} for i in range(8)]
            top_data += [{"title": f"Extra DZ {j:02d}", "rank": 500000 - j * 5000} for j in range(20)]
            top_data += [
                {"title": "Κομμάτι 08", "rank": 20000},
                {"title": "Κομμάτι 09", "rank": 15000},
            ]
            return FakeResp(200, {"data": top_data})
        if "musicbrainz.org" in url:
            q = (params or {}).get("query", "")
            if "Alpha Band" in q:
                return FakeResp(503, {"error": "busy"})
            if "Beta Band" in q:
                return FakeResp(200, {"artists": [{"id": "mbid-beta", "name": "Beta Band", "aliases": []}]})
            return FakeResp(200, {"artists": []})
        if "listenbrainz.org" in url and "mbid-beta" in url:
            recs = [
                {
                    "recording_name": f"Song {i:02d}" if i < 10 else f"Extra {i}",
                    "recording_mbid": f"r-{i}",
                    "total_user_count": 10000 - i * 10,
                    "length": 200000,
                    "huge_extra_blob": "x" * 50,
                }
                for i in range(320)
            ]
            return FakeResp(200, recs)
        return FakeResp(404, {})

    with mock.patch("crates.services.prune_proposals.requests.Session.get", fake_get), \
         mock.patch("crates.services.prune_proposals.time.sleep", side_effect=lambda s: sleeps.append(s)):
        generate_prune_proposals(settings, "B_DZ", [cr_rock, cr_gr], offline=False)

    assert settings.api_cache_path.is_file()
    with ApiCache(settings.api_cache_path) as cache:
        # No MB cache poisoning on HTTP 503 for Alpha Band
        hit_alpha, _ = cache.get("crates_mb_art", phonetic_key("Alpha Band"))
        assert hit_alpha is False
        # Strict Deezer match chose id=777 (highest nb_fan strict match), NOT Tribute 999
        hit_dz, dz_entry = cache.get("deezer_artist", loose_key("Σωκράτης Μάλαμας"))
        assert hit_dz is True and dz_entry["id"] == 777
        hit_top, dz_top = cache.get("deezer_artist_top", "777")
        assert hit_top is True and len(dz_top) == 30
        # Beta Band LB cache is trimmed to 300 items with only the 4 essential keys
        hit_lb, lb_cached = cache.get("lb_artist_top", "mbid-beta")
        assert hit_lb is True and len(lb_cached) == 300
        assert set(lb_cached[0].keys()) == {"recording_name", "recording_mbid", "total_user_count", "length"}

    out = {r["track_id"]: r for r in read_tsv(bdir / "B_DZ_prune.tsv")}
    # Greek artist via Deezer: top 5 kept, low rank (<5% of 900k = <45k) pruned
    assert out["300"]["decision"] == "KEEP" and out["300"]["reason"].startswith("KEEP_TOP")
    assert out["308"]["decision"] == "PRUNE" and out["308"]["reason"].startswith("DISCOG_FILLER")


def test_11_all_greek_threshold_strict_gate_and_pinned_beats_cross_dup(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.normalize import phonetic_key
    from crates.services.curation import toggle_pinned_track
    from crates.services.tsv_io import read_tsv, write_tsv

    cr_gr_hh = "Ελληνικά/07_Ελληνικό Hip-Hop & Rap"
    cr_en = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    cr_pop = "Ξένα/04_Pop & 80s-90s Classics"
    bdir = settings.curation_dir / "B_RULES"
    bdir.mkdir(parents=True)

    # Pin a track that has CROSS_CRATE_DUP flag and lower quality than the other crate copy
    toggle_pinned_track(settings, artist="Shared Star", title="Pinned Cross Song", pinned=True)

    inv_rows = [
        {
            "track_id": "1", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Shared Star", "title": "Pinned Cross Song",
            "source": "s", "artist_crate_cnt": "1", "flags": f"CROSS_CRATE_DUP:{cr_pop}",
        },
        {
            "track_id": "2", "crate_rel": cr_pop, "tier": "Catalog", "quality": "FLAC",
            "duration_sec": "210.0", "artist": "Shared Star", "title": "Pinned Cross Song",
            "source": "s", "artist_crate_cnt": "1", "flags": f"CROSS_CRATE_DUP:{cr_en}",
        },
    ]
    # Greek Hip-Hop artist with 10 tracks: 6 matched (60% -> gate passes), one at 6% (stays KEEP because Greek thresh is 5%)
    gr_titles = [f"Ραπ Κομμάτι {i:02d}" for i in range(10)]
    for i, t in enumerate(gr_titles):
        inv_rows.append({
            "track_id": str(10 + i), "crate_rel": cr_gr_hh, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Έλληνας MC", "title": t,
            "source": "s", "artist_crate_cnt": "10", "flags": "",
        })
    # Foreign artist with 20 tracks, only 5 matched (25% < 40%): must stay KEEP_LOW_DATA (no >=5 bypass)
    for i in range(20):
        inv_rows.append({
            "track_id": str(50 + i), "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "210.0", "artist": "Sparse Foreign", "title": f"Cut {i:02d}",
            "source": "s", "artist_crate_cnt": "20", "flags": "",
        })

    write_tsv(
        bdir / "B_RULES_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv_rows,
    )

    gk = [phonetic_key(t) for t in gr_titles]
    gr_pop = {
        "lb_tracks": {
            gk[0]: 100000, gk[1]: 90000, gk[2]: 80000, gk[3]: 70000, gk[4]: 60000,
            gk[5]: 6000,  # 6% >= 5% Greek threshold -> KEEP_SAFE
        },
        "top1_lb": 100000, "dz_tracks": {}, "top1_dz": 0,
    }
    sparse_pop = {
        "lb_tracks": {f"cut {i:02d}": 100000 - i * 1000 for i in range(5)},
        "top1_lb": 100000, "dz_tracks": {}, "top1_dz": 0,
    }

    def _mock_pop(artist, sess, cache):
        return gr_pop if artist == "Έλληνας MC" else sparse_pop

    with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", side_effect=_mock_pop):
        generate_prune_proposals(settings, "B_RULES", [cr_gr_hh, cr_en, cr_pop], offline=False)

    out = {r["track_id"]: r for r in read_tsv(bdir / "B_RULES_prune.tsv")}
    # Pinned track wins over CROSS_CRATE_DUP
    assert out["1"]["decision"] == "KEEP" and out["1"]["reason"] == "KEEP_PINNED"
    # Greek Hip-Hop uses 5% threshold -> 6% stays KEEP
    assert out["15"]["decision"] == "KEEP" and out["15"]["reason"].startswith("KEEP_SAFE")
    # 5/20 = 25% (<40%) gets KEEP_LOW_DATA
    assert all(out[str(50 + i)]["decision"] == "KEEP" and out[str(50 + i)]["reason"] == "KEEP_LOW_DATA" for i in range(20))


def test_12_overview_kpi_noise_or_short_uses_hard_rules(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.services.catalog import get_crates_overview

    cr_rock = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    conn = sqlite3.connect(str(env_fixture["db_path"]))
    ts = "2026-12-01T10:00:00"
    extra_rows = [
        ("opus||live is life", "Opus", "Live Is Life", "Ξένα", "Rock", "Rock", "Catalog", cr_rock, "/tmp/r1.flac", "HAVE_LOSSLESS", "FLAC", 257.0, "", ts, ts),
        ("alice deejay||better off alone", "Alice Deejay", "Better Off Alone (Signum Remix)", "Ξένα", "Rock", "Rock", "Catalog", cr_rock, "/tmp/r2.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 215.0, "", ts, ts),
        ("maker||short skit", "Maker", "Interlude", "Ξένα", "Rock", "Rock", "Catalog", cr_rock, "/tmp/r3.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 38.0, "", ts, ts),
        ("maker||karaoke", "Maker", "Song (Karaoke)", "Ξένα", "Rock", "Rock", "Catalog", cr_rock, "/tmp/r4.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 200.0, "", ts, ts),
    ]
    conn.executemany(
        """
        INSERT INTO tracks(norm_key, artist, title, language, genre, rhythm, tier, crate_rel, dest_path, status, quality, duration_sec, mb_album, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        extra_rows,
    )
    conn.commit()
    conn.close()

    by_crate = {x["crate_rel"]: x for x in get_crates_overview(settings)}
    assert by_crate[cr_rock]["noise_or_short"] == 2


def test_13_curation_add_target_crate_dropdown_and_update(env_fixture):
    c: TestClient = env_fixture["client"]
    settings: Settings = env_fixture["settings"]
    from crates.services.tsv_io import read_tsv
    h = {"Origin": "https://crates.kampisellis.com"}

    bdir = settings.curation_dir / "B_ENT"
    bdir.mkdir(parents=True)
    tc0 = "Ελληνικά/01_Έντεχνο"
    tc_new = "Ελληνικά/02_Λαϊκό"
    (bdir / "B_ENT_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n",
        encoding="utf-8",
    )
    (bdir / "B_ENT_add.tsv").write_text(
        "decision\tverify\troute_check\ttarget_crate\tartist\ttitle\tmb_album_year\tmb_recording_id\tsources\tscore\twishlist_line\twhy\n"
        f"ADD\tAUTHORITY_VERIFIED\tOK\t{tc0}\tΣωκράτης Μάλαμας\tΠεχλιβάνης\tΛαβύρινθος (2000)\t\tauthority:seed\t80.0\tΣωκράτης Μάλαμας - Πεχλιβάνης [Έντεχνο | Έντεχνο]\tscore=80.0\n",
        encoding="utf-8",
    )

    page = c.get("/curation?batch=B_ENT&sub=add")
    assert page.status_code == 200
    assert 'class="select add-crate-select"' in page.text
    assert tc_new in page.text
    assert "Ξένα/01_Classic, Psychedelic &amp; Garage Rock" in page.text
    assert "Επιβεβαιωμένο" in page.text

    # Update target_crate via API -> updates target_crate AND rebuilds wishlist_line
    r_upd = c.post(
        "/api/batches/B_ENT/add",
        headers=h,
        json={"updates": [{"index": 0, "target_crate": tc_new}]},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["changed"] == 1

    rows = read_tsv(bdir / "B_ENT_add.tsv")
    assert rows[0]["target_crate"] == tc_new
    assert rows[0]["wishlist_line"] == "Σωκράτης Μάλαμας - Πεχλιβάνης [Λαϊκό | Λαϊκό]"
    assert rows[0]["route_check"] == "OK"

    # Excluded _Προς_Έλεγχο target_crate is rejected
    r_bad = c.post(
        "/api/batches/B_ENT/add",
        headers=h,
        json={"updates": [{"index": 0, "target_crate": "_Προς_Έλεγχο"}]},
    )
    assert r_bad.status_code == 400


def test_14_bulk_curation_readonly_guard_and_delete_archive(env_fixture):
    c: TestClient = env_fixture["client"]
    settings: Settings = env_fixture["settings"]
    from crates.services.tsv_io import read_tsv
    h = {"Origin": "https://crates.kampisellis.com"}

    # Draft batch with 2 prune rows (one pinned) + 2 add rows
    bdir = settings.curation_dir / "B_BULK"
    bdir.mkdir(parents=True)
    cr = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    (bdir / "B_BULK_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n"
        f"PRUNE\tCatalog\tMP3\t200.0\t1\tPortishead\tGlory Box\tDISCOG_FILLER\t{cr}\t10\n"
        f"PRUNE\tCatalog\tMP3\t210.0\t1\tThe Doors\tRiders on the Storm\tLB_TAGS_NOISE\t{cr}\t11\n",
        encoding="utf-8",
    )
    (bdir / "B_BULK_add.tsv").write_text(
        "decision\tverify\troute_check\ttarget_crate\tartist\ttitle\tmb_album_year\tmb_recording_id\tsources\tscore\twishlist_line\twhy\n"
        f"ADD\tMB_MISS\tDRIFT→{cr}\t{cr}\tArtist A\tSong A\tmb_no_official_studio_release\t\tauthority:seed\t70.0\tArtist A - Song A\tscore=70.0 · seed\n"
        f"SKIP\tAUTHORITY_VERIFIED\tOK\t{cr}\tArtist B\tSong B\t1971\t\tauthority:seed\t90.0\tArtist B - Song B\tclassic\n",
        encoding="utf-8",
    )

    # Pin track 10 -> bulk PRUNE must keep 10 and prune 11; first flip both KEEP then test PRUNE
    c.post("/api/pinned/toggle", headers=h, json={"artist": "Portishead", "title": "Glory Box"})
    rb_keep = c.post(
        "/api/curation/B_BULK/bulk-decisions",
        headers=h,
        json={"kind": "prune", "decision": "KEEP", "track_ids": ["10", "11"]},
    )
    assert rb_keep.status_code == 200 and rb_keep.json()["changed"] == 2

    rb_prune = c.post(
        "/api/curation/B_BULK/bulk-decisions",
        headers=h,
        json={"kind": "prune", "decision": "PRUNE", "track_ids": ["10", "11"]},
    )
    assert rb_prune.status_code == 200
    assert rb_prune.json()["protected_pinned"] == 1
    assert rb_prune.json()["prune_marked"] == 1

    rb_add = c.post(
        "/api/curation/B_BULK/bulk-decisions",
        headers=h,
        json={"kind": "add", "decision": "ADD", "indices": [0, 1]},
    )
    assert rb_add.status_code == 200 and rb_add.json()["add_marked"] == 2
    assert len(read_tsv(bdir / "B_BULK_add.tsv")) == 2

    # Clean rendering check: no raw mb_no_official_studio_release or raw score=70.0
    html = c.get("/curation?batch=B_BULK&sub=add").text
    assert "mb_no_official_studio_release" not in html
    assert "score=70.0" not in html
    assert "Χωρίς αντιστοίχιση MB" in html
    assert "Αλλαγή φακέλου" in html

    # Applied batch (with undo_manifest in _Trash_Review) must enforce 409 read-only + safe archive
    b_app = settings.curation_dir / "B_APP"
    b_app.mkdir(parents=True)
    (b_app / "B_APP_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n"
        f"PRUNE\tCatalog\tMP3\t200.0\t1\tPortishead\tGlory Box\tLB_TAGS_NOISE\t{cr}\t10\n",
        encoding="utf-8",
    )
    (b_app / "B_APP_add.tsv").write_text(
        "decision\tverify\troute_check\ttarget_crate\tartist\ttitle\tmb_album_year\tmb_recording_id\tsources\tscore\twishlist_line\twhy\n",
        encoding="utf-8",
    )
    trash_b = settings.trash_pruned_root / "B_APP"
    trash_b.mkdir(parents=True)
    (trash_b / "undo_manifest.json").write_text(
        json.dumps({"entries": [{"track_id": 10, "restored": False, "quarantine_until": "2027-01-05"}]}),
        encoding="utf-8",
    )

    ro_html = c.get("/curation?batch=B_APP").text
    assert "προβολή μόνο για ανάγνωση" in ro_html
    assert 'class="toggle-btn toggle-prune-btn' not in ro_html
    assert 'id="bulk-keep-visible-btn"' not in ro_html
    assert 'id="btn-execute"' not in ro_html
    assert c.post("/api/batches/B_APP/prune", headers=h, json={"updates": [{"track_id": "10", "decision": "KEEP"}]}).status_code == 409
    assert c.post("/api/curation/B_APP/bulk-decisions", headers=h, json={"kind": "prune", "decision": "KEEP", "track_ids": ["10"]}).status_code == 409

    # DELETE Draft batch deletes folder; DELETE Applied batch archives WITHOUT touching _Trash_Review
    assert c.delete("/api/curation/B_BULK", headers=h).json()["action"] == "deleted"
    assert not bdir.exists()

    arch_res = c.delete("/api/curation/B_APP", headers=h)
    assert arch_res.status_code == 200 and arch_res.json()["action"] == "archived"
    assert not b_app.exists()
    assert (settings.curation_dir / "_archived" / "B_APP").is_dir()
    assert (trash_b / "undo_manifest.json").is_file()


def test_15_job_cancel_history_clear_and_semicolon_crates(env_fixture):
    c: TestClient = env_fixture["client"]
    mock_log: Path = env_fixture["mock_log"]
    h = {"Origin": "https://crates.kampisellis.com"}

    crates_with_commas = [
        "Ξένα/01_Classic, Psychedelic & Garage Rock",
        "Ξένα/02_Alternative, Indie & New Wave",
    ]
    r = c.post(
        "/api/batches/create",
        headers=h,
        json={"crates": crates_with_commas, "batch_id": "B_COMMA", "offline": True},
    )
    assert r.status_code == 200
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not c.get("/api/jobs").json()["pipeline_running"]:
            break
        time.sleep(0.05)

    calls = mock_log.read_text(encoding="utf-8")
    assert "Ξένα/01_Classic, Psychedelic & Garage Rock;Ξένα/02_Alternative, Indie & New Wave" in calls

    # Cancel during active generate_prune_proposals loop via cancel_event
    import threading
    started = threading.Event()
    def _slow_prune(settings, bid, crates, offline=False, log_cb=None, cancel_event=None):
        started.set()
        for _ in range(50):
            if cancel_event is not None and cancel_event.is_set():
                from crates.services.prune_proposals import PruneCancelledError
                raise PruneCancelledError("cancelled in test")
            time.sleep(0.05)
        return {"total": 0, "proposed_prune": 0}

    with mock.patch("crates.services.jobs.generate_prune_proposals", side_effect=_slow_prune):
        rc = c.post("/api/batches/create", headers=h, json={"crates": crates_with_commas, "batch_id": "B_CAN", "offline": True})
        assert rc.status_code == 200
        assert started.wait(timeout=3.0)
        rcan = c.post("/api/jobs/cancel", headers=h, json={})
        assert rcan.status_code == 200 and rcan.json()["cancelling"] is True
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if not c.get("/api/jobs").json()["pipeline_running"]:
                break
            time.sleep(0.05)

    st = c.get("/api/jobs").json()
    assert st["pipeline_job"]["status"] == "cancelled"
    assert not (env_fixture["curation_dir"] / "B_CAN").exists()

    # Clear history
    assert len(st["history"]) >= 1
    rclr = c.post("/api/jobs/history/clear", headers=h, json={})
    assert rclr.status_code == 200 and rclr.json()["remaining"] == 0


def test_16_move_track_api_and_needs_review_overview(env_fixture):
    c: TestClient = env_fixture["client"]
    h = {"Origin": "https://crates.kampisellis.com"}
    conn = sqlite3.connect(str(env_fixture["db_path"]))
    ts = "2026-12-06T11:00:00"
    conn.execute(
        """INSERT INTO tracks(norm_key, artist, title, language, crate_rel, dest_path, status, quality, created_at, updated_at)
           VALUES ('stg||one', 'Staging Art', 'Staging Track', 'Ξένα', '_Προς_Έλεγχο', '/tmp/s1.flac', 'NEEDS_CRATE_REVIEW', 'FLAC', ?, ?)""",
        (ts, ts),
    )
    tid_stg = conn.execute("SELECT id FROM tracks WHERE norm_key='stg||one'").fetchone()[0]
    # Simulate stale status outside _Προς_Έλεγχο (must NOT inflate needs_review!)
    conn.execute(
        """INSERT INTO tracks(norm_key, artist, title, language, crate_rel, dest_path, status, quality, created_at, updated_at)
           VALUES ('rescued||stale', 'Rescued Art', 'Rescued Track', 'Ξένα', 'Ξένα/13_World - Balkan', '/tmp/r_stale.mp3', 'NEEDS_CRATE_REVIEW', 'MP3', ?, ?)""",
        (ts, ts),
    )
    conn.commit()
    conn.close()

    ov = c.get("/api/overview").json()
    assert ov["library"]["needs_review"] == 1

    # Invalid crate rejected
    assert c.post(f"/api/tracks/{tid_stg}/move", headers=h, json={"target_crate": "Ξένα/99_Fake"}).status_code == 400

    # Valid move out of _Προς_Έλεγχο
    target = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    rm = c.post(f"/api/tracks/{tid_stg}/move", headers=h, json={"target_crate": target})
    assert rm.status_code == 200 and rm.json()["moved"] is True
    assert rm.json()["to_crate"] == target
    assert c.get("/api/overview").json()["library"]["needs_review"] == 0


def test_17_downloads_bulk_remove_and_clean_ui_rendering(env_fixture):
    c: TestClient = env_fixture["client"]
    h = {"Origin": "https://crates.kampisellis.com"}
    conn = sqlite3.connect(str(env_fixture["db_path"]))
    ts = "2026-12-06T11:00:00"
    conn.executemany(
        """INSERT INTO download_queue(norm_key, artist, title, target_crate, batch_id, source, status, attempts, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        [
            ("leg1||t1", "Legacy One", "Track 1", "Ξένα/04_Pop & 80s-90s Classics", "LEGACY_QUEUED", "legacy", "PENDING", 0, ts, ts),
            ("leg2||t2", "Legacy Two", "Track 2", "Ξένα/04_Pop & 80s-90s Classics", "LEGACY_QUEUED", "legacy", "PENDING", 0, ts, ts),
            ("leg3||t3", "Legacy Done", "Track Done", "Ξένα/04_Pop & 80s-90s Classics", "LEGACY_QUEUED", "legacy", "COMPLETED", 0, ts, ts),
        ],
    )
    conn.commit()
    conn.close()

    # Downloads page defaults to PENDING and removes dead Wishlist / IN_WISHLIST UI
    dl_html = c.get("/downloads").text
    assert "Wishlist (0)" not in dl_html
    assert "IN_WISHLIST" not in dl_html
    assert "Προσθήκη στην ουρά" in dl_html
    assert "Legacy One" in dl_html
    assert "Legacy Done" not in dl_html  # default PENDING hides COMPLETED

    # Bulk-remove LEGACY_QUEUED deletes PENDING but keeps COMPLETED
    r_bulk = c.post("/api/downloads/bulk-remove", headers=h, json={"batch": "LEGACY_QUEUED"})
    assert r_bulk.status_code == 200 and r_bulk.json()["deleted"] == 2
    st_after = c.get("/api/downloads/state", params={"batch": "LEGACY_QUEUED", "status": "ALL"}).json()
    assert [b["status"] for b in st_after["backlog"]] == ["COMPLETED"]

    # Crates page renders only Greek / Foreign / Staging groups without Electronic-Club
    cr_html = c.get("/crates").text
    assert "Electronic - Club" not in cr_html
    assert "Ελληνικά" in cr_html and "Ξένα" in cr_html

def test_18_pinned_artists_api_and_prune_protection(env_fixture):
    c: TestClient = env_fixture["client"]
    settings: Settings = env_fixture["settings"]
    from crates.services.prune_proposals import generate_prune_proposals
    from crates.services.tsv_io import read_tsv, write_tsv

    h = {"Origin": "https://crates.kampisellis.com"}

    # Backwards-compat: existing track pin must survive artist pin/unpin
    rt = c.post("/api/pinned/toggle", headers=h, json={"artist": "Portishead", "title": "Glory Box"})
    assert rt.status_code == 200 and rt.json()["pinned"] is True

    r1 = c.post("/api/curation/pin-artist", headers=h, json={"artist": "Λόγος Τιμής"})
    assert r1.status_code == 200 and r1.json()["pinned"] is True
    pinned_state = c.get("/api/pinned").json()
    assert "Λόγος Τιμής" in pinned_state["pinned_artists"]
    assert pinned_state["count"] == 1

    cr_gr = "Ελληνικά/07_Ελληνικό Hip-Hop & Rap"
    bdir = settings.curation_dir / "B_PIN_ART"
    bdir.mkdir(parents=True)
    inv = [
        {
            "track_id": str(i + 1), "crate_rel": cr_gr, "tier": "Catalog", "quality": "MP3",
            "duration_sec": "215.0", "artist": "Λόγος Τιμής", "title": f"Κομμάτι {i:02d}",
            "source": "s", "artist_crate_cnt": "20", "flags": "",
        }
        for i in range(20)
    ]
    write_tsv(
        bdir / "B_PIN_ART_inventory.tsv",
        ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
        inv,
    )
    # 20 tracks (> soft_ceiling=15) must ALL stay KEEP_PINNED (protected from DISCOG_FILLER & soft_ceiling)
    generate_prune_proposals(settings, "B_PIN_ART", [cr_gr], offline=True)
    rows = read_tsv(bdir / "B_PIN_ART_prune.tsv")
    assert len(rows) == 20
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_PINNED" for r in rows)

    # UI renders "Καρφίτσωμα καλλιτέχνη" in "Σύνοψη ανά καλλιτέχνη"
    html_b0 = c.get("/curation?batch=B0").text
    assert "Σύνοψη ανά καλλιτέχνη" in html_b0
    assert "Καρφίτσωμα καλλιτέχνη" in html_b0

    # Pinning artist on Draft batch flips DISCOG_FILLER to KEEP_PINNED, leaving SAME_CRATE_DUP untouched
    b_draft = settings.curation_dir / "B_PIN_DRAFT"
    b_draft.mkdir(parents=True)
    (b_draft / "B_PIN_DRAFT_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n"
        f"PRUNE\tCatalog\tMP3\t210.0\t12\tTest Artist\tDeep Cut\tDISCOG_FILLER (Deezer #35 > 25)\t{cr_gr}\t1\n"
        f"PRUNE\tCatalog\tMP3\t210.0\t12\tTest Artist\tDup Cut\tSAME_CRATE_DUP\t{cr_gr}\t2\n",
        encoding="utf-8",
    )
    r_flip = c.post("/api/curation/pin-artist", headers=h, json={"artist": "Test Artist", "batch_id": "B_PIN_DRAFT"})
    assert r_flip.status_code == 200 and r_flip.json()["flipped_to_keep"] == 1
    draft_rows = {r["track_id"]: r for r in read_tsv(b_draft / "B_PIN_DRAFT_prune.tsv")}
    assert draft_rows["1"]["decision"] == "KEEP" and draft_rows["1"]["reason"] == "KEEP_PINNED"
    assert draft_rows["2"]["decision"] == "PRUNE" and draft_rows["2"]["reason"] == "SAME_CRATE_DUP"

    # 409 guard when batch is Applied (has undo_manifest)
    b_app = settings.curation_dir / "B_PIN_APP"
    b_app.mkdir(parents=True)
    (b_app / "B_PIN_APP_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n",
        encoding="utf-8",
    )
    trash_app = settings.trash_pruned_root / "B_PIN_APP"
    trash_app.mkdir(parents=True)
    (trash_app / "undo_manifest.json").write_text(
        json.dumps({"entries": [{"track_id": 1, "restored": False}]}),
        encoding="utf-8",
    )
    r_ro = c.post("/api/curation/pin-artist", headers=h, json={"artist": "Test Artist", "batch_id": "B_PIN_APP"})
    assert r_ro.status_code == 409

    r2 = c.post("/api/curation/pin-artist", headers=h, json={"artist": "Λόγος Τιμής"})
    assert r2.status_code == 200 and r2.json()["pinned"] is False
    assert "Λόγος Τιμής" not in c.get("/api/pinned").json()["pinned_artists"]
    assert c.get("/api/pinned").json()["count"] == 1  # track pin still intact


def test_19_dz_pos_lb_ratio_decoupling_and_matched_8_gate(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.normalize import phonetic_key
    from crates.services.tsv_io import read_tsv, write_tsv

    def _run_batch(batch: str, cr: str, artist: str, titles: list[str], pop_data: dict) -> list[dict]:
        bdir = settings.curation_dir / batch
        bdir.mkdir(parents=True)
        inv = [
            {
                "track_id": str(i + 1), "crate_rel": cr, "tier": "Catalog", "quality": "MP3",
                "duration_sec": "215.0", "artist": artist, "title": t, "source": "s",
                "artist_crate_cnt": str(len(titles)), "flags": "",
            }
            for i, t in enumerate(titles)
        ]
        write_tsv(
            bdir / f"{batch}_inventory.tsv",
            ["track_id", "crate_rel", "tier", "quality", "duration_sec", "artist", "title", "source", "artist_crate_cnt", "flags"],
            inv,
        )
        with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", return_value=pop_data):
            generate_prune_proposals(settings, batch, [cr], offline=False)
        out = {r["track_id"]: r for r in read_tsv(bdir / f"{batch}_prune.tsv")}
        return [out[str(i + 1)] for i in range(len(titles))]

    # 1. Decoupling: LB < 5% (GR) MUST prune even when Deezer has high rank & dz_pos <= 25;
    #    and dz_pos > 25 MUST prune even when LB >= 5%.
    cr_gr = "Ελληνικά/01_Έντεχνο"
    gr_titles = [f"Τραγούδι {i:02d}" for i in range(1, 11)]
    gk = [phonetic_key(t) for t in gr_titles]
    pop_decoupled = {
        "lb_tracks": {
            gk[0]: 100000, gk[1]: 90000, gk[2]: 80000, gk[3]: 70000, gk[4]: 60000,
            gk[5]: 3000,   # LB 3% (<5%) BUT Deezer #10 (high rank) -> must still PRUNE via LB
            gk[6]: 12000,  # LB 12% (>=5%) BUT Deezer #28 (>25) -> must still PRUNE via Deezer pos
            gk[7]: 10000,  # LB 10% (>=5%) AND Deezer #18 (<=25) -> KEEP_SAFE
        },
        "top1_lb": 100000,
        "dz_tracks": {gk[i]: 900000 - i * 10000 for i in range(8)},
        "dz_pos": {
            gk[0]: 1, gk[1]: 2, gk[2]: 3, gk[3]: 4, gk[4]: 5,
            gk[5]: 10,
            gk[6]: 28,
            gk[7]: 18,
        },
        "top1_dz": 900000,
    }
    rows = _run_batch("B_DEC", cr_gr, "Έλληνας Τραγουδιστής", gr_titles, pop_decoupled)
    assert rows[5]["decision"] == "PRUNE" and "LB 3.0%" in rows[5]["reason"]
    assert rows[6]["decision"] == "PRUNE" and "Deezer #28 > 25" in rows[6]["reason"]
    assert rows[7]["decision"] == "KEEP" and rows[7]["reason"].startswith("KEEP_SAFE")
    assert rows[8]["decision"] == "KEEP" and rows[8]["reason"] == "UNRECOGNIZED_SAFE"

    # 2. MEGA_ROCK_CRATES uses dz_pos_limit = 30 (#28 stays KEEP, #31 is PRUNE)
    cr_mega = "Ξένα/01_Classic, Psychedelic & Garage Rock"
    mega_titles = [f"Rock Song {i:02d}" for i in range(1, 16)]
    mk = [phonetic_key(t) for t in mega_titles]
    dz_pos_mega = {mk[i]: i + 1 for i in range(8)}
    dz_pos_mega[mk[8]] = 28
    dz_pos_mega[mk[9]] = 31
    pop_mega = {
        "lb_tracks": {},
        "top1_lb": 0,
        "dz_tracks": {k: 800000 for k in dz_pos_mega},
        "dz_pos": dz_pos_mega,
        "top1_dz": 800000,
    }
    mrows = _run_batch("B_MEGA", cr_mega, "Classic Band", mega_titles, pop_mega)
    assert mrows[8]["decision"] == "KEEP" and mrows[8]["reason"].startswith("KEEP_SAFE")
    assert mrows[9]["decision"] == "PRUNE" and "Deezer #31 > 30" in mrows[9]["reason"]

    # 3. Bloated artist (79 tracks) with 10 matched (< 30%/35% ratio, BUT matched >= 8 -> gate PASSES!)
    bloat_titles = [f"Track {i:02d}" for i in range(1, 80)]
    bk = [phonetic_key(t) for t in bloat_titles]
    dz_pos_bloat = {bk[i]: i + 1 for i in range(5)}
    for j in range(5, 10):
        dz_pos_bloat[bk[j]] = 26 + j  # #31..#35 -> PRUNE
    pop_bloat = {
        "lb_tracks": {},
        "top1_lb": 0,
        "dz_tracks": {k: 500000 for k in dz_pos_bloat},
        "dz_pos": dz_pos_bloat,
        "top1_dz": 500000,
    }
    brows = _run_batch("B_BLOAT79", cr_gr, "Γιώργος Νταλάρας", bloat_titles, pop_bloat)
    assert all(brows[i]["decision"] == "KEEP" and brows[i]["reason"].startswith("KEEP_TOP") for i in range(5))
    assert all(brows[i]["decision"] == "PRUNE" and brows[i]["reason"].startswith("DISCOG_FILLER") for i in range(5, 10))
    assert all(brows[i]["decision"] == "KEEP" and brows[i]["reason"] == "UNRECOGNIZED_SAFE" for i in range(10, 79))


def test_20_deezer_greek_matching_top_len_fallback_and_cache_invalidation(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.normalize import loose_key
    from crates.services.api_cache import ApiCache
    from crates.services.prune_proposals import _artist_matches, _fetch_deezer_artist_top

    # 1. Exact matching across all 5 tricky Greek/Foreign artist variants
    assert _artist_matches("Γιώργος Νταλάρας", "George Dalaras") is True
    assert _artist_matches("Μάνος Χατζιδάκις", "Manos Hadjidakis") is True
    assert _artist_matches("Γιάννης Κότσιρας", "Yiannis Kotsiras") is True
    assert _artist_matches("Τα Ξύλινα Σπαθιά", "Xilina Spathia") is True
    assert _artist_matches("Joan Jett & The Blackhearts", "Joan Jett and the Blackhearts") is True
    assert _artist_matches("Γιάννης Κότσιρας", "Giannis Parios") is False

    class FakeResp:
        def __init__(self, status_code: int, payload: object):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    calls: list[str] = []

    def fake_get(url, params=None, timeout=12):
        calls.append(url)
        if "search/artist" in url:
            return FakeResp(200, {
                "data": [
                    {"id": 143624, "name": "Giannis Kotsiras", "nb_fan": 9000},  # higher fans, EMPTY top
                    {"id": 70219, "name": "Yiannis Kotsiras", "nb_fan": 5465},   # real profile with >=5 tracks
                ]
            })
        if "/artist/143624/top" in url:
            return FakeResp(200, {"data": [{"title": "Only One", "rank": 50000}]})
        if "/artist/70219/top" in url:
            return FakeResp(200, {
                "data": [{"title": f"Hit {i}", "rank": 300000 - i * 10000} for i in range(1, 9)]
            })
        return FakeResp(404, {})

    sess = mock.MagicMock()
    sess.get.side_effect = fake_get

    # Seed old v:1 stale empty entry (must be invalidated) AND old v:1 valid entry with >=5 tracks (must stay cached)
    with ApiCache(settings.api_cache_path) as cache:
        cache.set("deezer_artist", loose_key("Γιάννης Κότσιρας"), {"id": 143624, "name": "Giannis Kotsiras", "nb_fan": 292, "v": 1}, ok=False)
        cache.set("deezer_artist_top", "143624", [], ok=False)
        cache.set("deezer_artist", loose_key("Valid Old Artist"), {"id": 888, "name": "Valid Old Artist", "nb_fan": 5000, "v": 1}, ok=True)
        cache.set("deezer_artist_top", "888", [{"title": f"Old Hit {i}", "rank": 500000 - i * 1000} for i in range(6)], ok=True)

        with mock.patch("crates.services.prune_proposals.time.sleep", return_value=None):
            # Old valid v:1 entry (>=5 tracks) -> 0 HTTP calls!
            dz_t_old, top1_old, dz_p_old = _fetch_deezer_artist_top("Valid Old Artist", sess, cache)
            assert len(dz_p_old) >= 6 and top1_old == 500000
            assert calls == []

            # Stale empty entry -> invalidated, skips id=143624 (top_len=1 < 5), picks id=70219 (top_len=8 >= 5)
            dz_t, top1, dz_p = _fetch_deezer_artist_top("Γιάννης Κότσιρας", sess, cache)
            assert len(dz_p) >= 8 and top1 == 290000
            hit, saved = cache.get("deezer_artist", loose_key("Γιάννης Κότσιρας"))
            assert hit is True and saved["id"] == 70219 and saved["v"] >= 2
