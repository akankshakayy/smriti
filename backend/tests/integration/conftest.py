import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.api.deps import get_session_factory
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.main import create_app

PASSWORD = "correct horse battery staple"


@pytest.fixture
def client(sessions: sessionmaker[Session]) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: sessions
    with TestClient(app) as test_client:
        yield test_client


@dataclass(frozen=True)
class Actor:
    id: uuid.UUID
    username: str
    headers: dict[str, str]
    refresh_token: str


MakeActor = Callable[..., Actor]


@pytest.fixture
def make_actor(client: TestClient, sessions: sessionmaker[Session]) -> MakeActor:
    """Create a user and log them in through the API."""

    def make(username: str, role: Role = Role.MEMBER) -> Actor:
        with sessions.begin() as session:
            user = create_local_user(session, username=username, password=PASSWORD, role=role)
        response = client.post("/auth/login", json={"username": username, "password": PASSWORD})
        assert response.status_code == 200, response.text
        tokens = response.json()
        return Actor(
            id=user.id,
            username=username,
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
            refresh_token=tokens["refresh_token"],
        )

    return make
