import pytest
from fastapi.testclient import TestClient

from smriti_backend.main import create_app

pytestmark = pytest.mark.integration


def test_health_ok_against_live_services() -> None:
    response = TestClient(create_app()).get("/health")

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == "ok"
