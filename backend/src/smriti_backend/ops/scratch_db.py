"""Scratch databases under their own Postgres role (plan 3.11): `make db-scratch-setup`.

Throwaway databases (integration tests `<db>_test`, the summary bake-off
`<db>_bakeoff`, anything `*_scratch`) are created, migrated and dropped by the role
SCRATCH_POSTGRES_USER (default `smriti_scratch`), never by the main role:

- it may create databases (CREATEDB) but is not a superuser, so it can drop only the
  databases it owns;
- it cannot even connect to the development database (CONNECT revoked from PUBLIC
  there), so a script running as it can neither read nor change the dev database;
- new scratch databases are copies of `smriti_scratch_template`, which already has
  the extensions the migrations need (vector, pg_trgm; only a superuser may create
  them), so the migrations run unchanged as the scratch role.

Setup (once per machine, as the main role, idempotent): the password comes from
SCRATCH_POSTGRES_PASSWORD in .env, generated and added there if missing (never
printed). Local development only: the deployment has no scratch role.
"""

import os
import secrets
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import URL

from smriti_backend.ops.db_guard import SCRATCH_SUFFIXES, check_scratch, protected_databases

TEMPLATE = "smriti_scratch_template"
ROOT = Path(__file__).resolve().parents[4]


class ScratchSetupError(RuntimeError):
    pass


def _settings():  # noqa: ANN202 - Settings, read afresh
    from smriti_backend.settings import Settings

    return Settings()  # type: ignore[call-arg]


def _role_url(database: str, settings) -> URL:  # noqa: ANN001
    if (
        not settings.scratch_postgres_password
        or not settings.scratch_postgres_password.get_secret_value()
    ):
        raise ScratchSetupError(
            "SCRATCH_POSTGRES_PASSWORD is not set: run `make db-scratch-setup` once"
        )
    return URL.create(
        "postgresql+psycopg",
        username=settings.scratch_postgres_user,
        password=settings.scratch_postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=database,
    )


def scratch_url(name: str, settings=None) -> URL:  # noqa: ANN001
    """A URL for the scratch database `name` as the scratch role (refuses other names)."""
    return _role_url(check_scratch(name), settings or _settings())


def scratch_admin_url(settings=None) -> URL:  # noqa: ANN001
    """Where the scratch role connects to create and drop its own databases."""
    return _role_url("postgres", settings or _settings())


def _ensure_password(env_file: Path) -> str:
    current = os.environ.get("SCRATCH_POSTGRES_PASSWORD")
    if not current and env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line.strip().startswith("SCRATCH_POSTGRES_PASSWORD="):
                current = line.split("=", 1)[1].strip().strip("'\"")
    if current:
        return current
    password = secrets.token_urlsafe(24)
    with env_file.open("a", encoding="utf-8") as f:
        f.write(
            "\n# Scratch databases' own Postgres role (make db-scratch-setup, plan 3.11)\n"
            f"SCRATCH_POSTGRES_PASSWORD={password}\n"
        )
    print(f"db-scratch-setup: generated SCRATCH_POSTGRES_PASSWORD into {env_file.name}")
    return password


def _psql(settings, database: str, script: str) -> str:  # noqa: ANN001
    env = dict(os.environ)  # a copy for the child; os.environ is never changed
    env["PGPASSWORD"] = settings.postgres_password.get_secret_value()
    done = subprocess.run(
        ["psql", "-h", settings.postgres_host, "-p", str(settings.postgres_port),
         "-U", settings.postgres_user, "-d", database, "-v", "ON_ERROR_STOP=1", "-At"],
        input=script, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise ScratchSetupError(done.stderr.strip()[-800:])
    return done.stdout


def setup(env_file: Path = ROOT / ".env") -> None:
    settings = _settings()
    role = settings.scratch_postgres_user
    password = _ensure_password(env_file)
    if role == settings.postgres_user:
        raise ScratchSetupError("SCRATCH_POSTGRES_USER must differ from POSTGRES_USER")
    _psql(settings, "postgres", f"""
\\set pw '{password}'
SELECT format('CREATE ROLE %I LOGIN CREATEDB NOSUPERUSER NOCREATEROLE', '{role}')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') \\gexec
ALTER ROLE "{role}" WITH LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION PASSWORD :'pw';
SELECT format('CREATE DATABASE %I OWNER %I', '{TEMPLATE}', '{role}')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = '{TEMPLATE}') \\gexec
""")  # fmt: skip
    _psql(settings, TEMPLATE, "CREATE EXTENSION IF NOT EXISTS vector;\n"
                              "CREATE EXTENSION IF NOT EXISTS pg_trgm;\n")  # fmt: skip
    _psql(settings, "postgres", f'ALTER DATABASE "{TEMPLATE}" IS_TEMPLATE true;\n')
    # The development (and any protected) database: no connection for anyone else.
    existing = set(_psql(settings, "postgres", "SELECT datname FROM pg_database;\n").split())
    # "postgres" stays open: every role connects there to create its own databases.
    guarded = sorted(protected_databases() & existing - {"postgres", "template0", "template1"})
    for name in guarded:
        _psql(
            settings,
            "postgres",
            f'REVOKE CONNECT, TEMPORARY ON DATABASE "{name}" FROM PUBLIC;\n'
            f'REVOKE ALL ON DATABASE "{name}" FROM "{role}";\n',
        )
    # Scratch databases made earlier by the main role now belong to the scratch role.
    for name in sorted(existing):
        if name.endswith(SCRATCH_SUFFIXES) and name not in protected_databases():
            _psql(settings, "postgres", f'ALTER DATABASE "{name}" OWNER TO "{role}";\n')
    print(
        f"db-scratch-setup: role {role!r} ready; template {TEMPLATE!r} has vector and "
        f"pg_trgm; no connections to {guarded}"
    )


def main() -> int:
    try:
        setup()
    except ScratchSetupError as exc:
        print(f"db-scratch-setup FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
