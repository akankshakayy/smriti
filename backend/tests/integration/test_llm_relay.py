"""The on-prem LLM relay (plan 10.24): the app's LLM calls wait in llm_relay_requests,
the relay on the host claims them with its `llm` service token, runs them on Ollama
and sends the reply back; the waiting call gets it and the row is gone. Synthetic
text only."""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.conversations.models import Conversation, MeetingType
from smriti_backend.llm.client import ChatResult
from smriti_backend.llm.relay import RelayChat, RelayFailedError, RelayUnavailableError, run_call
from smriti_backend.llm.relay_models import LLMRelayRequest
from smriti_backend.remote_asr.models import SCOPE_LLM, SCOPE_TRANSCRIPTION, ServiceToken
from smriti_backend.remote_asr.service import bootstrap_token
from smriti_backend.settings import Settings

from .conftest import MakeActor

TOKEN = "swt_relay_" + "r" * 40
INDIC = "swt_indic_" + "i" * 40
MESSAGES = [{"role": "system", "content": "sys"}, {"role": "user", "content": "lines"}]


@pytest.fixture
def relay(sessions: sessionmaker[Session]) -> dict[str, str]:
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN, "llm-relay", SCOPE_LLM) == "created"
        bootstrap_token(db, INDIC)
    return {"Authorization": f"Bearer {TOKEN}"}


def meeting(sessions: sessionmaker[Session], owner: uuid.UUID) -> uuid.UUID:
    with sessions.begin() as db:
        c = Conversation(title="t", owner_id=owner, meeting_type=MeetingType.IN_ROOM)
        db.add(c)
        db.flush()
        return c.id


def settings() -> Settings:
    return Settings(llm_relay_poll_seconds=0.05, llm_relay_timeout_seconds=10)


def test_a_call_goes_through_the_relay_and_leaves_nothing_behind(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    relay: dict[str, str],
) -> None:
    owner = make_actor("owner")
    cid = meeting(sessions, owner.user_id)
    assert client.post("/worker/llm/claim", headers=relay).status_code == 204  # alive now
    chat = RelayChat(settings(), sessions, model="qwen2.5:7b")
    chat.conversation_id, chat.purpose = cid, "summarize.extract"
    out: dict[str, Any] = {}
    waiting = threading.Thread(target=lambda: out.update(r=chat.complete_json(MESSAGES)))
    waiting.start()

    call = None
    for _ in range(100):
        r = client.post("/worker/llm/claim", headers=relay)
        if r.status_code == 200:
            call = r.json()
            break
        threading.Event().wait(0.05)
    assert call is not None
    assert (call["model"], call["purpose"], call["messages"]) == (
        "qwen2.5:7b", "summarize.extract", MESSAGES,
    )  # fmt: skip
    # Nobody else gets the same call while it runs.
    assert client.post("/worker/llm/claim", headers=relay).status_code == 204
    done = client.post(
        f"/worker/llm/requests/{call['id']}/result",
        json={"lease_token": call["lease_token"], "reply": '{"summary": []}',
              "model": "qwen2.5:7b", "prompt_tokens": 30, "completion_tokens": 5},
        headers=relay,
    )  # fmt: skip
    assert done.status_code == 202, done.text
    waiting.join(10)

    result: ChatResult = out["r"]
    assert (result.text, result.prompt_tokens, result.model) == (
        '{"summary": []}',
        30,
        "qwen2.5:7b",
    )
    with sessions() as db:
        assert db.scalars(select(LLMRelayRequest)).all() == []  # only the snapshot keeps it
        audits = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "llm_relay_request")
        ).all()
        assert len(audits) == 2
        assert all("lines" not in str(a.details) for a in audits)  # sizes, never text


def test_a_failure_reaches_the_caller_by_type_only(
    client: TestClient, sessions: sessionmaker[Session], relay: dict[str, str]
) -> None:
    client.post("/worker/llm/claim", headers=relay)
    chat = RelayChat(settings(), sessions)
    out: dict[str, Any] = {}

    def wait() -> None:
        try:
            chat.complete_json(MESSAGES)
        except RelayFailedError as exc:
            out["error"] = str(exc)

    waiting = threading.Thread(target=wait)
    waiting.start()
    call = None
    while call is None:
        r = client.post("/worker/llm/claim", headers=relay)
        call = r.json() if r.status_code == 200 else None
    bad = client.post(
        f"/worker/llm/requests/{call['id']}/fail",
        json={"lease_token": call["lease_token"], "error": "connection refused by host"},
        headers=relay,
    )
    assert bad.status_code == 422  # an error type, never a message
    assert (
        client.post(
            f"/worker/llm/requests/{call['id']}/fail",
            json={"lease_token": str(uuid.uuid4()), "error": "ReadTimeout"},
            headers=relay,
        ).status_code
        == 409
    )  # not this lease
    client.post(
        f"/worker/llm/requests/{call['id']}/fail",
        json={"lease_token": call["lease_token"], "error": "ReadTimeout"},
        headers=relay,
    )
    waiting.join(10)
    assert out["error"] == "ReadTimeout"


def test_no_relay_alive_fails_at_once_and_writes_nothing(
    sessions: sessionmaker[Session], relay: dict[str, str]
) -> None:
    with pytest.raises(RelayUnavailableError):
        RelayChat(settings(), sessions).complete_json(MESSAGES)
    with sessions() as db:
        assert db.scalars(select(LLMRelayRequest)).all() == []


def test_only_the_llm_scope_may_claim(
    client: TestClient, sessions: sessionmaker[Session], relay: dict[str, str]
) -> None:
    for headers in ({"Authorization": f"Bearer {INDIC}"}, {}):
        assert client.post("/worker/llm/claim", headers=headers).status_code == 401
    with sessions.begin() as db:
        db.execute(update(ServiceToken).where(ServiceToken.scope == SCOPE_LLM)
                   .values(revoked_at=datetime.now(UTC)))  # fmt: skip
    assert client.post("/worker/llm/claim", headers=relay).status_code == 401
    with sessions() as db:
        denied = db.scalars(select(AuditLog).where(AuditLog.outcome == AuditOutcome.DENIED)).all()
        assert len(denied) == 3
        assert db.scalars(
            select(ServiceToken).where(ServiceToken.scope == SCOPE_TRANSCRIPTION)
        ).one()


def test_a_call_held_by_a_dead_relay_is_taken_back_and_deleted_with_its_meeting(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    relay: dict[str, str],
) -> None:
    owner = make_actor("owner")
    cid = meeting(sessions, owner.user_id)
    with sessions.begin() as db:
        db.add(
            LLMRelayRequest(
                conversation_id=cid,
                purpose="qa.answer",
                model="m",
                messages=MESSAGES,
                params={},
                status="running",
                lease_token=uuid.uuid4(),
                lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    again = client.post("/worker/llm/claim", headers=relay)
    assert again.status_code == 200
    with sessions.begin() as db:
        row = db.scalars(select(LLMRelayRequest)).one()
        assert row.organization_id is not None  # filled from the meeting
        db.delete(db.get(Conversation, cid))
    with sessions() as db:
        assert db.scalars(select(LLMRelayRequest)).all() == []


def test_the_host_side_runs_the_call_on_ollama_and_reports_types_only() -> None:
    sent: list[tuple[str, Any]] = []

    class Client:
        def result(self, call: dict[str, Any], reply: ChatResult) -> None:
            sent.append(("result", reply.text))

        def fail(self, call: dict[str, Any], error: str) -> None:
            sent.append(("fail", error))

    call = {"id": "1", "lease_token": "x", "model": "m", "messages": MESSAGES}
    # Nothing listens here: the call fails with its type only.
    s = Settings(llm_base_url="http://127.0.0.1:9/v1", llm_timeout_seconds=2)
    outcome = run_call(call, s, Client())  # type: ignore[arg-type]
    assert outcome.startswith("failed")
    assert sent == [("fail", "ConnectError")]
