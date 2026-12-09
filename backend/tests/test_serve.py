"""The deployed app: the API under /api, the web build at /, and index.html for the
single-page app's own routes (reload on /conversations/<id> must work)."""

from pathlib import Path

from fastapi.testclient import TestClient

from smriti_backend.serve import create_served_app


def web_build(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>smriti app</html>")
    (tmp_path / "assets" / "app.js").write_text("console.log('ok')")
    (tmp_path / "version.json").write_text('{"build": "b1"}')
    return tmp_path


def test_api_files_and_client_routes(tmp_path: Path) -> None:
    client = TestClient(create_served_app(web_build(tmp_path)))
    assert client.get("/assets/app.js").text == "console.log('ok')"
    assert "smriti app" in client.get("/").text
    for route in ("/conversations/123", "/admin/status", "/ask"):
        r = client.get(route)
        assert r.status_code == 200 and "smriti app" in r.text, route
    # The API keeps its own answers (no index.html for API paths).
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/no-such-endpoint").status_code == 404
    assert "smriti app" not in client.get("/api/no-such-endpoint").text


def test_without_a_web_build_only_the_api_is_served(tmp_path: Path) -> None:
    client = TestClient(create_served_app(tmp_path / "missing"))
    assert client.get("/").status_code == 404
    assert client.get("/api/auth/me").status_code == 401


def test_hashed_assets_are_cached_and_the_page_is_never_stored(tmp_path: Path) -> None:
    """After a deploy phones must load the new page: index.html (and every client
    route that returns it) is never stored (14.17), hashed assets are cached for a
    year, other files are revalidated."""
    client = TestClient(create_served_app(web_build(tmp_path)))
    assert client.get("/assets/app.js").headers["cache-control"] == (
        "public, max-age=31536000, immutable"
    )
    for route in ("/", "/index.html", "/conversations/123"):
        assert client.get(route).headers["cache-control"] == "no-store", route
    # A missing asset is not cached as if it were the page (it gets index.html, not stored).
    assert client.get("/assets/gone-123.js").headers["cache-control"] == "no-store"
    assert client.get("/version.json").headers["cache-control"] == "no-cache"


def test_about_names_the_web_build_the_server_serves(tmp_path: Path) -> None:
    """/about's web_build (14.17) comes from the build's version.json; an open app
    compares it with its own and offers a reload when they differ."""
    from smriti_backend.account.admin_view import web_build as served_build

    assert served_build(web_build(tmp_path)) == "b1"
    assert served_build(None) is None  # development: Vite serves the app
    (tmp_path / "version.json").write_text("not json")
    assert served_build(tmp_path) is None
    (tmp_path / "version.json").unlink()
    assert served_build(tmp_path) is None


def test_web_files_are_compressed_and_api_answers_are_not(tmp_path: Path) -> None:
    """14.19: the web build is gzip-compressed for phones on 4G; API answers are not
    (tokens next to text people typed: compression could leak them, BREACH)."""
    web = web_build(tmp_path)
    (web / "assets" / "big.js").write_text("const x = 1;\n" * 2000)
    client = TestClient(create_served_app(web))
    asset = client.get("/assets/big.js", headers={"Accept-Encoding": "gzip"})
    assert asset.headers["content-encoding"] == "gzip"
    assert asset.text == "const x = 1;\n" * 2000  # decoded by the client
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    api = client.get("/api/auth/providers", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in api.headers
