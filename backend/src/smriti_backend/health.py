"""Connectivity checks for the services the backend depends on.

Each check returns None on success and raises on failure.
"""

from collections.abc import Callable

from sqlalchemy import text

from smriti_backend.db import get_engine
from smriti_backend.storage import get_storage

HealthCheck = Callable[[], None]

STORAGE_PROBE_KEY = ".health/probe"


def check_database() -> None:
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))


def check_storage() -> None:
    """Round-trip a small file through the storage interface."""
    storage = get_storage()
    storage.save(STORAGE_PROBE_KEY, b"ok", overwrite=True)
    with storage.open(STORAGE_PROBE_KEY) as f:
        if f.read() != b"ok":
            raise RuntimeError("storage probe read back wrong content")
    storage.delete(STORAGE_PROBE_KEY)


def default_checks() -> dict[str, HealthCheck]:
    return {"database": check_database, "storage": check_storage}
