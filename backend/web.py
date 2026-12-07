"""HTTP app: the built frontend, the catalogue API and baked map tiles."""
from __future__ import annotations

import base64
import re
import secrets
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request, Response
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .refresh import CATALOG_FILE, STATS_FILE

TILE_LAYER_RE = re.compile(r"^[a-z0-9-]+$")
TILE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
ALREADY_COMPRESSED = (".png", ".jpg", ".jpeg", ".webp", ".ktx2", ".wasm", ".gz")


class CompressText:
    """Gzip replies except formats that are compressed already (map tiles, textures)."""

    def __init__(self, app: ASGIApp, minimum_size: int = 2048):
        self.plain = app
        self.zipped = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        skip = scope["type"] != "http" or scope["path"].lower().endswith(ALREADY_COMPRESSED)
        await (self.plain if skip else self.zipped)(scope, receive, send)


def create_app(
    data_dir: Path,
    static_dir: Path | None,
    user: str | None = None,
    password: str | None = None,
    before_read: Callable[[], None] = lambda: None,
) -> FastAPI:
    """``before_read`` is called before data files are read (Modal: volume reload).
    With ``user`` and ``password`` set, everything except ``/healthz`` needs HTTP Basic auth."""
    app = FastAPI(title="Orbit Globe", docs_url=None, redoc_url=None, openapi_url=None)
    # The script bundle is 4 MB uncompressed. Replies that carry their own
    # Content-Encoding (the catalogue) are passed through untouched.
    app.add_middleware(CompressText)

    if user and password:
        expected = b"Basic " + base64.b64encode(f"{user}:{password}".encode())

        @app.middleware("http")
        async def basic_auth(request: Request, call_next):
            if request.url.path == "/healthz":
                return await call_next(request)
            # Bytes, because compare_digest rejects text with non-ASCII characters.
            if not secrets.compare_digest(request.headers.get("authorization", "").encode(), expected):
                return Response("Sign in to Orbit Globe.", 401, {"WWW-Authenticate": 'Basic realm="Orbit Globe"'})
            return await call_next(request)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    def data_file(name: str) -> Path:
        before_read()
        path = data_dir / name
        if not path.exists():
            raise HTTPException(503, "The catalogue has not been built yet.")
        return path

    @app.get("/api/catalog")
    def get_catalog() -> Response:
        return Response(
            data_file(CATALOG_FILE).read_bytes(),
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=600"},
        )

    @app.get("/api/stats")
    def get_stats() -> Response:
        return Response(data_file(STATS_FILE).read_bytes(), media_type="application/json",
                        headers={"Cache-Control": "private, max-age=300"})

    @app.get("/api/layers")
    def get_layers() -> Response:
        """Which baked tile layers exist. ``{}`` until the bake job has run."""
        before_read()
        manifest = data_dir / "tiles" / "manifest.json"
        body = manifest.read_bytes() if manifest.exists() else b"{}"
        return Response(body, media_type="application/json", headers={"Cache-Control": "private, max-age=300"})

    @app.get("/tiles/{layer}/{z}/{x}/{y}.{ext}")
    def get_tile(layer: str, z: int, x: int, y: int, ext: str) -> FileResponse:
        if not TILE_LAYER_RE.match(layer) or ext not in TILE_TYPES:
            raise HTTPException(404)
        path = data_dir / "tiles" / layer / str(z) / str(x) / f"{y}.{ext}"
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path, media_type=TILE_TYPES[ext], headers={"Cache-Control": "private, max-age=86400"})

    if static_dir and static_dir.exists():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app
