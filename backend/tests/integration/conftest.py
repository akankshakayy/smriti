import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.orm import Session, sessionmaker

import smriti_backend.models  # noqa: F401  (registers all models on Base.metadata)
from smriti_backend.api.deps import get_session_factory
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.db import Base
from smriti_backend.main import create_app
from smriti_backend.settings import get_settings

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
PASSWORD = "correct horse battery staple"


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    """A throwaway database next to the dev one, built by the real migrations."""
    settings = get_settings()
    name = f"{settings.postgres_db}_test"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))

    engine = create_engine(make_url(settings.database_url).set(database=name))
    config = Config(str(ALEMBIC_INI))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    yield engine

    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def sessions(test_engine: Engine) -> Iterator[sessionmaker[Session]]:
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with test_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    yield sessionmaker(test_engine, expire_on_commit=False)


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
