"""FastAPI entrypoint, CSRF Origin guard, healthcheck, and router wiring."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Settings
from .routers import crates, curation, downloads, overview
from .services.jobs import JobManager

PKG_DIR = Path(__file__).resolve().parent
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    app = FastAPI(title="Crates — DJ Library Control Center", docs_url=None, redoc_url=None)
    app.state.settings = cfg
    app.state.jobs = JobManager(cfg)
    app.state.templates = Jinja2Templates(directory=str(PKG_DIR / "templates"))

    allowed_origins = {
        cfg.origin,
        f"http://127.0.0.1:{cfg.port}",
        f"http://localhost:{cfg.port}",
        "http://testserver",
        "https://testserver",
    }

    @app.middleware("http")
    async def csrf_origin_guard(request: Request, call_next):
        if request.method not in SAFE_METHODS:
            origin = (request.headers.get("origin") or "").rstrip("/")
            if origin:
                if origin not in allowed_origins:
                    return JSONResponse(
                        {"ok": False, "error": f"CSRF Origin rejected: {origin}"},
                        status_code=403,
                    )
            else:
                referer = request.headers.get("referer") or ""
                x_req = request.headers.get("x-requested-with") or ""
                ref_ok = any(referer.startswith(o + "/") or referer == o for o in allowed_origins)
                if not (ref_ok and x_req == "CratesUI"):
                    return JSONResponse(
                        {"ok": False, "error": "Missing or invalid Origin / X-Requested-With header"},
                        status_code=403,
                    )
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=str(PKG_DIR / "static")), name="static")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def root():
        return RedirectResponse(url="/overview", status_code=302)

    app.include_router(overview.router)
    app.include_router(crates.router)
    app.include_router(curation.router)
    app.include_router(downloads.router)
    return app


app = create_app()
