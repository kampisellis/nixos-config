"""Tab 3: Curation (Unified Prune + Add review, dry-run, apply+drain, undo)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import VIEW_HELPERS
from ..services.curation import (
    BatchBusyError,
    BatchReadOnlyError,
    bulk_update_curation_decisions,
    delete_or_archive_batch,
    get_batch_detail,
    list_batches,
    load_pinned_artists,
    load_pinned_map,
    toggle_pinned_artist,
    toggle_pinned_track,
    update_add_decisions,
    update_prune_by_artist,
    update_prune_decisions,
)
from ..services.jobs import JobConflictError
from ..services.system import get_zfs_status

router = APIRouter()


class PruneDecisionsBody(BaseModel):
    updates: list[dict]


class PruneArtistBody(BaseModel):
    crate_rel: str
    artist: str
    decision: str


class AddDecisionsBody(BaseModel):
    updates: list[dict]


class ExecuteBatchBody(BaseModel):
    prune_only: bool = False
    start_drain_after: bool = True
    lossless_only: bool = False


class PinToggleBody(BaseModel):
    artist: str
    title: str
    pinned: bool | None = None
    batch_id: str = ""
    track_id: str = ""


class PinArtistBody(BaseModel):
    artist: str
    pinned: bool | None = None
    batch_id: str = ""


class BulkDecisionsBody(BaseModel):
    kind: str
    decision: str
    track_ids: list[str] = []
    indices: list[int] = []


@router.get("/curation", response_class=HTMLResponse)
def curation_page(request: Request, batch: str = "", sub: str = "prune"):
    settings = request.app.state.settings
    batches = list_batches(settings)
    selected_id = batch.strip() or (batches[0]["batch_id"] if batches else "")
    detail = None
    if selected_id:
        try:
            detail = get_batch_detail(settings, selected_id)
        except ValueError:
            detail = None
    selected_batch = next((b for b in batches if b["batch_id"] == selected_id), None)
    selected_status = selected_batch["status"] if selected_batch else "Draft"
    is_readonly = selected_status != "Draft"
    batch_crates: list[str] = []
    if detail:
        seen_c: set[str] = set()
        for r in (detail.get("prune_rows") or []):
            cr = (r.get("crate_rel") or "").strip()
            if cr and cr not in seen_c:
                seen_c.add(cr)
                batch_crates.append(cr)
        for r in (detail.get("add_rows") or []):
            cr = (r.get("target_crate") or "").strip()
            if cr and cr not in seen_c:
                seen_c.add(cr)
                batch_crates.append(cr)
        for cr in (detail.get("crates") or []):
            if cr and cr not in seen_c:
                seen_c.add(cr)
                batch_crates.append(cr)
    sub_tab = "add" if sub == "add" else "prune"
    return request.app.state.templates.TemplateResponse(
        request,
        "curation.html",
        {
            "active_tab": "curation",
            "page_title": "Curation",
            "batches": batches,
            "selected_id": selected_id,
            "selected_batch": selected_batch,
            "selected_status": selected_status,
            "is_readonly": is_readonly,
            "batch_crates": batch_crates,
            "detail": detail,
            "sub_tab": sub_tab,
            "jobs": request.app.state.jobs.get_status(),
            "zfs": get_zfs_status(),
            "v": VIEW_HELPERS,
        },
    )


@router.get("/api/batches")
def batches_list_api(request: Request):
    return {"batches": list_batches(request.app.state.settings)}


@router.get("/api/batches/{batch_id}")
def batch_detail_api(request: Request, batch_id: str):
    try:
        detail = get_batch_detail(request.app.state.settings, batch_id)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if detail is None:
        return JSONResponse({"ok": False, "error": "Το batch δεν βρέθηκε."}, status_code=404)
    return {"ok": True, "batch": detail}


@router.post("/api/batches/{batch_id}/prune")
def update_prune_api(request: Request, batch_id: str, body: PruneDecisionsBody):
    try:
        res = update_prune_decisions(
            request.app.state.settings,
            batch_id,
            body.updates,
        )
        return {"ok": True, **res}
    except BatchReadOnlyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.post("/api/batches/{batch_id}/prune-artist")
def update_prune_artist_api(request: Request, batch_id: str, body: PruneArtistBody):
    try:
        res = update_prune_by_artist(
            request.app.state.settings,
            batch_id,
            body.crate_rel,
            body.artist,
            body.decision,
        )
        return {"ok": True, **res}
    except BatchReadOnlyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.post("/api/batches/{batch_id}/add")
def update_add_api(request: Request, batch_id: str, body: AddDecisionsBody):
    try:
        res = update_add_decisions(request.app.state.settings, batch_id, body.updates)
        return {"ok": True, **res}
    except BatchReadOnlyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.post("/api/curation/{batch_id}/bulk-decisions")
def bulk_decisions_api(request: Request, batch_id: str, body: BulkDecisionsBody):
    try:
        res = bulk_update_curation_decisions(
            request.app.state.settings,
            batch_id,
            kind=body.kind,
            decision=body.decision,
            track_ids=body.track_ids,
            indices=body.indices,
        )
        return {"ok": True, **res}
    except BatchReadOnlyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.delete("/api/curation/{batch_id}")
def delete_or_archive_batch_api(request: Request, batch_id: str):
    st = request.app.state.jobs.get_status()
    active_bids: set[str] = set()
    for key in ("pipeline_job", "drain_job"):
        j = st.get(key)
        if j and j.get("status") == "running" and j.get("batch_id"):
            active_bids.add(str(j["batch_id"]))
    try:
        res = delete_or_archive_batch(request.app.state.settings, batch_id, active_batch_ids=active_bids)
        return {"ok": True, **res}
    except BatchBusyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@router.post("/api/batches/{batch_id}/dry-run")
def batch_dry_run_api(request: Request, batch_id: str, prune_only: bool = False, kind: str = "apply"):
    try:
        res = request.app.state.jobs.run_dry_run(kind=kind, batch_id=batch_id, prune_only=prune_only)
        return res
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/batches/{batch_id}/execute")
def execute_batch_api(request: Request, batch_id: str, body: ExecuteBatchBody):
    try:
        job = request.app.state.jobs.start_execute_batch(
            batch_id=batch_id,
            prune_only=body.prune_only,
            start_drain_after=body.start_drain_after,
            lossless_only=body.lossless_only,
        )
        return {"ok": True, "job": job}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except JobConflictError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@router.post("/api/batches/{batch_id}/undo")
def undo_batch_api(request: Request, batch_id: str):
    try:
        job = request.app.state.jobs.start_undo_batch(batch_id=batch_id)
        return {"ok": True, "job": job}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except JobConflictError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@router.get("/api/pinned")
def list_pinned_api(request: Request):
    settings = request.app.state.settings
    items = load_pinned_map(settings)
    artists = load_pinned_artists(settings)
    return {"ok": True, "count": len(items), "items": items, "pinned_artists": artists}


@router.post("/api/pinned/toggle")
def toggle_pinned_api(request: Request, body: PinToggleBody):
    try:
        res = toggle_pinned_track(
            request.app.state.settings,
            artist=body.artist,
            title=body.title,
            pinned=body.pinned,
            batch_id=body.batch_id,
            track_id=body.track_id,
        )
        return {"ok": True, **res}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.post("/api/curation/pin-artist")
def pin_artist_api(request: Request, body: PinArtistBody):
    try:
        res = toggle_pinned_artist(
            request.app.state.settings,
            artist=body.artist,
            pinned=body.pinned,
            batch_id=body.batch_id,
        )
        return {"ok": True, **res}
    except BatchReadOnlyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
