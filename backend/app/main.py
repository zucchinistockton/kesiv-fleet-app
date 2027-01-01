"""Application factory: the API under /api/v1 and the built console from ``static_dir``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import text
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import watch
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_sessionmaker
from app.core.deps import Resources
from app.core.errors import install_error_handlers
from app.core.middleware import ASGIApp, CoreMiddleware
from app.core.security import Sessions
from app.core.vault import Vault
from app.modules import (
    abuse,
    auth,
    containers,
    contracts,
    importer,
    instances,
    nodes,
    orders,
    registry,
    secrets,
    settings,
)


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(levelname)s %(name)s %(message)s", force=True)
    # httpx logs request URLs, and Telegram's carry the bot token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True


@asynccontextmanager
async def open_resources(s: Settings, *, adopting: bool = False) -> AsyncIterator[Resources]:
    engine = make_engine(s.database_url)
    async with httpx.AsyncClient(follow_redirects=False) as http:
        res = Resources(
            settings=s,
            engine=engine,
            db=make_sessionmaker(engine),
            vault=Vault.from_file(s.identity_path()),
            sessions=Sessions(s),
            http=http,
        )
        try:
            if not adopting:  # a database from another server fails this check until adopted
                async with res.db() as db:
                    await secrets.load_recovery(db, res.vault)
            yield res
        finally:
            await engine.dispose()


def create_api(s: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_resources(s) as res:
            app.state.res = res
            background = asyncio.create_task(watch.loop(res))
            yield
            background.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await background

    app = FastAPI(title="Kesiv Fleet", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)  # fmt: skip
    install_error_handlers(app)

    api = APIRouter(prefix="/api/v1")
    for module in (auth, registry, containers, contracts, secrets, settings, importer, abuse,
                   nodes, instances, orders):  # fmt: skip
        api.include_router(module.router)

    @api.get("/health")
    async def health(request: Request) -> JSONResponse:
        try:
            async with request.app.state.res.db() as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"ok": False}, 503)
        return JSONResponse({"ok": True})

    app.include_router(api)
    if s.static_dir:
        console(app, s.static_dir.resolve())
    return app


def console(app: FastAPI, root: Path) -> None:
    @app.get("/{path:path}", include_in_schema=False)
    async def page(path: str) -> Response:
        """A built file, or index.html for the console's own routes."""
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        file = (root / path).resolve()
        if path and file.is_file() and file.is_relative_to(root):
            # Vite puts a content hash in every asset name.
            forever = "public, max-age=31536000, immutable"
            cache = forever if path.startswith("assets/") else "no-cache"
            return FileResponse(file, headers={"cache-control": cache})
        if path.startswith("assets/"):
            raise HTTPException(404, "Not found")
        return FileResponse(root / "index.html", headers={"cache-control": "no-cache"})


def wrap(api: FastAPI, s: Settings) -> ASGIApp:
    """Middlewares go around FastAPI, so even its 500 page carries the security headers."""
    guarded = TrustedHostMiddleware(api, allowed_hosts=s.hosts, www_redirect=False)
    secure = s.public_url if s.cookie_secure else None
    return CoreMiddleware(guarded, s.trusted_networks, secure)  # type: ignore[arg-type]


def create_app() -> ASGIApp:
    s = get_settings()
    configure_logging(s.log_level)
    return wrap(create_api(s), s)
