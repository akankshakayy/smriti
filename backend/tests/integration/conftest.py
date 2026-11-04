import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.api.deps import get_session_factory
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.llm.embeddings import EmbeddingGateway, get_embedding_gateway
from smriti_backend.llm.gateway import PostgresSnapshotStore
from smriti_backend.llm.testing import HashingEmbeddingClient
from smriti_backend.main import create_app
from smriti_backend.search.indexer import index_conversation
from smriti_backend.settings import get_settings

PASSWORD = "correct horse battery staple"


def fake_embeddings(sessions: sessionmaker[Session]) -> EmbeddingGateway:
    """Deterministic embeddings (no network), recorded as snapshots like real ones."""
    return EmbeddingGateway(HashingEmbeddingClient(), PostgresSnapshotStore(sessions))


def index(sessions: sessionmaker[Session], conversation_id: object) -> int | None:
    """Build a meeting's search chunks the way the worker's index stage does."""
    return index_conversation(
        uuid.UUID(str(conversation_id)), sessions, fake_embeddings(sessions), get_settings()
    )


@pytest.fixture
def client(sessions: sessionmaker[Session]) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: sessions
    app.dependency_overrides[get_embedding_gateway] = lambda: fake_embeddings(sessions)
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
