"""Tab 2: Κατάλογοι / Crates."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import VIEW_HELPERS, group_crates
from ..services.catalog import get_crates_overview, search_tracks
from ..services.curation import suggest_next_batch_id
from ..services.jobs import JobConflictError
from ..services.system import get_zfs_status

router = APIRouter()


class CreateBatchBody(BaseModel):
    crates: list[str]
    batch_id: str = ""
    top_n: int = 120
    offline: bool = False
    include_lb: bool = False


@router.get("/crates", response_class=HTMLResponse)
def crates_page(request: Request, q: str = "", crate: str = ""):
    settings = request.app.state.settings
    crates_list = get_crates_overview(settings)
    crate_groups = group_crates(crates_list)
    return request.app.state.templates.TemplateResponse(
        request,
        "crates.html",
        {
            "active_tab": "crates",
            "page_title": "Κατάλογοι",
            "crates": crates_list,
            "crate_groups": crate_groups,
            "suggested_batch": suggest_next_batch_id(settings),
            "initial_q": q,
            "initial_crate": crate,
            "jobs": request.app.state.jobs.get_status(),
            "zfs": get_zfs_status(),
            "v": VIEW_HELPERS,
        },
    )


@router.get("/api/crates")
def crates_api(request: Request):
    settings = request.app.state.settings
    return {
        "crates": get_crates_overview(settings),
        "suggested_batch": suggest_next_batch_id(settings),
    }


@router.get("/api/tracks")
def tracks_search_api(
    request: Request,
    q: str = "",
    crate_rel: str = "",
    tier: str = "",
    quality: str = "",
    limit: int = 100,
    offset: int = 0,
):
    settings = request.app.state.settings
    return search_tracks(
        settings,
        q=q,
        crate_rel=crate_rel,
        tier=tier,
        quality=quality,
        limit=limit,
        offset=offset,
    )


@router.post("/api/batches/create")
def create_batch_api(request: Request, body: CreateBatchBody):
    try:
        job = request.app.state.jobs.start_create_batch(
            crates=body.crates,
            batch_id=body.batch_id,
            top_n=body.top_n,
            offline=body.offline,
            include_lb=body.include_lb,
        )
        return {"ok": True, "job": job}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except JobConflictError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
