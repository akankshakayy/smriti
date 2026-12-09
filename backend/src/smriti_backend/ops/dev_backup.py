"""Dumps of the local development database (plan 3.11): `make db-backup`.

    python -m smriti_backend.ops.dev_backup            # dump now
    python -m smriti_backend.ops.dev_backup --if-pending   # only if a migration is pending

Run automatically before every migration (`make migrate`, `make dev` when a migration
is pending) and before every destructive script (`ops.db_guard.recreate_database`).
Each dump is `backups/dev-db/<database>-<UTC time>.dump` (pg_dump custom format,
checked with `pg_restore --list`); the newest DEV_BACKUP_KEEP (7) are kept. The folder
is git-ignored: dumps hold meeting data and never leave this machine.

Restore one into the development database (after stopping the app):

    pg_restore --clean --if-exists --no-owner -h 127.0.0.1 -p <POSTGRES_PORT> \\
        -U <POSTGRES_USER> -d <POSTGRES_DB> backups/dev-db/<file>.dump

Never on the server: the deployment has its own nightly backup (`ops.backup`).
"""

import argparse
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BACKUP_DIR = ROOT / "backups" / "dev-db"
KEEP = int(os.environ.get("DEV_BACKUP_KEEP", "7"))


class DevBackupError(RuntimeError):
    pass


def _settings():  # noqa: ANN202 - Settings, read afresh (never the cached ones)
    from smriti_backend.settings import Settings

    return Settings()  # type: ignore[call-arg]


def _env(settings) -> dict[str, str]:  # noqa: ANN001
    env = dict(os.environ)  # a copy for the child process; os.environ is never changed
    env["PGPASSWORD"] = settings.postgres_password.get_secret_value()
    return env


def _connection_args(settings) -> list[str]:  # noqa: ANN001
    return ["-h", settings.postgres_host, "-p", str(settings.postgres_port),
            "-U", settings.postgres_user]  # fmt: skip


def _exists(settings) -> bool:  # noqa: ANN001
    done = subprocess.run(
        ["psql", *_connection_args(settings), "-d", "postgres", "-Atc",
         f"SELECT 1 FROM pg_database WHERE datname = '{settings.postgres_db}'"],
        env=_env(settings), capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise DevBackupError(f"cannot reach the development Postgres: {done.stderr.strip()}")
    return done.stdout.strip() == "1"


def backup_dev_database(directory: Path = BACKUP_DIR, keep: int = KEEP) -> Path | None:
    """Dump the configured development database; None if it does not exist yet."""
    settings = _settings()
    if not _exists(settings):
        print(f"db-backup: no database {settings.postgres_db!r} yet, nothing to dump")
        return None
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = directory / f"{settings.postgres_db}-{stamp}.dump"
    partial = target.with_suffix(".dump.part")
    done = subprocess.run(
        ["pg_dump", *_connection_args(settings), "-Fc", "-f", str(partial),
         settings.postgres_db],
        env=_env(settings), capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        partial.unlink(missing_ok=True)
        raise DevBackupError(f"pg_dump failed: {done.stderr.strip()[-500:]}")
    listed = subprocess.run(
        ["pg_restore", "--list", str(partial)], capture_output=True, text=True, check=False
    )
    if listed.returncode != 0 or "TABLE DATA" not in listed.stdout:
        partial.unlink(missing_ok=True)
        raise DevBackupError("the dump could not be read back (pg_restore --list)")
    partial.rename(target)
    os.chmod(target, 0o600)
    prune(directory, settings.postgres_db, keep)
    print(f"db-backup: {target.relative_to(ROOT)} ({target.stat().st_size // 1024} KB)")
    return target


def prune(directory: Path, database: str, keep: int) -> list[Path]:
    """Delete all but the newest `keep` dumps of `database` (by name: time-stamped)."""
    dumps = sorted(directory.glob(f"{database}-*.dump"))
    old = dumps[:-keep] if keep > 0 else dumps
    for path in old:
        path.unlink()
    return old


def migration_pending() -> bool:
    """Whether `alembic upgrade head` would change the development database."""
    current = subprocess.run(
        ["alembic", "-c", str(ROOT / "backend" / "alembic.ini"), "current"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )  # fmt: skip
    heads = subprocess.run(
        ["alembic", "-c", str(ROOT / "backend" / "alembic.ini"), "heads"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )  # fmt: skip
    head = heads.stdout.split()[0] if heads.stdout.split() else ""
    return not head or head not in current.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--if-pending", action="store_true", help="only if a migration is pending")
    args = parser.parse_args(argv)
    if args.if_pending and not migration_pending():
        return 0
    try:
        backup_dev_database()
    except DevBackupError as exc:
        print(f"db-backup FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
