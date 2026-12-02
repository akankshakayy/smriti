"""Shared test setup. `test_engine` and `sessions` give integration tests in any
package (backend, worker) a throwaway database built by the real migrations."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.orm import Session, sessionmaker

import smriti_backend.models  # noqa: F401  (registers all models on Base.metadata)
from smriti_backend.db import Base
from smriti_backend.settings import get_settings

# Tests sign people in with passwords whatever the local .env says about Google
# sign-in; tests of the switch set it explicitly.
os.environ.setdefault("PASSWORD_LOGIN_ENABLED", "true")

ALEMBIC_INI = Path(__file__).resolve().parent / "backend" / "alembic.ini"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--integration",
        action="store_true",
        default=False,
        help="run integration tests against live Postgres (make up first)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--integration"):
        return
    skip = pytest.mark.skip(reason="needs --integration")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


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
        # The operator organization the migration creates ("Eko", plan 22.1).
        conn.execute(
            text(
                "INSERT INTO organizations (id, slug, name, is_operator) "
                "VALUES (gen_random_uuid(), 'eko', 'Eko', true)"
            )
        )
    yield sessionmaker(test_engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _no_real_embedding_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never call the embedding server (it is real when the tunnel is up)."""
    from smriti_backend.llm.client import OpenAICompatibleEmbeddings

    def refuse(self: object, texts: list[str]) -> object:
        raise RuntimeError("a test called the real embedding endpoint; use a fake gateway")

    monkeypatch.setattr(OpenAICompatibleEmbeddings, "embed", refuse)


@pytest.fixture(autouse=True)
def _on_premises_providers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test starts on premises, whatever a developer's .env selects (e.g.
    LLM_PROVIDER=claude_cli for local trials): environment variables win over .env.
    Tests about the cloud providers set them explicitly (monkeypatch, model_copy)."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("ASR_PROVIDER", "faster_whisper")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "openai_compatible")
    monkeypatch.setenv("CLOUD_ALLOWED_RECORDINGS", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
