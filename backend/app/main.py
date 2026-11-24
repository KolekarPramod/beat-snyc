"""FastAPI application: API under /api, WebSocket at /ws, built frontend served at /."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

from app.api import admin, ai, analysis, auth, extract, feedback, jobs, media, projects, renders, timeline, uploads, ws
from app.core.config import get_settings
from app.core.db import get_engine, init_engine
from app.core.lan import access_urls, allowed_origins
from app.core.logging import setup_logging
from app.core.middleware import CSRFMiddleware, LANGuardMiddleware, SecurityHeadersMiddleware
from app.services import storage
from app.services.events import hub

log = logging.getLogger("beatsync.api")
VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    setup_logging("beatsync.api")
    init_engine()
    storage.ensure_dirs()
    if "users" not in inspect(get_engine()).get_table_names():
        log.error("Database is not initialized – run scripts/init.sh")
    await hub.start()
    urls = access_urls()
    log.info("BeatSync API ready — Local: %s   LAN: %s", urls["local"], "  ".join(urls["lan"]) or "(no LAN interface)")
    yield
    await hub.stop()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="BeatSync Editor API", version=VERSION, lifespan=lifespan,
                  docs_url="/api/docs", redoc_url="/api/redoc", openapi_url="/api/openapi.json")

    api_routers = [auth.router, projects.router, uploads.router, media.router, analysis.router, timeline.router,
                   renders.router, jobs.router, feedback.router, admin.router, ai.router, extract.router]
    for r in api_routers:
        app.include_router(r, prefix="/api")
    app.include_router(ws.router)

    @app.exception_handler(OperationalError)
    async def db_busy(_request, exc: OperationalError):  # type: ignore[no-untyped-def]
        if "locked" in str(exc.orig).lower() or "busy" in str(exc.orig).lower():
            log.warning("database busy: %s", exc.orig)
            return JSONResponse({"detail": "Server is busy – please retry"}, status_code=503, headers={"Retry-After": "2"})
        log.exception("database error")
        return JSONResponse({"detail": "Database error"}, status_code=500)

    @app.get("/api/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok", "version": VERSION}

    @app.get("/api/system/access", tags=["system"])
    def access() -> dict:
        return {"urls": access_urls()}

    # middleware (outermost last)
    app.add_middleware(CORSMiddleware, allow_origins=allowed_origins(), allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(LANGuardMiddleware)

    dist = Path(s.frontend_dist).resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):  # type: ignore[no-untyped-def]
        if full_path.startswith(("api/", "ws")):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        index = dist / "index.html"
        if not index.exists():
            return JSONResponse({"detail": "Frontend not built – run scripts/setup.sh (npm run build)"}, status_code=503)
        if full_path:
            candidate = (dist / full_path).resolve()
            if dist in candidate.parents and candidate.is_file():
                cache = "public, max-age=31536000, immutable" if "/assets/" in f"/{full_path}" else "no-cache"
                return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
