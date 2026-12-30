"""Baseline security response headers (plan 17.7), on every response the app sends.

- Strict-Transport-Security (SECURITY_HSTS_SECONDS; 0 = off). Browsers ignore it on
  plain HTTP, so development is unaffected; behind nginx's TLS it pins HTTPS.
- X-Content-Type-Options: nosniff; X-Frame-Options: DENY (and CSP frame-ancestors);
  Referrer-Policy: no-referrer (no URL, e.g. a meeting id, leaks to another site).
- X-Robots-Tag: noindex, nofollow (14.18: an internal tool; search engines keep it
  out even of a robots.txt that sits below the domain root, as /smriti/robots.txt does).
- Permissions-Policy: the microphone for this origin only (the browser recorder and
  voice enrollment) and keeping the screen on while recording (12.10); camera,
  location and the rest off.
- Content-Security-Policy: only our own scripts, styles, fonts and API. The web
  build's one inline script (the theme set before the first paint) is allowed by its
  SHA-256 hash, read from the served index.html at startup, so a rebuild that
  changes it needs no code change. API responses (JSON) get "default-src 'none'".

A header a route already set is left as it is. The API's interactive docs (/docs,
/redoc: FastAPI loads Swagger UI from a CDN) get no CSP.
"""

import base64
import hashlib
import re
from pathlib import Path

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
PERMISSIONS = (
    "microphone=(self), screen-wake-lock=(self), camera=(), geolocation=(), payment=(), usb=(), "
    "display-capture=(), interest-cohort=()"
)
DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc")
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


def inline_script_hashes(index_html: str) -> list[str]:
    """CSP sources ('sha256-…') for every inline <script> in the page."""
    return [
        "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
        for body in INLINE_SCRIPT.findall(index_html)
        if body.strip()
    ]


def web_csp(web_dir: Path | None) -> str:
    """The policy for the web app's pages and files."""
    hashes: list[str] = []
    index = web_dir / "index.html" if web_dir else None
    if index is not None and index.is_file():
        hashes = inline_script_hashes(index.read_text(encoding="utf-8"))
    return "; ".join(
        [
            "default-src 'self'",
            # 'wasm-unsafe-eval': WebAssembly only (never JS eval), for the HEIC photo
            # converter (heic-to, loaded only when someone picks a HEIC photo, 14.16).
            "script-src " + " ".join(["'self'", "'wasm-unsafe-eval'", *hashes]),
            # The converter decodes in a worker it starts from a blob: URL.
            "worker-src 'self' blob:",
            # React sets style attributes (inline styles); no inline <style> needed.
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob:",
            "media-src 'self' blob:",
            "font-src 'self' data:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


def baseline(hsts_seconds: int, csp: str) -> list[tuple[str, str]]:
    headers = [
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("referrer-policy", "no-referrer"),
        ("x-robots-tag", "noindex, nofollow"),
        ("permissions-policy", PERMISSIONS),
        ("cross-origin-opener-policy", "same-origin"),
        ("content-security-policy", csp),
    ]
    if hsts_seconds > 0:
        headers.append(("strict-transport-security", f"max-age={hsts_seconds}"))
    return headers


class SecurityHeaders:
    """Pure ASGI middleware (streaming responses pass through untouched)."""

    def __init__(self, app: ASGIApp, hsts_seconds: int, csp: str = API_CSP) -> None:
        self.app = app
        self.headers = baseline(hsts_seconds, csp)
        self.without_csp = [h for h in self.headers if h[0] != "content-security-policy"]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        wanted = self.without_csp if scope["path"].endswith(DOCS_PATHS) else self.headers

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in wanted:
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)
