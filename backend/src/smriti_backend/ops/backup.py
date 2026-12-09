"""Backups (plan 17.2): a Postgres dump and a copy of Storage, restore-tested.

    run_backup(settings)      # dump + storage copy + restore test + prune; returns the record

Into BACKUP_DIR (a volume of its own in the deployment):

    db/smriti-<UTC time>.dump          pg_dump custom format (pg_restore can read it)
    storage/storage-<UTC time>.tar.gz  everything under STORAGE_DIR
    last.json                          the latest run: files, sizes, restore test, errors

Every dump is restored into a scratch database (`<db>_restore_test`), compared
with the live database (the same tables, the same row counts of the tables that
matter, the same migration), and the scratch database is dropped. Files older than
BACKUP_KEEP_DAYS are removed. Nothing here holds meeting text in logs: only names,
sizes and counts.
"""

import json
import logging
import os
import subprocess
import tarfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from smriti_backend.ops.db_guard import check_host, check_scratch
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

# Tables whose row counts must match after a restore (a quick, meaningful check).
CHECKED_TABLES = (
    "users",
    "conversations",
    "audio_tracks",
    "transcripts",
    "transcript_segments",
    "summaries",
    "action_points",
    "audit_log",
)


class BackupError(Exception):
    pass


@dataclass
class BackupRecord:
    started_at: str
    finished_at: str | None = None
    ok: bool = False
    dump: str | None = None
    dump_bytes: int | None = None
    storage_copy: str | None = None
    storage_bytes: int | None = None
    restore_test: dict[str, Any] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    error: str | None = None


def _pg_env(settings: Settings) -> dict[str, str]:
    return {
        **os.environ,
        "PGHOST": settings.postgres_host,
        "PGPORT": str(settings.postgres_port),
        "PGUSER": settings.postgres_user,
        "PGPASSWORD": settings.postgres_password.get_secret_value(),
    }


def _run(cmd: list[str], settings: Settings, timeout: int = 3600) -> str:
    done = subprocess.run(
        cmd, env=_pg_env(settings), capture_output=True, text=True, timeout=timeout, check=False
    )
    if done.returncode != 0:
        raise BackupError(f"{cmd[0]} failed ({done.returncode}): {done.stderr.strip()[:500]}")
    return done.stdout


def _psql(settings: Settings, database: str, sql: str) -> str:
    return _run(["psql", "-X", "-At", "-v", "ON_ERROR_STOP=1", "-d", database, "-c", sql], settings)


def _counts(settings: Settings, database: str) -> dict[str, Any]:
    tables = _psql(
        settings,
        database,
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'",
    ).strip()
    version = _psql(settings, database, "SELECT version_num FROM alembic_version").strip()
    rows = {
        t: int(_psql(settings, database, f"SELECT count(*) FROM {t}").strip())
        for t in CHECKED_TABLES
    }
    return {"tables": int(tables), "migration": version, "rows": rows}


def restore_test(
    settings: Settings, dump: Path, before: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Restore `dump` into a scratch database and compare it with the live one.
    `before`: the live counts taken just before the dump. The app keeps writing, so
    each restored count must lie between the live counts before and after."""
    scratch = f"{settings.postgres_db}_restore_test"
    started = time.monotonic()
    # Only through the guard (plan 3.11): the name is checked right before each statement.
    check_host(settings.postgres_host)
    _psql(settings, "postgres", f'DROP DATABASE IF EXISTS "{check_scratch(scratch)}"')
    _psql(settings, "postgres", f'CREATE DATABASE "{check_scratch(scratch)}"')
    try:
        _run(["pg_restore", "--no-owner", "--exit-on-error", "-d", scratch, str(dump)], settings)
        restored = _counts(settings, scratch)
    finally:
        _psql(settings, "postgres", f'DROP DATABASE IF EXISTS "{check_scratch(scratch)}"')
    after = _counts(settings, settings.postgres_db)
    before = before or after
    mismatches = {
        t: {"before": before["rows"][t], "restored": n, "after": after["rows"][t]}
        for t, n in restored["rows"].items()
        if not min(before["rows"][t], after["rows"][t])
        <= n
        <= max(before["rows"][t], after["rows"][t])
    }
    ok = (
        restored["tables"] == after["tables"]
        and restored["migration"] == after["migration"]
        and not mismatches
    )
    return {
        "ok": ok,
        "scratch_database": scratch,
        "seconds": round(time.monotonic() - started, 1),
        "restored": restored,
        "live": after,
        "mismatches": mismatches,
    }


def _prune(directory: Path, keep_days: int, now: datetime) -> list[str]:
    cutoff = now - timedelta(days=keep_days)
    removed = []
    for path in sorted(directory.glob("*")):
        if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime, UTC) < cutoff:
            path.unlink()
            removed.append(path.name)
    return removed


def run_backup(settings: Settings, now: datetime | None = None) -> BackupRecord:
    """One backup run. Always writes last.json, also when it fails."""
    if settings.backup_dir is None:
        raise BackupError("BACKUP_DIR is not set")
    now = now or datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    root = settings.backup_dir
    (root / "db").mkdir(parents=True, exist_ok=True)
    (root / "storage").mkdir(parents=True, exist_ok=True)
    record = BackupRecord(started_at=now.isoformat())
    try:
        dump = root / "db" / f"smriti-{stamp}.dump"
        before = _counts(settings, settings.postgres_db)
        _run(["pg_dump", "-Fc", "-d", settings.postgres_db, "-f", str(dump)], settings)
        record.dump, record.dump_bytes = dump.name, dump.stat().st_size

        archive = root / "storage" / f"storage-{stamp}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            if settings.storage_dir.exists():
                tar.add(settings.storage_dir, arcname="storage")
        record.storage_copy, record.storage_bytes = archive.name, archive.stat().st_size

        record.restore_test = restore_test(settings, dump, before)
        if not record.restore_test["ok"]:
            raise BackupError(f"restore test failed: {record.restore_test['mismatches']}")
        record.removed = _prune(root / "db", settings.backup_keep_days, now) + _prune(
            root / "storage", settings.backup_keep_days, now
        )
        record.ok = True
    except Exception as exc:
        record.error = f"{type(exc).__name__}: {exc}"[:800]
        logger.error("BACKUP FAILED: %s", record.error)
    record.finished_at = datetime.now(UTC).isoformat()
    (root / "last.json").write_text(json.dumps(asdict(record), indent=2))
    if record.ok:
        logger.info(
            "backup ok: %s (%d bytes), %s (%d bytes), restore test ok in %ss, removed %d old",
            record.dump,
            record.dump_bytes or 0,
            record.storage_copy,
            record.storage_bytes or 0,
            record.restore_test.get("seconds"),
            len(record.removed),
        )
    return record


def last_backup(settings: Settings) -> dict[str, Any] | None:
    """The latest run's record (for the status page), or None."""
    if settings.backup_dir is None:
        return None
    path = settings.backup_dir / "last.json"
    try:
        data: dict[str, Any] = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data
