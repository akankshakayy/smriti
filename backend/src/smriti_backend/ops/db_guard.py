"""The one way to drop, recreate or empty a database (plan 3.11).

On 07-Dec a script dropped the local development database because it trusted a
database name from settings cached before it changed the environment. Every DROP,
CREATE (re-create), TRUNCATE of a database goes through this module, which:

- re-reads the target name right before the statement (for TRUNCATE: the database
  the connection is actually on, `current_database()`);
- refuses unless the name ends in a scratch suffix (SCRATCH_SUFFIXES) and is not a
  protected database: the configured one (POSTGRES_DB, read afresh from the
  environment and .env, never from the settings cache), every name listed in
  PROTECTED_DATABASES, "smriti", "postgres" and the templates;
- refuses on a machine outside the deployment unless Postgres is on this machine
  (loopback), so a laptop script can never act on a remote database;
- before a destructive script touches anything, dumps the development database
  (`ops.dev_backup`; tests and the server's restore test opt out).

Tests prove "smriti" is refused (backend/tests/test_db_guard.py).
"""

import os
import re
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import URL

SCRATCH_SUFFIXES = ("_scratch", "_bakeoff", "_test", "_restore_test")
ALWAYS_PROTECTED = frozenset({"smriti", "postgres", "template0", "template1"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class UnsafeDatabaseError(RuntimeError):
    """A destructive statement aimed at a database that is not a scratch database."""


def _dotenv_value(key: str, path: Path = Path(".env")) -> str | None:
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{key}="):
            return stripped.split("=", 1)[1].strip().strip("'\"")
    return None


def protected_databases() -> frozenset[str]:
    """Read afresh every time (never cached): what must never be dropped or emptied."""
    names = set(ALWAYS_PROTECTED)
    for value in (os.environ.get("POSTGRES_DB"), _dotenv_value("POSTGRES_DB")):
        if value:
            names.add(value)
    for source in (os.environ.get("PROTECTED_DATABASES"), _dotenv_value("PROTECTED_DATABASES")):
        names.update(n.strip() for n in (source or "").split(",") if n.strip())
    return frozenset(names)


def in_deployment() -> bool:
    """Inside the deployed container (the nightly restore test runs there)."""
    return Path("/.dockerenv").exists() or os.environ.get("SMRITI_IN_CONTAINER") == "1"


def check_host(host: str | None) -> None:
    if in_deployment():
        return
    if (host or "localhost") not in LOCAL_HOSTS:
        raise UnsafeDatabaseError(
            f"refusing a destructive statement on Postgres at {host!r}: from this machine "
            "only a database on this machine (localhost) may be dropped or emptied"
        )


def check_scratch(name: str) -> str:
    """`name` if it may be dropped, recreated or emptied; else UnsafeDatabaseError."""
    if not _NAME.match(name or ""):
        raise UnsafeDatabaseError(f"refusing database {name!r}: not a plain database name")
    if name in protected_databases():
        raise UnsafeDatabaseError(
            f"refusing database {name!r}: it is the configured development or production "
            "database (or protected)"
        )
    if not name.endswith(SCRATCH_SUFFIXES):
        raise UnsafeDatabaseError(
            f"refusing database {name!r}: only scratch databases ending in "
            f"{', '.join(SCRATCH_SUFFIXES)} may be dropped, recreated or emptied"
        )
    return name


def drop_database(conn: Connection, name: str) -> None:
    """DROP DATABASE on an AUTOCOMMIT connection to another database (e.g. postgres)."""
    check_host(conn.engine.url.host)
    check_scratch(name)  # right before the statement
    conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def create_database(conn: Connection, name: str, template: str | None = None) -> None:
    check_host(conn.engine.url.host)
    check_scratch(name)
    clause = f' TEMPLATE "{template}"' if template else ""
    conn.execute(text(f'CREATE DATABASE "{name}"{clause}'))


def recreate_database(
    admin_url: URL | str,
    name: str,
    *,
    template: str | None = None,
    backup: bool = True,
) -> None:
    """Drop and create the scratch database `name`, connecting with `admin_url` (any
    database the role may connect to). `backup`: dump the development database first
    (every destructive script; tests and the server's restore test pass False)."""
    check_scratch(name)
    if backup:
        from smriti_backend.ops.dev_backup import backup_dev_database

        backup_dev_database()
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            drop_database(conn, name)
            create_database(conn, name, template)
    finally:
        engine.dispose()


def truncate_tables(conn: Connection, tables: Iterable[str]) -> None:
    """TRUNCATE … CASCADE, only on a scratch database: the one this connection is on."""
    check_host(conn.engine.url.host)
    current = conn.execute(text("SELECT current_database()")).scalar_one()
    check_scratch(str(current))  # the database actually connected to, right before
    names = ", ".join(f'"{t}"' for t in tables)
    if names:
        conn.execute(text(f"TRUNCATE {names} CASCADE"))
