"""Offline pytest suite for Crates web app (0 real network calls, temp DB/files)."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import stat
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

APPS_DIR = Path(__file__).resolve().parent.parent
if str(APPS_DIR) not in sys.path:
    sys.path.insert(0, str(APPS_DIR))

from crates.config import CRATE_TIERS, Settings  # noqa: E402
from crates.main import create_app  # noqa: E402
from crates.services.prune_proposals import generate_prune_proposals  # noqa: E402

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
"""


def _seed_crates_schema(path: Path) -> None:
    crates = []
    for cr in CRATE_TIERS:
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
            "Ξένα/08_World - Balkan": [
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
        ("masive atack||teardrop", "Massive Attack", "Teardrop", "Ξένα", "Downtempo", "Downtempo", "CoreDJ", "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop", "/tmp/t1.flac", "HAVE_LOSSLESS", "FLAC", 329.0, "Dummy", ts, ts),
        ("portishead||glori box", "Portishead", "Glory Box", "Ξένα", "Downtempo", "Downtempo", "Catalog", "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop", "/tmp/t2.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 306.0, "Dummy", ts, ts),
        ("sokratis malamas||prigkipesa", "Σωκράτης Μάλαμας", "Πριγκιπέσα", "Ελληνικά", "Έντεχνο", "Ζεϊμπέκικο", "CoreDJ", "Ελληνικά/01_Έντεχνο/03_Ζεϊμπέκικα & Χασάπικα", "/tmp/t3.flac", "HAVE_LOSSLESS", "FLAC", 240.0, "", ts, ts),
        ("balkan||skit", "Unknown", "Album Intro", "Ξένα", "World", "World", "Catalog", "Ξένα/08_World - Balkan", "/tmp/t4.mp3", "HAVE_LOSSY_UPGRADE", "MP3", 45.0, "", ts, ts),
    ]
    conn.executemany(
        """
        INSERT INTO tracks(norm_key, artist, title, language, genre, rhythm, tier, crate_rel, dest_path, status, quality, duration_sec, mb_album, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        rows,
    )
    conn.commit()
    conn.close()

    # Seed B0 batch
    b0 = curation_dir / "B0"
    b0.mkdir()
    (b0 / "B0_summary.md").write_text("# B0 Summary\nPilot batch.", encoding="utf-8")
    (b0 / "B0_prune.tsv").write_text(
        "decision\ttier\tquality\tdur\tart_cnt\tartist\ttitle\treason\tcrate_rel\ttrack_id\n"
        "PRUNE\tCatalog\tMP3\t306.0\t1\tPortishead\tGlory Box\tDISCOG_FILLER\tΞένα/07_Electronic - Club/03_Downtempo & Trip-Hop\t2\n"
        "KEEP\tCoreDJ\tFLAC\t329.0\t1\tMassive Attack\tTeardrop\tCORE_DJ\tΞένα/07_Electronic - Club/03_Downtempo & Trip-Hop\t1\n",
        encoding="utf-8",
    )
    (b0 / "B0_add.tsv").write_text(
        "decision\tverify\troute_check\ttarget_crate\tartist\ttitle\tmb_album_year\tmb_recording_id\tsources\tscore\twishlist_line\twhy\n"
        "ADD\tMB_OK\tOK\tΞένα/08_World - Balkan\tShantel\tDisko Partizani\tDisko Partizani (2007)\tmb-1\tauthority:test\t90.0\tShantel - Disko Partizani [World - Balkan | World - Balkan]\tTest\n",
        encoding="utf-8",
    )
    (b0 / "B0_rejected_adds.tsv").write_text("reason\ttarget_crate\tartist\ttitle\tdetail\n", encoding="utf-8")

    # Seed backlog & stalled
    (curation_dir / "wishlist_backlog.tsv").write_text(
        "batch_id\tstatus\truns_in_wishlist\ttarget_crate\tartist\ttitle\tnorm_key\twishlist_line\tadded_at\tupdated_at\n"
        "B0\tSTALLED\t2\tΞένα/08_World - Balkan\tGoran Bregović\tKalashnikov\tgoran bregovits||kalashnikov\tGoran Bregović - Kalashnikov\t2026-12-01T00:00:00\t2026-12-01T01:00:00\n",
        encoding="utf-8",
    )
    (curation_dir / "wishlist_stalled.tsv").write_text(
        "batch_id\tstatus\truns_in_wishlist\ttarget_crate\tartist\ttitle\tnorm_key\twishlist_line\tadded_at\tupdated_at\n"
        "B0\tSTALLED\t2\tΞένα/08_World - Balkan\tGoran Bregović\tKalashnikov\tgoran bregovits||kalashnikov\tGoran Bregović - Kalashnikov\t2026-12-01T00:00:00\t2026-12-01T01:00:00\n",
        encoding="utf-8",
    )
    (audio_root / "wishlist.md").write_text("# Wishlist\n", encoding="utf-8")

    # Mock dj-curate binary that handles export/discover/apply/undo/drain and acquires .drain.lock itself!
    mock_bin = tmp_path / "mock-dj-curate"
    mock_log = tmp_path / "mock_calls.log"
    mock_bin.write_text(
        f"""#!/usr/bin/env python3
import fcntl, os, signal, sys, time
from pathlib import Path

log_file = Path({str(mock_log)!r})
with open(log_file, "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")

cmd = sys.argv[1]
tools_dir = Path({str(tools_dir)!r})
curation_dir = Path({str(curation_dir)!r})

if cmd == "apply":
    if "--dry-run" in sys.argv:
        print("[apply --dry-run] batch=B0: would_prune=1, would_enqueue_backlog=1/1")
    else:
        print("[apply] ok")
elif cmd == "undo":
    print("[undo --dry-run] batch=B0: would_restore=1" if "--dry-run" in sys.argv else "[undo] restored=1")
elif cmd == "export":
    b = sys.argv[sys.argv.index("--batch") + 1]
    bdir = curation_dir / b
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / f"{{b}}_inventory.tsv").write_text(
        "track_id\\tcrate_rel\\ttier\\tquality\\tduration_sec\\tartist\\ttitle\\tsource\\tartist_crate_cnt\\tflags\\n"
        "2\\tΞένα/07_Electronic - Club/03_Downtempo & Trip-Hop\\tCatalog\\tMP3\\t306.0\\tPortishead\\tGlory Box\\ttest\\t1\\tVA_SINGLE\\n",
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
    monkeypatch.setattr("crates.services.system.subprocess.run", lambda *a, **kw: mock.MagicMock(returncode=1, stdout=""))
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
        json={"artist": "Morcheeba", "title": "The Sea", "target_crate": "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["added"] is True


def test_02_crates_tier_c_hard_lock_and_batch_bounds(env_fixture):
    c: TestClient = env_fixture["client"]
    h = {"Origin": "https://crates.kampisellis.com"}

    crates_data = c.get("/api/crates").json()["crates"]
    assert len(crates_data) == 41
    tier_c = [x for x in crates_data if x["tier"] == "C"]
    assert len(tier_c) == 14
    assert all(x["locked"] for x in tier_c)

    # Hard reject Tier C crate
    r_c = c.post(
        "/api/batches/create",
        headers=h,
        json={"crates": ["Ελληνικά/07_Ελληνικό Hip-Hop & Rap/02_Boom Bap"], "batch_id": "B99"},
    )
    assert r_c.status_code == 400
    assert "Tier C" in r_c.json()["error"]

    # Reject >5 crates or 0 crates
    r_0 = c.post("/api/batches/create", headers=h, json={"crates": []})
    assert r_0.status_code == 400

    six = [x["crate_rel"] for x in crates_data if x["tier"] == "A"][:6]
    r_6 = c.post("/api/batches/create", headers=h, json={"crates": six})
    assert r_6.status_code == 400


def test_03_deterministic_prune_proposals_and_greek_safeguard(env_fixture):
    settings: Settings = env_fixture["settings"]
    bdir = settings.curation_dir / "B_PROP"
    bdir.mkdir(parents=True)
    cr_en = "Ξένα/08_World - Balkan"
    cr_gr = "Ελληνικά/01_Έντεχνο/01_Μπαλάντες & Βαλς-Ταγκό"

    inv_rows = [
        # CoreDJ protected even with noise title
        {"track_id": "10", "crate_rel": cr_en, "tier": "CoreDJ", "quality": "FLAC", "duration_sec": "240.0", "artist": "Goran Bregović", "title": "Intro Live", "source": "s", "artist_crate_cnt": "1", "flags": "CORE_DJ"},
        # Short skit -> PRUNE
        {"track_id": "11", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "42.0", "artist": "Random", "title": "Skit", "source": "s", "artist_crate_cnt": "1", "flags": "SHORT<90s;TITLE_NOISE"},
        # Same crate dup -> keep 12 (FLAC), prune 13 (MP3)
        {"track_id": "12", "crate_rel": cr_en, "tier": "Catalog", "quality": "FLAC", "duration_sec": "210.0", "artist": "Shantel", "title": "Disko Boy", "source": "s", "artist_crate_cnt": "2", "flags": ""},
        {"track_id": "13", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "210.0", "artist": "Shantel", "title": "Disko Boy", "source": "s", "artist_crate_cnt": "2", "flags": ""},
        # Cross crate dup -> PRUNE
        {"track_id": "14", "crate_rel": cr_en, "tier": "Catalog", "quality": "MP3", "duration_sec": "200.0", "artist": "Manu Dibango", "title": "Soul Makossa", "source": "s", "artist_crate_cnt": "1", "flags": "CROSS_CRATE_DUP:Ξένα/03_Funk - Disco - Soul"},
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

    fake_pop = {f"track {i}": (90000 - i * 1000, f"LB#{i+1}") for i in range(6)}

    def _mock_pop(artist, sess, cache, lfm_key):
        return fake_pop if artist == "Bloat Band" else {}

    with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", side_effect=_mock_pop):
        res = generate_prune_proposals(settings, "B_PROP", [cr_en, cr_gr], offline=False)

    assert res["total"] == len(inv_rows)
    from crates.services.tsv_io import read_tsv
    out = {r["track_id"]: r for r in read_tsv(bdir / "B_PROP_prune.tsv")}
    assert out["10"]["decision"] == "KEEP"
    assert out["11"]["decision"] == "PRUNE"
    assert out["12"]["decision"] == "KEEP"
    assert out["13"]["decision"] == "PRUNE" and out["13"]["reason"] == "SAME_CRATE_DUP"
    assert out["14"]["decision"] == "PRUNE" and out["14"]["reason"] == "CROSS_CRATE_DUP"
    assert out["15"]["decision"] == "KEEP" and out["15"]["reason"] == "VA_SINGLE"
    # Greek bloat kept safely
    assert all(out[str(20 + i)]["decision"] == "KEEP" and out[str(20 + i)]["reason"] == "REVIEW_BLOAT" for i in range(10))
    # Foreign bloat trimmed to 5
    kept_bloat = [i for i in range(10) if out[str(40 + i)]["decision"] == "KEEP"]
    pruned_bloat = [i for i in range(10) if out[str(40 + i)]["decision"] == "PRUNE"]
    assert kept_bloat == [0, 1, 2, 3, 4]
    assert pruned_bloat == [5, 6, 7, 8, 9]


def test_04_curation_toggles_protect_coredj_and_atomic_write(env_fixture):
    c: TestClient = env_fixture["client"]
    h = {"Origin": "https://crates.kampisellis.com"}

    # Cannot flip CoreDJ via normal toggle or bulk artist toggle
    r1 = c.post("/api/batches/B0/prune", headers=h, json={"updates": [{"track_id": "1", "decision": "PRUNE"}]})
    assert r1.status_code == 200
    assert r1.json()["protected_skipped"] == 1

    r2 = c.post(
        "/api/batches/B0/prune-artist",
        headers=h,
        json={"crate_rel": "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop", "artist": "Massive Attack", "decision": "PRUNE"},
    )
    assert r2.status_code == 200
    assert r2.json()["protected_coredj"] == 1

    # Can toggle Catalog track and ADD/SKIP
    r3 = c.post("/api/batches/B0/prune", headers=h, json={"updates": [{"track_id": "2", "decision": "KEEP"}]})
    assert r3.json()["changed"] == 1 and r3.json()["prune_marked"] == 0

    r4 = c.post("/api/batches/B0/add", headers=h, json={"updates": [{"index": 0, "decision": "SKIP"}]})
    assert r4.json()["changed"] == 1 and r4.json()["add_marked"] == 0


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

    # Requeue stalled resets STALLED -> PENDING and clears wishlist_stalled.tsv
    rq = c.post("/api/stalled/requeue", headers=h, json={})
    assert rq.status_code == 200
    assert rq.json()["requeued"] == 1
    assert rq.json()["remaining_stalled"] == 0
