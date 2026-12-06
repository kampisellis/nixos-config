"""Tab 4: Downloads & Wishlist (drain monitor/control, slskd transfers, wishlist/backlog/stalled)."""

from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import VIEW_HELPERS, group_crates
from ..services.catalog import check_dedup, load_crates_schema
from ..services.jobs import JobConflictError, stream_drain_log
from ..services.system import get_slskd_status, get_zfs_status
from ..services.wishlist import (
    add_to_wishlist,
    bulk_remove_queue_items,
    parse_wishlist_items,
    read_backlog,
    read_stalled,
    remove_from_wishlist,
    requeue_stalled,
)

router = APIRouter()


class DrainStartBody(BaseModel):
    batch: str = ""
    lossless_only: bool = False
    include_wishlist: bool = False


class WishlistAddBody(BaseModel):
    artist: str
    title: str
    target_crate: str = ""
    force: bool = False


class WishlistRemoveBody(BaseModel):
    raw_line: str = ""
    id: int | None = None
    norm_key: str = ""


class RequeueStalledBody(BaseModel):
    batch: str = ""
    norm_keys: list[str] | None = None


class BulkRemoveBody(BaseModel):
    ids: list[int] = []
    batch: str = ""
    status: str = ""


def _build_downloads_payload(request: Request, batch: str = "", status: str = "", q: str = "") -> dict:
    settings = request.app.state.settings
    backlog_all = read_backlog(settings)
    q_low = (q or "").strip().casefold()
    backlog_filtered = [
        b for b in backlog_all
        if (not batch or b.get("batch_id", "") == batch)
        and (not status or b.get("status", "") == status)
        and (
            not q_low
            or q_low in (b.get("artist") or "").casefold()
            or q_low in (b.get("title") or "").casefold()
        )
    ]
    stalled = read_stalled(settings, batch=batch)
    bl_counts = dict(Counter(b.get("status", "") for b in backlog_all))
    batch_ids = sorted({b.get("batch_id", "") for b in backlog_all if b.get("batch_id")})
    slskd = get_slskd_status(settings, include_transfers=True)
    jobs_st = request.app.state.jobs.get_status()

    log_tail: list[str] = []
    if settings.drain_log_path.is_file():
        try:
            log_tail = settings.drain_log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
        except OSError:
            pass

    return {
        "slskd": slskd,
        "jobs": jobs_st,
        "backlog": backlog_filtered[:300],
        "backlog_total": len(backlog_filtered),
        "backlog_counts": bl_counts,
        "batch_ids": batch_ids,
        "stalled": stalled,
        "log_tail": log_tail,
    }


@router.get("/downloads", response_class=HTMLResponse)
def downloads_page(request: Request, batch: str = "", status: str | None = None, q: str = ""):
    settings = request.app.state.settings
    eff_status = "PENDING" if status is None else ("" if status.strip().upper() == "ALL" else status.strip().upper())
    data = _build_downloads_payload(request, batch=batch, status=eff_status, q=q)
    crates = load_crates_schema(settings)
    crate_groups = group_crates(crates)
    drain_active = bool(data["jobs"].get("drain_running") or data["jobs"].get("external_drain_active"))
    return request.app.state.templates.TemplateResponse(
        request,
        "downloads.html",
        {
            "active_tab": "downloads",
            "page_title": "Λήψεις & Ουρά",
            "data": data,
            "crates": crates,
            "crate_groups": crate_groups,
            "drain_active": drain_active,
            "filter_batch": batch,
            "filter_status": eff_status,
            "filter_q": q,
            "jobs": data["jobs"],
            "zfs": get_zfs_status(),
            "v": VIEW_HELPERS,
        },
    )


@router.get("/api/downloads/state")
def downloads_state_api(request: Request, batch: str = "", status: str = "", q: str = ""):
    eff_status = "" if status.strip().upper() == "ALL" else status.strip().upper()
    return _build_downloads_payload(request, batch=batch, status=eff_status, q=q)


@router.get("/api/downloads/log-stream")
async def downloads_log_stream(request: Request):
    return StreamingResponse(
        stream_drain_log(request.app.state.settings),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/drain/start")
def drain_start_api(request: Request, body: DrainStartBody):
    try:
        job = request.app.state.jobs.start_drain(
            batch=body.batch,
            lossless_only=body.lossless_only,
            include_wishlist=body.include_wishlist,
        )
        return {"ok": True, "job": job}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except JobConflictError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@router.post("/api/drain/pause")
def drain_pause_api(request: Request):
    try:
        res = request.app.state.jobs.pause_drain()
        return {"ok": True, **res}
    except JobConflictError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@router.get("/api/wishlist/dedup")
def wishlist_dedup_api(request: Request, artist: str = "", title: str = ""):
    settings = request.app.state.settings
    wl = parse_wishlist_items(settings)
    bl = read_backlog(settings)
    return check_dedup(settings, artist, title, wl, bl)


@router.post("/api/wishlist/add")
def wishlist_add_api(request: Request, body: WishlistAddBody):
    try:
        res = add_to_wishlist(
            request.app.state.settings,
            artist=body.artist,
            title=body.title,
            target_crate=body.target_crate,
            force=body.force,
        )
        return {"ok": True, **res}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/wishlist/remove")
def wishlist_remove_api(request: Request, body: WishlistRemoveBody):
    try:
        removed = remove_from_wishlist(
            request.app.state.settings,
            raw_line=body.raw_line,
            item_id=body.id,
            norm_key=body.norm_key,
        )
        return {"ok": True, "removed": removed}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/stalled/requeue")
def stalled_requeue_api(request: Request, body: RequeueStalledBody):
    try:
        res = requeue_stalled(
            request.app.state.settings,
            batch=body.batch,
            norm_keys=body.norm_keys,
        )
        return {"ok": True, **res}
    except RuntimeError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@router.post("/api/downloads/bulk-remove")
def downloads_bulk_remove_api(request: Request, body: BulkRemoveBody):
    try:
        res = bulk_remove_queue_items(
            request.app.state.settings,
            ids=body.ids,
            batch=body.batch,
            status=body.status,
        )
        return {"ok": True, **res}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.get("/api/jobs")
def jobs_status_api(request: Request):
    return request.app.state.jobs.get_status()
