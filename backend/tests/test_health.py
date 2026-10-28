from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from smriti_backend import health
from smriti_backend.health import HealthCheck, check_storage, default_checks
from smriti_backend.main import create_app
from smriti_backend.storage import LocalFileStorage


def ok() -> None:
    return None


def fail() -> None:
    raise ConnectionError("connection refused")


@pytest.fixture
def app() -> Iterator[FastAPI]:
    app = create_app()
    yield app
    app.dependency_overrides.clear()


def use_checks(app: FastAPI, checks: dict[str, HealthCheck]) -> None:
    app.dependency_overrides[default_checks] = lambda: checks


def test_health_ok_when_all_dependencies_up(app: FastAPI) -> None:
    use_checks(app, {"database": ok, "storage": ok})

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {
            "database": {"status": "ok", "error": None},
            "storage": {"status": "ok", "error": None},
        },
    }


def test_health_503_when_a_dependency_is_down(app: FastAPI) -> None:
    use_checks(app, {"database": fail, "storage": ok})

    response = TestClient(app).get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["database"] == {"status": "error", "error": "ConnectionError"}
    assert body["checks"]["storage"]["status"] == "ok"


def test_health_does_not_leak_error_details(app: FastAPI) -> None:
    use_checks(app, {"database": fail})

    response = TestClient(app).get("/health")

    assert "connection refused" not in response.text


def test_default_checks_cover_all_dependencies() -> None:
    assert set(default_checks()) == {"database", "storage"}


def test_storage_check_round_trips_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalFileStorage(tmp_path)
    monkeypatch.setattr(health, "get_storage", lambda: storage)

    check_storage()

    assert not storage.exists(health.STORAGE_PROBE_KEY)
