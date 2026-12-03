"""Tab 1: Επισκόπηση (Overview)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import VIEW_HELPERS, sort_zfs_pools
from ..services.catalog import get_overview_stats
from ..services.curation import list_batches
from ..services.system import get_backup_window_status, get_slskd_status, get_sync_timer_status, get_zfs_status

router = APIRouter()


def _build_overview_payload(request: Request) -> dict:
    settings = request.app.state.settings
    jobs = request.app.state.jobs
    return {
        "library": get_overview_stats(settings),
        "zfs": get_zfs_status(),
        "slskd": get_slskd_status(settings, include_transfers=False),
        "sync_timer": get_sync_timer_status(),
        "backup_window": get_backup_window_status(),
        "jobs": jobs.get_status(),
        "batches": list_batches(settings),
    }


@router.get("/overview", response_class=HTMLResponse)
def overview_page(request: Request):
    data = _build_overview_payload(request)
    sorted_pools = sort_zfs_pools(data["zfs"].get("pools") or [])
    zfs_warn = bool(data["zfs"].get("brake_tripped")) or any(
        p.get("level") in {"warn", "brake"} for p in sorted_pools
    )
    slskd_ok = bool(data["slskd"].get("connected") and data["slskd"].get("logged_in"))
    health_alert = zfs_warn or (not slskd_ok)
    return request.app.state.templates.TemplateResponse(
        request,
        "overview.html",
        {
            "active_tab": "overview",
            "page_title": "Επισκόπηση",
            "data": data,
            "jobs": data["jobs"],
            "zfs": data["zfs"],
            "sorted_pools": sorted_pools,
            "zfs_warn": zfs_warn,
            "slskd_ok": slskd_ok,
            "health_alert": health_alert,
            "v": VIEW_HELPERS,
        },
    )


@router.get("/api/overview")
def overview_api(request: Request):
    return _build_overview_payload(request)
