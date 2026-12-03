"""Homelab system status: ZFS pools (vs 72% brake), slskd API, systemd timer, backup window."""

from __future__ import annotations

import datetime
import subprocess

import requests

from ..config import BACKUP_WINDOW_END, BACKUP_WINDOW_START, ZFS_BRAKE_PCT, Settings, read_credential_key


def _fmt_bytes(n: int) -> str:
    if n <= 0:
        return "0 B"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    val = float(n)
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.1f} {units[idx]}"


def get_zfs_status() -> dict:
    """Read tank & backup pool capacities via `zpool list`."""
    pools: list[dict] = []
    brake_tripped = False
    try:
        r = subprocess.run(
            ["zpool", "list", "-H", "-p", "-o", "name,size,alloc,free,capacity,health", "tank", "backup"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0:
            for line in r.stdout.strip().splitlines():
                parts = line.split()
                if len(parts) < 6:
                    continue
                name, size_s, alloc_s, free_s, cap_s, health = parts[:6]
                size_b = int(size_s)
                alloc_b = int(alloc_s)
                free_b = int(free_s)
                cap_pct = int(cap_s.rstrip("%"))
                if cap_pct >= ZFS_BRAKE_PCT:
                    brake_tripped = True
                    level = "brake"
                elif cap_pct >= ZFS_BRAKE_PCT - 7:
                    level = "warn"
                else:
                    level = "ok"
                pools.append({
                    "name": name,
                    "size_bytes": size_b,
                    "alloc_bytes": alloc_b,
                    "free_bytes": free_b,
                    "size_h": _fmt_bytes(size_b),
                    "alloc_h": _fmt_bytes(alloc_b),
                    "free_h": _fmt_bytes(free_b),
                    "capacity_pct": cap_pct,
                    "health": health,
                    "level": level,
                })
    except Exception:
        pass
    return {
        "available": len(pools) > 0,
        "brake_threshold": ZFS_BRAKE_PCT,
        "brake_tripped": brake_tripped,
        "pools": pools,
    }


def get_backup_window_status(now: datetime.datetime | None = None) -> dict:
    """Report whether the 02:15–08:00 EET nightly backup window is active."""
    dt = now or datetime.datetime.now()
    hm = (dt.hour, dt.minute)
    active = BACKUP_WINDOW_START <= hm < BACKUP_WINDOW_END
    return {
        "active": active,
        "window": "02:15–08:00",
        "local_time": dt.strftime("%H:%M"),
    }


def get_sync_timer_status() -> dict:
    """Query dj-library-sync.timer and dj-library-sync.service via systemctl show."""
    out = {
        "available": False,
        "timer_active": "unknown",
        "service_active": "unknown",
        "next_run": "",
        "last_trigger": "",
    }
    try:
        r_t = subprocess.run(
            [
                "systemctl", "show", "dj-library-sync.timer",
                "--property=ActiveState,SubState,NextElapseUSecRealtime,LastTriggerUSec",
            ],
            capture_output=True,
            text=True,
            timeout=4,
        )
        r_s = subprocess.run(
            ["systemctl", "show", "dj-library-sync.service", "--property=ActiveState,SubState"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if r_t.returncode == 0:
            kv = dict(line.split("=", 1) for line in r_t.stdout.splitlines() if "=" in line)
            out["available"] = True
            out["timer_active"] = kv.get("ActiveState", "unknown")
            out["next_run"] = kv.get("NextElapseUSecRealtime", "") or "-"
            out["last_trigger"] = kv.get("LastTriggerUSec", "") or "-"
        if r_s.returncode == 0:
            kvs = dict(line.split("=", 1) for line in r_s.stdout.splitlines() if "=" in line)
            out["service_active"] = kvs.get("ActiveState", "unknown")
    except Exception:
        pass
    return out


def _flatten_slskd_transfers(raw: object) -> list[dict]:
    items: list[dict] = []
    if not isinstance(raw, list):
        return items
    for user_entry in raw:
        if not isinstance(user_entry, dict):
            continue
        username = str(user_entry.get("username") or "")
        for d in user_entry.get("directories") or []:
            for f in d.get("files") or []:
                size = int(f.get("size") or 0)
                xfer = int(f.get("bytesTransferred") or 0)
                pct = round((xfer / size) * 100.0, 1) if size > 0 else 0.0
                fname = str(f.get("filename") or "")
                short_name = fname.replace("\\", "/").split("/")[-1]
                items.append({
                    "username": username,
                    "filename": short_name,
                    "full_path": fname,
                    "state": str(f.get("state") or ""),
                    "size": size,
                    "size_h": _fmt_bytes(size),
                    "bytes_transferred": xfer,
                    "pct": pct,
                    "average_speed": round(float(f.get("averageSpeed") or 0.0) / 1024.0, 1),
                    "requested_at": str(f.get("requestedAt") or ""),
                })
    return items


def get_slskd_status(settings: Settings, include_transfers: bool = False) -> dict:
    """Read-only health, server state, and optional transfers from local slskd REST API."""
    api_key = read_credential_key(
        "slskd_env",
        "SLSKD_API_KEY",
        settings.credentials_dir,
        "/var/lib/secrets/slskd.env",
    )
    res: dict = {
        "reachable": False,
        "connected": False,
        "logged_in": False,
        "state": "Unknown",
        "has_api_key": bool(api_key),
        "downloads_summary": {"total": 0, "active": 0, "queued": 0, "completed": 0, "errored": 0},
        "uploads_summary": {"total": 0, "active": 0},
        "downloads": [],
        "uploads": [],
    }
    try:
        rh = requests.get(f"{settings.slskd_url}/health", timeout=2.5)
        res["reachable"] = rh.status_code == 200
    except Exception:
        return res

    if not api_key:
        res["state"] = "No API key"
        return res

    headers = {"X-API-Key": api_key}
    try:
        rs = requests.get(f"{settings.slskd_url}/api/v0/server", headers=headers, timeout=3.0)
        if rs.status_code == 200:
            srv = rs.json() or {}
            res["connected"] = bool(srv.get("isConnected"))
            res["logged_in"] = bool(srv.get("isLoggedIn"))
            res["state"] = str(srv.get("state") or "Unknown")
    except Exception:
        pass

    try:
        rd = requests.get(f"{settings.slskd_url}/api/v0/transfers/downloads", headers=headers, timeout=3.0)
        if rd.status_code == 200:
            dls = _flatten_slskd_transfers(rd.json())
            active = sum(1 for x in dls if "InProgress" in x["state"] or "Initializing" in x["state"])
            queued = sum(1 for x in dls if "Queued" in x["state"] or "Requested" in x["state"])
            completed = sum(1 for x in dls if "Succeeded" in x["state"])
            errored = sum(1 for x in dls if "Errored" in x["state"] or "Rejected" in x["state"] or "TimedOut" in x["state"])
            res["downloads_summary"] = {
                "total": len(dls),
                "active": active,
                "queued": queued,
                "completed": completed,
                "errored": errored,
            }
            if include_transfers:
                # Show active/queued first, then most recent
                def _sort_key(x: dict) -> tuple:
                    st = x["state"]
                    prio = 0 if ("InProgress" in st or "Initializing" in st) else (1 if "Queued" in st or "Requested" in st else 2)
                    return (prio, x.get("requested_at", ""))
                dls.sort(key=lambda x: (_sort_key(x)[0], x.get("requested_at", "")))
                # Reverse non-active by timestamp descending while keeping active first
                actives = [x for x in dls if "InProgress" in x["state"] or "Initializing" in x["state"] or "Queued" in x["state"] or "Requested" in x["state"]]
                others = sorted(
                    [x for x in dls if x not in actives],
                    key=lambda x: x.get("requested_at", ""),
                    reverse=True,
                )
                res["downloads"] = (actives + others)[:80]
    except Exception:
        pass

    try:
        ru = requests.get(f"{settings.slskd_url}/api/v0/transfers/uploads", headers=headers, timeout=3.0)
        if ru.status_code == 200:
            ups = _flatten_slskd_transfers(ru.json())
            active_u = sum(1 for x in ups if "InProgress" in x["state"] or "Queued" in x["state"])
            res["uploads_summary"] = {"total": len(ups), "active": active_u}
            if include_transfers:
                res["uploads"] = sorted(ups, key=lambda x: x.get("requested_at", ""), reverse=True)[:40]
    except Exception:
        pass

    return res
