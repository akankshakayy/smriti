from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.orm import Session, sessionmaker

import smriti_backend.models  # noqa: F401  (registers all models on Base.metadata)
from smriti_backend.db import Base
from smriti_backend.settings import get_settings


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    """A throwaway database next to the dev one, so tests never touch dev data."""
    settings = get_settings()
    name = f"{settings.postgres_db}_test"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))

    engine = create_engine(make_url(settings.database_url).set(database=name))
    Base.metadata.create_all(engine)
    yield engine

    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def sessions(test_engine: Engine) -> Iterator[sessionmaker[Session]]:
    with test_engine.begin() as conn:
        conn.execute(text("TRUNCATE jobs"))
    yield sessionmaker(test_engine, expire_on_commit=False)
