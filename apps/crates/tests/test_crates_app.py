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

    fake_pop = {
        "lb_tracks": {f"track {i}": (100000 - i * 5000 if i < 5 else 3000) for i in range(10)},
        "top1_lb": 100000,
        "lfm_tracks": {},
        "top1_lfm": 0,
        "lfm_artist_names": ["Bloat Band"],
    }
    empty_pop = {"lb_tracks": {}, "top1_lb": 0, "lfm_tracks": {}, "top1_lfm": 0, "lfm_artist_names": []}

    def _mock_pop(artist, sess, cache, lfm_key):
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
    assert out["14"]["decision"] == "PRUNE" and out["14"]["reason"] == "CROSS_CRATE_DUP -> keep in Ξένα/03_Funk - Disco - Soul"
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
        json={"crate_rel": "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop", "artist": "Massive Attack", "decision": "KEEP"},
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
    assert "Funk - Disco - Soul" in format_prune_reason("CROSS_CRATE_DUP -> keep in Ξένα/03_Funk - Disco - Soul")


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


def test_07_hard_rules_safe_defaults_and_cross_crate_winner(env_fixture):
    settings: Settings = env_fixture["settings"]
    bdir = settings.curation_dir / "B_HARD"
    bdir.mkdir(parents=True)
    cr_rock = "Ξένα/01_Rock & Classic Rock"
    cr_house = "Ξένα/07_Electronic - Club/01_House & Dance-Eurodance"
    cr_pop = "Ξένα/02_Pop & 80s-90s Classics"
    cr_funk = "Ξένα/03_Funk - Disco - Soul"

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


def test_08_safe_default_rel_pop_confidence_gate_and_track_info(env_fixture):
    settings: Settings = env_fixture["settings"]
    from crates.services.tsv_io import read_tsv, write_tsv

    cr_en = "Ξένα/04_Jazz - Blues - Lounge"  # Tier A, non-mega (thresh 10, top_k 5, ceiling 15)
    cr_gr_b = "Ελληνικά/02_Λαϊκό/01_Ζεϊμπέκικα"  # Tier B Greek (gate 60%, prune < 5%)

    def pop(lb=None, top1_lb=0, lfm=None, top1_lfm=0):
        return {
            "lb_tracks": lb or {}, "top1_lb": top1_lb,
            "lfm_tracks": lfm or {}, "top1_lfm": top1_lfm,
            "lfm_artist_names": ["X"],
        }

    def run(batch, cr, artist, titles, pop_data, track_info=None):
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
        track_calls: list[str] = []

        def _info(names, title, sess, cache, key):
            track_calls.append(title)
            return (track_info or {}).get(title, (None, False))

        with mock.patch("crates.services.prune_proposals._fetch_artist_popularity", return_value=pop_data), \
             mock.patch("crates.services.prune_proposals._fetch_lastfm_track_listeners", side_effect=_info), \
             mock.patch("crates.services.prune_proposals.read_credential_key", return_value="testkey"):
            generate_prune_proposals(settings, batch, [cr], offline=False)
        out = {r["track_id"]: r for r in read_tsv(bdir / f"{batch}_prune.tsv")}
        return [out[str(i + 1)] for i in range(len(titles))], track_calls

    # 1. Only 1/10 matched (10% < 40%, < 5 matches) -> everything KEEP_LOW_DATA
    titles = [f"Song {i:02d}" for i in range(1, 11)]
    rows, _ = run("B_G1", cr_en, "Artist One", titles, pop(lb={"song 01": 90000}, top1_lb=100000))
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 2. Low artist volume (top1_lb=200 < 500, top1_lfm=1000 < 5000) -> KEEP_LOW_DATA
    rows, _ = run(
        "B_G2", cr_en, "Artist Two", titles,
        pop(lb={f"song {i:02d}": 200 - i for i in range(1, 11)}, top1_lb=200,
            lfm={f"song {i:02d}": 1000 - i for i in range(1, 11)}, top1_lfm=1000),
    )
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 3. Relative popularity, 8%-15% grey zone stays KEEP, targeted track.getInfo
    titles12 = [f"Song {i:02d}" for i in range(1, 13)]
    lfm = {
        "song 01": 100000, "song 02": 90000, "song 03": 80000, "song 04": 70000, "song 05": 60000,
        "song 06": 20000, "song 07": 20000, "song 08": 10000, "song 09": 3000, "song 10": 3000,
    }
    rows, calls = run(
        "B_G3", cr_en, "Artist Three", titles12, pop(lfm=lfm, top1_lfm=100000),
        track_info={"Song 11": (None, True), "Song 12": (2000, True)},
    )
    assert sorted(calls) == ["Song 11", "Song 12"]  # only the unmatched ones are looked up
    for r in rows[:5]:
        assert r["decision"] == "KEEP" and r["reason"].startswith("KEEP_TOP")
    for r in rows[5:7]:
        assert r["decision"] == "KEEP" and r["reason"].startswith("KEEP_POPULAR")
    assert rows[7]["decision"] == "KEEP" and rows[7]["reason"].startswith("KEEP_SAFE")
    for r in rows[8:10]:
        assert r["decision"] == "PRUNE" and r["reason"].startswith("DISCOG_FILLER")
    assert rows[10]["decision"] == "KEEP" and rows[10]["reason"] == "UNRECOGNIZED_SAFE"
    assert rows[11]["decision"] == "PRUNE" and rows[11]["reason"].startswith("DISCOG_FILLER (2.0%")

    # 4a. Greek Tier B: 5/10 matched (50% < 60%) -> KEEP_LOW_DATA
    gr_titles = [f"Τραγούδι {i:02d}" for i in range(1, 11)]
    from crates.normalize import phonetic_key
    gk = [phonetic_key(t) for t in gr_titles]
    lb5 = {gk[i]: 100000 - i * 1000 for i in range(5)}
    rows, _ = run("B_G4A", cr_gr_b, "Ελληνας Α", gr_titles, pop(lb=lb5, top1_lb=100000))
    assert all(r["decision"] == "KEEP" and r["reason"] == "KEEP_LOW_DATA" for r in rows)

    # 4b. Greek Tier B: 7/10 matched (70%): 6% stays KEEP (>= 5%), 3% is PRUNE
    lb7 = {gk[i]: 100000 - i * 10000 for i in range(5)}
    lb7[gk[5]] = 6000
    lb7[gk[6]] = 3000
    rows, _ = run("B_G4B", cr_gr_b, "Ελληνας Β", gr_titles, pop(lb=lb7, top1_lb=100000))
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
            "crate_rel": "Ξένα/07_Electronic - Club/03_Downtempo & Trip-Hop",
            "artist": "Portishead",
            "decision": "PRUNE",
        },
    )
    assert rb.status_code == 200
    assert rb.json()["changed"] == 0 and rb.json()["protected_pinned"] == 1

    # Pinned tracks must never be proposed for PRUNE by short/noise/bloat rules
    bdir = settings.curation_dir / "B_PIN"
    bdir.mkdir(parents=True)
    cr = "Ξένα/01_Rock & Classic Rock"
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
