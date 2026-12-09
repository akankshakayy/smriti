"""Plan 17.7: baseline security headers and HSTS on every response, API and web."""

import base64
import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from smriti_backend.main import create_app
from smriti_backend.security_headers import inline_script_hashes, web_csp
from smriti_backend.serve import create_served_app

THEME = "\n  document.documentElement.dataset.theme = 'light';\n"
PAGE = (
    f"<html><head><script>{THEME}</script>"
    '<script type="module" src="/assets/app.js"></script></head><body>app</body></html>'
)
BASELINE = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "x-robots-tag": "noindex, nofollow",
}


def _web(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(PAGE)
    (tmp_path / "assets" / "app.js").write_text("console.log('ok')")
    return tmp_path


def _check(response) -> None:  # noqa: ANN001
    for name, value in BASELINE.items():
        assert response.headers[name] == value, name
    assert response.headers["strict-transport-security"].startswith("max-age=")
    assert "microphone=(self)" in response.headers["permissions-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_every_response_of_the_deployed_app_carries_them(tmp_path: Path) -> None:
    client = TestClient(create_served_app(_web(tmp_path)))
    for path in ("/", "/conversations/123", "/assets/app.js", "/api/health", "/api/auth/me"):
        _check(client.get(path))
    # Errors too (eko-deploy probes unknown paths).
    _check(client.get("/api/no-such-endpoint"))


def test_the_web_policy_allows_only_our_own_scripts_and_the_inline_theme(tmp_path: Path) -> None:
    client = TestClient(create_served_app(_web(tmp_path)))
    csp = client.get("/").headers["content-security-policy"]
    digest = base64.b64encode(hashlib.sha256(THEME.encode()).digest()).decode()
    assert f"script-src 'self' 'wasm-unsafe-eval' 'sha256-{digest}'" in csp
    script_src = csp.split("script-src")[1].split(";")[0]
    # WebAssembly for the HEIC photo converter (14.16), never JS eval or inline scripts.
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src
    assert "worker-src 'self' blob:" in csp
    assert "connect-src 'self'" in csp and "media-src 'self' blob:" in csp
    # API answers keep the API's own, stricter policy.
    api_csp = client.get("/api/health").headers["content-security-policy"]
    assert api_csp.startswith("default-src 'none'")


def test_inline_script_hashes_skip_external_and_empty_scripts() -> None:
    assert inline_script_hashes('<script src="/a.js"></script><script> </script>') == []
    assert len(inline_script_hashes(PAGE)) == 1
    assert "script-src 'self' 'wasm-unsafe-eval';" in web_csp(None)


def test_hsts_can_be_switched_off(monkeypatch) -> None:  # noqa: ANN001
    from smriti_backend.settings import get_settings

    monkeypatch.setenv("SECURITY_HSTS_SECONDS", "0")
    get_settings.cache_clear()
    try:
        response = TestClient(create_app()).get("/health")
        assert "strict-transport-security" not in response.headers
        assert response.headers["x-frame-options"] == "DENY"
    finally:
        get_settings.cache_clear()


def test_the_api_docs_page_still_loads_swagger(tmp_path: Path) -> None:
    response = TestClient(create_app()).get("/docs")
    assert response.status_code == 200
    assert "content-security-policy" not in response.headers
    assert response.headers["x-content-type-options"] == "nosniff"
