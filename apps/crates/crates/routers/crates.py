"""Tab 2: Κατάλογοι / Crates."""

from __future__ import annotations

import json
import subprocess

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import VIEW_HELPERS, group_crates
from ..services.catalog import get_crates_overview, load_crates_schema, search_tracks
from ..services.curation import suggest_next_batch_id
from ..services.jobs import JobConflictError
from ..services.system import get_zfs_status
from ..services.wishlist import _subprocess_env

router = APIRouter()


class CreateBatchBody(BaseModel):
    crates: list[str]
    batch_id: str = ""
    top_n: int = 120
    offline: bool = False
    include_lb: bool = False


class MoveTrackBody(BaseModel):
    target_crate: str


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


@router.post("/api/tracks/{track_id}/move")
def move_track_api(request: Request, track_id: int, body: MoveTrackBody):
    settings = request.app.state.settings
    target = (body.target_crate or "").strip().strip("/")
    valid_crates = {c["crate_rel"] for c in load_crates_schema(settings)}
    if not target or target not in valid_crates:
        return JSONResponse({"ok": False, "error": f"Μη έγκυρος φάκελος προορισμού: {target}"}, status_code=400)
    if track_id <= 0:
        return JSONResponse({"ok": False, "error": "Μη έγκυρο track_id."}, status_code=400)

    proc = subprocess.run(
        [
            settings.dj_curate_bin,
            "move-track",
            "--track-id",
            str(int(track_id)),
            "--target-crate",
            target,
        ],
        env=_subprocess_env(settings),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip() or f"Αποτυχία μετακίνησης (exit {proc.returncode})"
        return JSONResponse({"ok": False, "error": msg}, status_code=400)
    out = (proc.stdout or "").strip()
    data = {}
    if out:
        try:
            data = json.loads(out.splitlines()[-1])
        except json.JSONDecodeError:
            data = {"raw": out}
    return {"ok": True, **data}
