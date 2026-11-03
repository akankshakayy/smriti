from enum import StrEnum
from functools import lru_cache

from sqlalchemy import Engine, Enum, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from smriti_backend.settings import get_settings

CONNECT_TIMEOUT_SECONDS = 5


class Base(DeclarativeBase):
    pass


def str_enum(enum: type[StrEnum], name: str, length: int = 16) -> Enum:
    """VARCHAR + CHECK constraint storing the enum's values (not names)."""
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=length,
        values_callable=lambda e: [m.value for m in e],
    )


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    # Every process that uses the ORM (API, worker, CLI) needs all models
    # registered, or foreign keys to unimported tables cannot be resolved.
    import smriti_backend.models  # noqa: F401

    return sessionmaker(get_engine(), expire_on_commit=False)
