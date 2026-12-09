"""Plan 3.11: no script can drop, recreate or empty anything but a scratch database,
and code never changes the environment after settings are read."""

import ast
from pathlib import Path
from unittest import mock

import pytest

from smriti_backend.ops import db_guard
from smriti_backend.ops.db_guard import UnsafeDatabaseError, check_host, check_scratch
from smriti_backend.ops.dev_backup import prune
from smriti_backend.settings import SettingsAlreadyReadError, get_settings, set_env_before_settings

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "name",
    ["smriti", "postgres", "template0", "template1", "smriti_dev", "", "x; DROP", "Smriti_test"],
)
def test_refuses_anything_but_a_scratch_name(name: str) -> None:
    with pytest.raises(UnsafeDatabaseError):
        check_scratch(name)


@pytest.mark.parametrize(
    "name", ["smriti_test", "smriti_bakeoff", "x_scratch", "smriti_restore_test"]
)
def test_allows_scratch_names(name: str) -> None:
    assert check_scratch(name) == name


def test_refuses_the_configured_database_even_with_a_scratch_suffix() -> None:
    with (
        mock.patch.dict("os.environ", {"POSTGRES_DB": "team_test"}),
        pytest.raises(UnsafeDatabaseError, match="configured"),
    ):
        check_scratch("team_test")


def test_refuses_protected_databases_from_the_environment() -> None:
    with mock.patch.dict("os.environ", {"PROTECTED_DATABASES": "prod_scratch, other_test"}):
        for name in ("prod_scratch", "other_test"):
            with pytest.raises(UnsafeDatabaseError):
                check_scratch(name)


def test_reads_the_target_afresh_not_from_cached_settings() -> None:
    """The 07-Dec failure: settings cached before the environment changed."""
    get_settings()  # cached
    with (
        mock.patch.dict("os.environ", {"POSTGRES_DB": "smriti_bakeoff"}),
        pytest.raises(UnsafeDatabaseError),
    ):
        check_scratch("smriti_bakeoff")


def test_refuses_a_remote_postgres_from_a_laptop() -> None:
    with mock.patch.object(db_guard, "in_deployment", return_value=False):
        for host in ("indev.eko.in", "10.0.0.5", "postgres"):
            with pytest.raises(UnsafeDatabaseError, match="this machine"):
                check_host(host)
        check_host("localhost")
        check_host("127.0.0.1")


def test_drop_refuses_smriti_before_any_statement() -> None:
    conn = mock.MagicMock()
    conn.engine.url.host = "localhost"
    with pytest.raises(UnsafeDatabaseError):
        db_guard.drop_database(conn, "smriti")
    conn.execute.assert_not_called()


def test_recreate_refuses_smriti_before_backing_up_or_connecting() -> None:
    with (
        mock.patch.object(db_guard, "create_engine") as engine,
        pytest.raises(UnsafeDatabaseError),
    ):
        db_guard.recreate_database("postgresql+psycopg://u:p@localhost/postgres", "smriti")
    engine.assert_not_called()


def test_truncate_checks_the_database_actually_connected_to() -> None:
    conn = mock.MagicMock()
    conn.engine.url.host = "localhost"
    conn.execute.return_value.scalar_one.return_value = "smriti"
    with pytest.raises(UnsafeDatabaseError):
        db_guard.truncate_tables(conn, ["users"])
    assert conn.execute.call_count == 1  # only SELECT current_database()


def test_backups_keep_the_newest_seven(tmp_path: Path) -> None:
    for day in range(1, 11):
        (tmp_path / f"smriti-202612{day:02d}T000000Z.dump").write_bytes(b"x")
    (tmp_path / "other-20261201T000000Z.dump").write_bytes(b"x")
    removed = prune(tmp_path, "smriti", 7)
    assert [p.name[7:15] for p in removed] == ["20261201", "20261202", "20261203"]
    assert len(list(tmp_path.glob("smriti-*.dump"))) == 7
    assert (tmp_path / "other-20261201T000000Z.dump").exists()


def test_environment_cannot_change_after_settings_are_read() -> None:
    get_settings()
    with pytest.raises(SettingsAlreadyReadError):
        set_env_before_settings("POSTGRES_DB", "smriti_bakeoff")


# --- lint: nothing writes os.environ or drops a database outside the guard ---------

SOURCES = ["backend/src", "worker/src", "eval/src", "indexer", "scripts", "conftest.py"]
# The one helper allowed to write the environment, and conftest's import-time default
# (set before any settings are read).
ENV_WRITERS = {"backend/src/smriti_backend/settings.py", "conftest.py"}
DESTRUCTIVE_SQL = ("DROP DATABASE", "TRUNCATE ", "CREATE DATABASE")
SQL_ALLOWED = {
    "backend/src/smriti_backend/ops/db_guard.py",  # the guard itself
    "backend/src/smriti_backend/ops/backup.py",  # restore test, each name via check_scratch
    "backend/src/smriti_backend/ops/scratch_db.py",  # creates the template (setup)
}


def _python_files() -> list[Path]:
    files: list[Path] = []
    for source in SOURCES:
        path = ROOT / source
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files += [p for p in path.rglob("*.py") if ".venv" not in p.parts]
    return files


def _is_os_environ(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


def _environ_writes(tree: ast.AST) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        targets: list[ast.AST] = []
        if isinstance(node, ast.Assign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if isinstance(node, ast.Delete):
            targets = node.targets
        if any(isinstance(t, ast.Subscript) and _is_os_environ(t.value) for t in targets):
            lines.append(node.lineno)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            func = node.func
            mutating = {"update", "setdefault", "pop", "clear", "popitem", "__setitem__"}
            if func.attr in mutating and _is_os_environ(func.value):
                lines.append(node.lineno)
            is_os = isinstance(func.value, ast.Name) and func.value.id == "os"
            if func.attr in {"putenv", "unsetenv"} and is_os:
                lines.append(node.lineno)
    return lines


def test_no_code_writes_os_environ() -> None:
    offenders = []
    for path in _python_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in ENV_WRITERS:
            continue
        for line in _environ_writes(ast.parse(path.read_text(encoding="utf-8"))):
            offenders.append(f"{rel}:{line}")
    assert not offenders, (
        "os.environ is written outside settings.set_env_before_settings; build a "
        f"Settings(...) instead (plan 3.11): {offenders}"
    )


def test_destructive_sql_only_through_the_guard() -> None:
    offenders = []
    for path in _python_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in SQL_ALLOWED or "/migrations/" in rel:
            continue
        text = path.read_text(encoding="utf-8")  # SQL keywords are written in capitals
        offenders += [f"{rel}: {sql.strip()}" for sql in DESTRUCTIVE_SQL if sql in text]
    assert not offenders, f"use smriti_backend.ops.db_guard instead (plan 3.11): {offenders}"


def test_the_lint_catches_a_write() -> None:
    tree = ast.parse(
        "import os\nos.environ['A'] = 'b'\nos.environ.update(A='b')\nos.putenv('A', 'b')\n"
    )
    assert _environ_writes(tree) == [2, 3, 4]


def test_production_postgres_is_not_reachable_from_outside() -> None:
    """The deployed database is a sidecar on the project's private network: no port is
    published, so no laptop script can reach it (and check_host refuses remote hosts)."""
    import tomllib

    config = tomllib.loads((ROOT / "eko-deploy.toml").read_text(encoding="utf-8"))
    postgres = [s for s in config["service"] if s["name"] == "postgres"]
    assert postgres and not {"ports", "publish", "expose"} & set(postgres[0])
    assert "SMRITI_IN_CONTAINER=1" in (ROOT / "deploy" / "Dockerfile").read_text()
