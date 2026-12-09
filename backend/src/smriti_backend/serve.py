"""The deployed app: the API under /api and the built web app at /, one process.

    uvicorn smriti_backend.serve:app

In development the Vite server serves the web app and proxies /api to the API
(`smriti_backend.main:app`). A deployment (eko-deploy, behind nginx at
https://indev.eko.in/<project>/ with the prefix stripped) has no Vite server, so
this app serves both: requests for /api/... go to the API unchanged, everything
else is a file of the web build (WEB_DIST_DIR), and unknown paths get index.html
so the single-page app's own routes (/conversations/<id>, /admin/users, ...)
work on reload.
"""

from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from smriti_backend.main import create_app, lifespan
from smriti_backend.security_headers import SecurityHeaders, web_csp
from smriti_backend.settings import get_settings

# Vite names every built script, style sheet and font after its content hash
# (assets/index-3f9a1c.js), so those never change and may be kept for a year. The page
# itself (index.html, also returned for every client route) is never stored (14.17):
# not by the browser's HTTP cache, nor by its back/forward cache, so an old page that
# points at the old scripts is never shown after a deploy. Other files (favicon,
# version.json) are checked with the server on each load.
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
PAGE = "no-store"


def cache_control(path: str, content_type: str = "") -> str:
    if path.startswith("assets/") and not content_type.startswith("text/html"):
        return IMMUTABLE
    return PAGE if content_type.startswith("text/html") else REVALIDATE


class SinglePageApp(StaticFiles):
    """Static files, with index.html for any path that is not a file (client routes).
    Hashed build assets are cached for a year; everything else is revalidated."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return self._page(await super().get_response("index.html", scope))
        if response.status_code == 404:
            return self._page(await super().get_response("index.html", scope))
        response.headers["Cache-Control"] = cache_control(
            path, response.headers.get("content-type", "")
        )
        return response

    @staticmethod
    def _page(response: Response) -> Response:
        response.headers["Cache-Control"] = PAGE
        return response


def create_served_app(web_dir: Path | None) -> FastAPI:
    # The API's lifespan (flushing telemetry on exit) runs here: a mounted app's own
    # lifespan is not run by Starlette.
    outer = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    outer.mount("/api", create_app())
    if web_dir is not None and (web_dir / "index.html").is_file():
        # The web build is compressed (14.19, first load on a phone over 4G: the main
        # script goes from about 560 KB to about 170 KB). API responses are not: they
        # carry tokens next to text people typed, which compression could leak (BREACH).
        web = SinglePageApp(directory=web_dir, html=True)
        outer.mount("/", GZipMiddleware(web, minimum_size=1024), name="web")
    # The web pages' policy; /api responses already carry the API's own (stricter) one.
    outer.add_middleware(
        SecurityHeaders,
        hsts_seconds=get_settings().security_hsts_seconds,
        csp=web_csp(web_dir),
    )
    return outer


app = create_served_app(get_settings().web_dist_dir)
