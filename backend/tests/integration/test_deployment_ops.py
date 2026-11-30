"""Deployment operations (plans 17.1-17.3): keyword-only search without embeddings,
the first admin from a write-only secret, the nightly backup with its restore test,
and the admins' status page. Synthetic data only."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cli
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import Role, User
from smriti_backend.ops.backup import last_backup, run_backup
from smriti_backend.search.indexer import index_conversation
from smriti_backend.search.models import SearchChunk
from smriti_backend.search.service import Filters, Mode, search
from smriti_backend.settings import Settings, get_settings

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


def test_without_embeddings_chunks_are_indexed_and_found_by_keyword(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    cid = meeting(sessions, alice, "Launch", 20, [("Speaker 1", "The launch moves to March")])
    assert index_conversation(cid, sessions, None, get_settings()) == 1
    with sessions() as db:
        [chunk] = db.scalars(select(SearchChunk).where(SearchChunk.conversation_id == cid)).all()
        assert chunk.embedding is None and chunk.embedding_model is None
        user = db.get(User, alice.id)
        found = search(db, user, "launch", filters=Filters(), embeddings=None)  # type: ignore[arg-type]
    assert found.mode == Mode.KEYWORD
    assert found.note == "keyword search only (no embedding model configured)"
    assert [h.chunk.conversation_id for h in found.hits] == [cid]


def test_the_first_admin_comes_from_the_secret_once(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, test_engine: Engine
) -> None:
    monkeypatch.setattr(cli, "get_sessionmaker", lambda: sessions)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USERNAME", "akanksha")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "a long synthetic passphrase 42")
    get_settings.cache_clear()
    try:
        assert cli.bootstrap_admin() == 0
        with sessions() as db:
            admin = db.scalar(select(User).where(User.username == "akanksha"))
            assert admin is not None and admin.role == Role.ADMIN
            first_hash = admin.password_hash
        # Run again with another password: the existing account is never changed.
        monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "another synthetic passphrase 7")
        get_settings.cache_clear()
        assert cli.bootstrap_admin() == 0
        with sessions() as db:
            again = db.scalar(select(User).where(User.username == "akanksha"))
            assert again is not None and again.password_hash == first_hash
    finally:
        get_settings.cache_clear()


def test_nothing_happens_without_the_secret(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_sessionmaker", lambda: sessions)
    monkeypatch.delenv("ADMIN_BOOTSTRAP_PASSWORD", raising=False)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USERNAME", "akanksha")
    get_settings.cache_clear()
    try:
        assert cli.bootstrap_admin() == 0
        with sessions() as db:
            assert db.scalars(select(User)).all() == []
    finally:
        get_settings.cache_clear()


def _bootstrap_with_email(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, email: str
) -> int:
    monkeypatch.setattr(cli, "get_sessionmaker", lambda: sessions)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USERNAME", "akanksha")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "a long synthetic passphrase 42")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_EMAIL", email)
    get_settings.cache_clear()
    try:
        assert cli.bootstrap_admin() == 0
        return cli.bootstrap_admin_email()
    finally:
        get_settings.cache_clear()


def _email_audits(sessions: sessionmaker[Session]) -> list[AuditLog]:
    with sessions() as db:
        return [
            a
            for a in db.scalars(select(AuditLog).where(AuditLog.resource_type == "user"))
            if "email" in a.details
        ]


def test_the_bootstrap_admin_gets_its_email_once_and_audited(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _bootstrap_with_email(sessions, monkeypatch, "  Admin.Person@Example.test ") == 0
    with sessions() as db:
        admin = db.scalar(select(User).where(User.username == "akanksha"))
        assert admin is not None and admin.email == "admin.person@example.test"
    (audit,) = _email_audits(sessions)
    assert audit.action == AuditAction.EDIT and audit.actor_user_id is None
    assert audit.details["email"] == {"from": None, "to": "set"}
    assert "example.test" not in json.dumps(audit.details)  # never the address
    # Again (every start): nothing changes, nothing new audited.
    assert _bootstrap_with_email(sessions, monkeypatch, "admin.person@example.test") == 0
    assert len(_email_audits(sessions)) == 1
    # A different e-mail never overwrites the one set.
    assert _bootstrap_with_email(sessions, monkeypatch, "other@example.test") == 1
    with sessions() as db:
        admin = db.scalar(select(User).where(User.username == "akanksha"))
        assert admin is not None and admin.email == "admin.person@example.test"


def test_a_duplicate_account_blocks_it_and_is_reported(
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    make_actor: MakeActor,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dup = make_actor("admin.person", Role.ADMIN)
    with sessions() as db:
        row = db.get(User, dup.id)
        assert row is not None
        row.email = "Admin.Person@example.test"
        db.commit()
    assert _bootstrap_with_email(sessions, monkeypatch, "admin.person@example.test") == 1
    out = capsys.readouterr().out
    assert "DUPLICATE: account 'admin.person'" in out and "meetings_owned" in out
    assert "example.test" not in out  # the log names the account, never the address
    with sessions() as db:
        admin = db.scalar(select(User).where(User.username == "akanksha"))
        assert admin is not None and admin.email is None
    assert _email_audits(sessions) == []


def test_backup_dumps_copies_restore_tests_and_prunes(
    make_actor: MakeActor, sessions: sessionmaker[Session], test_engine: Engine, tmp_path: Path
) -> None:
    alice = make_actor("alice")
    meeting(sessions, alice, "Launch", 20, [("Speaker 1", "Synthetic line")])
    storage = tmp_path / "storage"
    (storage / "conversations" / "c1").mkdir(parents=True)
    (storage / "conversations" / "c1" / "mic.wav").write_bytes(b"synthetic audio")
    backups = tmp_path / "backups"
    old = backups / "db" / "smriti-20200101T000000Z.dump"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    import os

    os.utime(old, (0, 0))
    settings: Settings = get_settings().model_copy(
        update={
            "postgres_db": test_engine.url.database,
            "storage_dir": storage,
            "backup_dir": backups,
            "backup_keep_days": 14,
        }
    )
    record = run_backup(settings)
    assert record.ok, record.error
    assert record.dump and (backups / "db" / record.dump).stat().st_size > 0
    assert record.storage_copy and record.storage_bytes
    test: dict[str, Any] = record.restore_test
    assert test["ok"] and test["restored"]["rows"]["conversations"] == 1
    assert test["restored"]["migration"] == test["live"]["migration"]
    assert record.removed == [old.name] and not old.exists()
    assert json.loads((backups / "last.json").read_text())["ok"] is True
    assert last_backup(settings)["dump"] == record.dump  # type: ignore[index]


def test_a_failed_backup_is_recorded(tmp_path: Path) -> None:
    settings = get_settings().model_copy(
        update={"postgres_db": "no_such_database_xyz", "backup_dir": tmp_path}
    )
    record = run_backup(settings)
    assert not record.ok and record.error and "BackupError" in record.error
    assert json.loads((tmp_path / "last.json").read_text())["ok"] is False


def test_status_page_is_for_admins(client: TestClient, make_actor: MakeActor) -> None:
    alice, root = make_actor("alice"), make_actor("root", Role.ADMIN)
    assert client.get("/admin/status", headers=alice.headers).status_code == 403
    body = client.get("/admin/status", headers=root.headers).json()
    assert body["checks"] == {"database": "ok", "storage": "ok"}
    assert set(body["jobs"]) >= {"pending", "running", "failed_24h", "succeeded_24h"}
    assert body["providers"]["llm"] == get_settings().llm_provider
