"""Regression: the worker once crashed writing an audit entry because it never
imported the `users` model. Checked in a fresh interpreter, since the test
suite itself imports every model."""

import subprocess
import sys

CHECK = """
from sqlalchemy.orm import configure_mappers
from smriti_backend.db import Base, get_sessionmaker
import smriti_worker.stages  # noqa: F401
get_sessionmaker()
configure_mappers()
for table in Base.metadata.sorted_tables:  # raises if a foreign key's table is missing
    for fk in table.foreign_keys:
        fk.column
"""


def test_worker_process_registers_every_model() -> None:
    result = subprocess.run(
        [sys.executable, "-c", CHECK], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
