"""The Q&A agent end to end, with a fake LLM that reads the real prompts:
permissions before retrieval, every shown claim cites segments, the verifier
drops what its sources do not support, "unknown" when nothing supports an
answer, switches and the kill switch, the API, and withdrawal of answers whose
meetings are gone or no longer shared. Synthetic meetings only."""

import json
import re
import uuid
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.agent import builtin_tools
from smriti_backend.agent.models import AgentRun, AgentStep, StepKind, ToolSetting
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.context.assembler import Assembler, Budgets, Source, Switches
from smriti_backend.context.models import GlossaryTerm
from smriti_backend.context.tokens import EstimatingCounter
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.qa.agent import QAAgent, QAConfig
from smriti_backend.qa.claims import QAOutputError
from smriti_backend.qa.models import Question, QuestionSource, QuestionStatus
from smriti_backend.qa.service import run_question
from smriti_backend.telemetry import TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent

from .conftest import Actor, MakeActor, fake_embeddings
from .test_search import meeting

pytestmark = pytest.mark.integration

Reply = Callable[[str], object]
SECRET = "Secret budget cut for DMT"


class PromptAwareClient:
    """A fake LLM: replies by which prompt it got (plan, answer or verify), from
    the prompt's own text, so citations can point at the refs actually shown."""

    model_name = "fake-llm:test"
    endpoint = "http://fake-llm.local/v1"
    params: dict[str, Any] = {"temperature": 0.0}

    def __init__(self, plan: Reply, answer: Reply, verify: Reply) -> None:
        self.handlers = {"plan": plan, "answer": answer, "verify": verify}
        self.calls: list[tuple[str, list[Message]]] = []

    def complete_json(self, messages: list[Message]) -> ChatResult:
        system = messages[0]["content"]
        kind = (
            "plan"
            if system.startswith("You plan searches")
            else "verify"
            if system.startswith("You check claims")
            else "answer"
        )
        self.calls.append((kind, messages))
        reply = self.handlers[kind](messages[-1]["content"])
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return ChatResult(text, prompt_tokens=100, completion_tokens=20, finish_reason="stop")


def refs_where(prompt: str, needle: str) -> list[str]:
    """Refs of retrieved passages / transcript lines whose text contains `needle`."""
    found = re.findall(r'<item ref="(R\d+)"[^>]*>([^<]*)</item>', prompt)
    lines = re.findall(r"^\[(S\d+)\][^\n]*$", prompt, flags=re.MULTILINE)
    out = [ref for ref, body in found if needle.lower() in body.lower()]
    for ref in lines:
        line = next(x for x in prompt.splitlines() if x.startswith(f"[{ref}]"))
        if needle.lower() in line.lower():
            out.append(ref)
    return out


def plan_dmt(_: str) -> object:
    return {"searches": [{"query": "DMT launch"}, {"query": "डीएमटी"}]}


def answer_launch(prompt: str) -> object:
    launch = refs_where(prompt, "launch moves to March")
    return {
        "answer": [
            {"text": "The DMT launch moved to March.", "citations": launch},
            {"text": "DMT means Domestic Money Transfer.", "citations": ["G1"]},
            {"text": "It was a good decision.", "citations": []},
        ]
    }


def support_all(prompt: str) -> object:
    ids = re.findall(r'<claim id="(C\d+)"', prompt)
    return {"verdicts": [{"claim": c, "supported": True, "reason": "said"} for c in ids]}


def reject_all(prompt: str) -> object:
    ids = re.findall(r'<claim id="(C\d+)"', prompt)
    return {"verdicts": [{"claim": c, "supported": False, "reason": "adds"} for c in ids]}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


@pytest.fixture
def writer(client: TestClient, sessions: sessionmaker[Session]) -> TelemetryWriter:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    return writer


@pytest.fixture
def world(
    writer: TelemetryWriter,
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
) -> dict:
    alice, bob, carol = make_actor("alice"), make_actor("bob"), make_actor("carol")
    admin = make_actor("root", Role.ADMIN)
    with sessions.begin() as db:
        db.add(GlossaryTerm(term="DMT", aliases=["डीएमटी"], expansion="Domestic Money Transfer"))
    launch = meeting(
        sessions,
        alice,
        "Launch plan",
        28,
        [
            ("Speaker 1", "The DMT launch moves to March"),
            ("Speaker 2", "Office shifting is in June"),
        ],
    )
    secret = meeting(sessions, bob, "Bob private", 25, [("Speaker 1", SECRET + ", डीएमटी बंद")])
    return {
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "admin": admin,
        "launch": launch,
        "secret": secret,
    }


def make_agent(
    sessions: sessionmaker[Session], client: PromptAwareClient, **config: int | str
) -> QAAgent:
    gateway = LLMGateway(client, PostgresSnapshotStore(sessions))
    assembler = Assembler(EstimatingCounter(), Budgets(600, 1000, 10000))
    return QAAgent(
        sessions,
        gateway,
        assembler,
        QAConfig(**config),  # type: ignore[arg-type]
        today=lambda: date(2026, 11, 22),
    )


def launch_segment(sessions: sessionmaker[Session], cid: uuid.UUID) -> str:
    with sessions() as db:
        return str(
            db.scalars(
                select(TranscriptSegment.id).where(
                    TranscriptSegment.conversation_id == cid,
                    TranscriptSegment.text.contains("March"),
                )
            ).one()
        )


# --- the agent --------------------------------------------------------------------


def test_answers_cite_segments_and_never_see_other_users_meetings(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    result = make_agent(sessions, llm).answer(world["alice"].id, "When is the DMT launch?")

    assert result.status == QuestionStatus.ANSWERED
    assert [(c.text, c.cites) for c in result.claims] == [
        ("The DMT launch moved to March.", [launch_segment(sessions, world["launch"])])
    ]
    assert sorted(d["reason"] for d in result.dropped) == ["cites no meeting passage"] * 2
    assert result.cited_conversation_ids == {world["launch"]}
    # Bob's meeting matches every search, and never reaches any prompt.
    with sessions() as db:
        snapshots = db.scalars(select(LLMSnapshot)).all()
        assert [s.purpose for s in snapshots if s.template_name.startswith("qa.")] == [
            "qa.plan",
            "qa.answer",
            "qa.verify",
        ]
        # (Indexing Bob's meeting embedded his text, as it should: only the Q&A prompts count.)
        qa_prompts = [s for s in snapshots if s.template_name.startswith("qa.")]
        assert all(SECRET not in json.dumps(s.messages, ensure_ascii=False) for s in qa_prompts)
        answer = next(s for s in snapshots if s.purpose == "qa.answer")
        kinds = {c["source"] for c in answer.context}
        assert {"search_chunk", "glossary_term", "question"} <= kinds
        # The run: plan, one search per planned query (the question first), answer, verify.
        run = db.get(AgentRun, result.run_id)
        assert run is not None and run.purpose == "qa" and run.status.value == "succeeded"
        steps = db.scalars(
            select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.position)
        ).all()
        plan = next(s for s in snapshots if s.purpose == "qa.plan")
        assert [s.kind for s in steps] == [StepKind.LLM] + [StepKind.TOOL] * 3 + [StepKind.LLM] * 2
        assert all(s.snapshot_id == plan.id for s in steps if s.kind == StepKind.TOOL)
        assert [s.arguments["query"] for s in steps if s.kind == StepKind.TOOL] == [
            "When is the DMT launch?",
            "DMT launch",
            "डीएमटी",
        ]
        searches = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "search",
                AuditLog.actor_user_id == world["alice"].id,
            )
        ).all()
        assert len(searches) == 3 and all(a.details["via"] == "agent tool" for a in searches)
    # The verifier saw only the cited evidence.
    verify = next(m for kind, m in llm.calls if kind == "verify")[-1]["content"]
    assert "launch moves to March" in verify and "Office shifting" not in verify


def test_the_verifier_drops_unsupported_claims_and_then_the_answer_is_unknown(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(plan_dmt, answer_launch, reject_all)
    result = make_agent(sessions, llm).answer(world["alice"].id, "When is the DMT launch?")

    assert result.status == QuestionStatus.UNKNOWN and result.claims == []
    assert {
        "text": "The DMT launch moved to March.",
        "reason": "not supported by its sources: adds",
    } in result.dropped


def test_a_claim_without_a_verdict_is_not_shown(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(plan_dmt, answer_launch, lambda _: {"verdicts": []})
    result = make_agent(sessions, llm).answer(world["alice"].id, "When is the DMT launch?")
    assert result.status == QuestionStatus.UNKNOWN
    assert any(d["reason"] == "the verifier gave no verdict" for d in result.dropped)


def test_nothing_relevant_means_unknown_without_asking_for_an_answer(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(lambda _: {"searches": []}, answer_launch, support_all)
    # Only Bob's meeting mentions this: Alice gets "unknown", and no answer call is made.
    result = make_agent(sessions, llm).answer(world["alice"].id, "Secret budget cut")

    assert result.status == QuestionStatus.UNKNOWN
    assert [kind for kind, _ in llm.calls] == ["plan"]
    assert all(s["hits"] == 0 for s in result.searches)


def test_the_search_kill_switch_holds(world: dict, sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        db.add(ToolSetting(name="search_transcripts", enabled=False))
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    result = make_agent(sessions, llm).answer(world["alice"].id, "When is the DMT launch?")

    assert result.status == QuestionStatus.UNKNOWN
    assert {s["status"] for s in result.searches} == {"refused"}
    assert [kind for kind, _ in llm.calls] == ["plan"]


def test_switched_off_sources_never_reach_the_prompt(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    make_agent(sessions, llm).answer(
        world["alice"].id,
        "When is the DMT launch?",
        switches=Switches(exclude=frozenset({Source.GLOSSARY})),
    )
    answer = next(m for kind, m in llm.calls if kind == "answer")[-1]["content"]
    assert "<glossary>" not in answer and "Domestic Money Transfer" not in answer
    assert "launch moves to March" in answer


def test_a_switched_off_meeting_gives_no_passages(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    # Plan 14.5: the only meeting that answers is switched off, so nothing citable
    # is left and the answer is unknown without asking the model.
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    result = make_agent(sessions, llm).answer(
        world["alice"].id,
        "When is the DMT launch?",
        switches=Switches(exclude_ids=frozenset({str(world["launch"])})),
    )
    assert result.status == QuestionStatus.UNKNOWN
    assert result.searches and "answer" not in [kind for kind, _ in llm.calls]


def test_a_question_about_one_meeting_gets_its_transcript_and_searches_only_it(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    def answer_office(prompt: str) -> object:
        assert "<meeting_transcript>" in prompt
        return {
            "answer": [
                {"text": "Office shifting is in June.", "citations": refs_where(prompt, "June")}
            ]
        }

    llm = PromptAwareClient(lambda _: {"searches": []}, answer_office, support_all)
    result = make_agent(sessions, llm).answer(
        world["alice"].id, "When is the office shifting?", conversation_id=world["launch"]
    )
    assert result.status == QuestionStatus.ANSWERED
    assert all(s["conversation_id"] == str(world["launch"]) for s in result.searches)


def test_an_answer_that_is_not_json_fails_the_run(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = PromptAwareClient(plan_dmt, lambda _: "March, I think.", support_all)
    agent = make_agent(sessions, llm)
    with pytest.raises(QAOutputError):
        agent.answer(world["alice"].id, "When is the DMT launch?")
    with sessions() as db:
        run = db.scalars(select(AgentRun)).one()
        assert run.status.value == "failed" and "QAOutputError" in (run.error or "")


# --- the API ------------------------------------------------------------------------


def ask(client: TestClient, actor: Actor, **body: object) -> dict:
    response = client.post("/questions", json=body, headers=actor.headers)
    assert response.status_code == 202, response.text
    return response.json()


def test_ask_queue_answer_and_read_back_with_citations(
    client: TestClient, world: dict, sessions: sessionmaker[Session], writer: TelemetryWriter
) -> None:
    alice = world["alice"]
    asked = ask(client, alice, question="When is the DMT launch?", exclude_sources=["people"])
    assert asked["status"] == "pending" and asked["claims"] == []
    assert asked["excluded_sources"] == ["people"]
    with sessions() as db:
        job = db.scalars(select(Job).where(Job.stage == "answer_question")).one()
        assert job.payload == {"question_id": asked["id"]} and job.conversation_id is None

    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))  # idempotent
    assert [kind for kind, _ in llm.calls].count("plan") == 1

    got = client.get(f"/questions/{asked['id']}", headers=alice.headers).json()
    assert got["status"] == "answered" and not got["withheld"]
    [claim] = got["claims"]
    assert claim["text"] == "The DMT launch moved to March."
    [citation] = claim["citations"]
    assert citation["conversation_title"] == "Launch plan"
    assert citation["speaker"] == "Speaker 1" and "March" in citation["text"]
    assert got["dropped_count"] == 2
    labels = [s.get("label", "") for s in got["sources"] if s["kind"] == "search_chunk"]
    assert labels and all(lbl.startswith("Launch plan · 2026-10-28") for lbl in labels)

    listed = client.get("/questions", headers=alice.headers).json()
    assert [(q["id"], q["status"]) for q in listed] == [(asked["id"], "answered")]
    # Only the asker sees it, not even an admin through this API.
    for other in (world["bob"], world["admin"]):
        assert client.get(f"/questions/{asked['id']}", headers=other.headers).status_code == 404
    with sessions() as db:
        actions = [
            (a.action.value, a.details.get("list"))
            for a in db.scalars(
                select(AuditLog).where(AuditLog.resource_type == "question").order_by(AuditLog.id)
            )
        ]
        assert actions[:3] == [("create", None), ("read", None), ("read", True)]
    writer.flush()
    with sessions() as db:
        [event] = db.scalars(select(TelemetryEvent)).all()
        assert event.event_type.value == "question_asked" and event.user_id == alice.id
        assert event.properties["excluded_sources"] == ["people"]


def test_asking_about_a_meeting_you_cannot_open_is_404_and_bad_switches_422(
    client: TestClient, world: dict
) -> None:
    alice = world["alice"]
    response = client.post(
        "/questions",
        json={"question": "What was cut?", "conversation_id": str(world["secret"])},
        headers=alice.headers,
    )
    assert response.status_code == 404
    response = client.post(
        "/questions",
        json={"question": "What was cut?", "exclude_sources": ["question"]},
        headers=alice.headers,
    )
    assert response.status_code == 422


def test_meetings_can_be_switched_off_for_a_question(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice, launch = world["alice"], str(world["launch"])
    asked = ask(
        client, alice, question="When is the DMT launch?", exclude_conversation_ids=[launch]
    )
    assert asked["excluded_conversation_ids"] == [launch]
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))
    assert (
        client.get(f"/questions/{asked['id']}", headers=alice.headers).json()["status"] == "unknown"
    )
    both = client.post(
        "/questions",
        json={
            "question": "What was cut?",
            "conversation_id": launch,
            "exclude_conversation_ids": [launch],
        },
        headers=alice.headers,
    )
    assert both.status_code == 422


def test_an_answer_is_withheld_once_a_cited_meeting_is_no_longer_shared(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    carol = world["carol"]
    with sessions.begin() as db:
        db.add(
            ConversationAccess(
                conversation_id=world["launch"], user_id=carol.id, level=AccessLevel.VIEWER
            )
        )
    asked = ask(client, carol, question="When is the DMT launch?")
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))
    assert client.get(f"/questions/{asked['id']}", headers=carol.headers).json()["claims"]

    with sessions.begin() as db:
        grant = db.scalars(
            select(ConversationAccess).where(ConversationAccess.user_id == carol.id)
        ).one()
        db.delete(grant)
    got = client.get(f"/questions/{asked['id']}", headers=carol.headers).json()
    assert got["withheld"] is True and got["claims"] == [] and got["sources"] == []


def test_deleting_a_cited_meeting_deletes_the_answer(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice = world["alice"]
    asked = ask(client, alice, question="When is the DMT launch?")
    other = ask(client, alice, question="Anything about hiring?")
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))
    with sessions() as db:
        assert db.scalars(select(QuestionSource.conversation_id)).all() == [world["launch"]]

    with sessions.begin() as db:
        db.delete(db.get(Conversation, world["launch"]))
    with sessions() as db:
        assert db.get(Question, uuid.UUID(asked["id"])) is None
        assert db.get(Question, uuid.UUID(other["id"])) is not None  # cited nothing


def test_a_question_whose_job_failed_for_good_reads_as_failed(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice = world["alice"]
    asked = ask(client, alice, question="When is the DMT launch?")
    with sessions.begin() as db:
        job = db.scalars(select(Job)).one()
        job.transition(JobStatus.RUNNING)
        job.transition(JobStatus.FAILED)
    got = client.get(f"/questions/{asked['id']}", headers=alice.headers).json()
    assert got["status"] == "failed" and got["error"]


def test_the_assembler_ignores_search_chunks_the_user_cannot_open(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    from smriti_backend.auth.models import User
    from smriti_backend.context.assembler import Retrieved, SessionInput
    from smriti_backend.search.models import SearchChunk

    with sessions() as db:
        theirs = db.scalars(
            select(SearchChunk.id).where(SearchChunk.conversation_id == world["secret"])
        ).first()
        mine = db.scalars(
            select(SearchChunk.id).where(SearchChunk.conversation_id == world["launch"])
        ).first()
        alice = db.get(User, world["alice"].id)
        context = Assembler(EstimatingCounter(), Budgets(600, 1000, 10000)).assemble(
            db,
            alice,
            SessionInput(
                question="DMT?",
                retrieved=[
                    Retrieved("search_chunk", str(theirs), 0.9),
                    Retrieved("search_chunk", str(mine), 0.5),
                ],
            ),
        )
    chunks = [b for b in context.blocks if b.kind == "search_chunk"]
    assert [b.source_id for b in chunks] == [str(mine)]
    assert SECRET not in context.text
    assert chunks[0].cites and 'meeting="Launch plan"' in chunks[0].text


def test_a_my_work_question_searches_only_my_meetings(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    # Plan 14.8: My Smriti's Ask box. Carol shared a meeting with alice, but alice
    # neither owns it nor attended it, so a "mine" question never searches it.
    alice, carol = world["alice"], world["carol"]
    shared = meeting(
        sessions, carol, "Carol notes", 27, [("Speaker 1", "The DMT launch is in April")]
    )
    with sessions.begin() as db:
        db.add(
            ConversationAccess(conversation_id=shared, user_id=alice.id, level=AccessLevel.VIEWER)
        )
    asked = ask(client, alice, question="When is the DMT launch?", scope="mine")
    assert asked["scope"] == "mine"
    with sessions() as db:
        stored = db.get(Question, uuid.UUID(asked["id"]))
        assert stored is not None and stored.switches["only_ids"] == [str(world["launch"])]

    def answer_any(prompt: str) -> object:
        assert "April" not in prompt  # carol's meeting never reaches the prompt
        return answer_launch(prompt)

    llm = PromptAwareClient(plan_dmt, answer_any, support_all)
    run_question(uuid.UUID(asked["id"]), sessions, make_agent(sessions, llm))
    done = client.get(f"/questions/{asked['id']}", headers=alice.headers).json()
    assert done["status"] == "answered"
    cited = {c["conversation_id"] for claim in done["claims"] for c in claim["citations"]}
    assert cited == {str(world["launch"])}
    with sessions() as db:
        row = db.get(Question, uuid.UUID(asked["id"]))
        assert row is not None
        assert all(s["conversation_ids"] == [str(world["launch"])] for s in row.searches)
    # Without the scope, the shared meeting is searched as before.
    plain = ask(client, alice, question="When is the DMT launch?")
    assert plain["scope"] == "all"
