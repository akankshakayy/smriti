"""The context assembler: budgets never exceeded, only relevant glossary terms and
people, switched-off sources never appear, permissions hold in every layer, the
manifest matches the prompt exactly, and hierarchical summaries cite valid
segments."""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import Role, User
from smriti_backend.auth.service import create_local_user
from smriti_backend.context.assembler import (
    AssembledContext,
    Assembler,
    Budgets,
    ContextBudgetError,
    Layer,
    Retrieved,
    SessionInput,
    Source,
    Switches,
    VerbatimLine,
    render_sections,
)
from smriti_backend.context.hierarchy import HierarchyBuilder
from smriti_backend.context.models import (
    ContextSummary,
    GlossaryTerm,
    Person,
    PinnedItem,
    PinnedItemType,
    PinnedNote,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from smriti_backend.context.tokens import EstimatingCounter, TokenCounter, get_token_counter
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.llm.client import ChatResult
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.prompts import RenderedPrompt
from smriti_backend.summaries.models import Summary, SummaryItem, SummaryItemKind

pytestmark = pytest.mark.integration

COUNTERS: list[TokenCounter] = [get_token_counter(), EstimatingCounter()]
ROOMY = Budgets(global_=600, workspace=1000, session=10_000)


def user(session: Session, name: str, role: Role = Role.MEMBER) -> User:
    return create_local_user(session, username=name, password="x" * 12, role=role)


def meeting(
    session: Session, owner: User, title: str, lines: list[str]
) -> tuple[uuid.UUID, list[str]]:
    c = Conversation(
        title=title,
        owner_id=owner.id,
        meeting_type=MeetingType.IN_ROOM,
        recording_completed_at=datetime.now(UTC),
    )
    session.add(c)
    session.flush()
    t = Transcript(conversation_id=c.id, kind=TranscriptKind.RAW_ASR)
    session.add(t)
    session.flush()
    ids = []
    for i, text in enumerate(lines):
        s = TranscriptSegment(
            conversation_id=c.id,
            transcript_id=t.id,
            source=TrackSource.MIC,
            speaker_label="Speaker 1",
            start_ms=i * 1000,
            end_ms=i * 1000 + 900,
            text=text,
        )
        session.add(s)
        session.flush()
        ids.append(str(s.id))
    return c.id, ids


@pytest.fixture
def world(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions.begin() as db:
        alice, bob = user(db, "alice"), user(db, "bob")
        for term, aliases, expansion in [
            ("AEPS", ["AePS", "एईपीएस"], "Aadhaar Enabled Payment System"),
            ("DMT", ["डीएमटी"], "Domestic Money Transfer"),
            ("CSP", ["सीएसपी"], "Customer Service Point"),
            ("KYC", [], "Know Your Customer"),
        ]:
            db.add(GlossaryTerm(term=term, aliases=aliases, expansion=expansion))
        db.add(Person(name="Priya Sharma", aliases=["प्रिया", "Priya"], role="RM", team="North"))
        db.add(Person(name="Ravi Kumar", aliases=["रवि"], role="Ops lead"))
        mine, mine_lines = meeting(
            db,
            alice,
            "North weekly",
            [
                "AEPS ka volume is hafte badha hai.",
                "प्रिया ने कहा डीएमटी के targets पूरे होंगे।",
                "Friday tak report bhejni hai.",
            ],
        )
        other, other_lines = meeting(db, alice, "Last month", ["DMT launch decided for March."])
        summary = Summary(
            conversation_id=other,
            transcript_id=db.scalars(
                select(Transcript.id).where(Transcript.conversation_id == other)
            ).one(),
            model="fake",
            prompt_version="x",
            raw_output_key="k",
        )
        db.add(summary)
        db.flush()
        item = SummaryItem(
            summary_id=summary.id,
            conversation_id=other,
            kind=SummaryItemKind.DECISION,
            position=0,
            text="DMT launch in March.",
        )
        db.add(item)
        secret, secret_lines = meeting(
            db, bob, "Bob 1:1", ["Secret: salary revision for the team."]
        )
        north, south = Workspace(name="North"), Workspace(name="South")
        db.add_all([north, south])
        db.flush()
        db.add(WorkspaceMember(workspace_id=north.id, user_id=alice.id, role=WorkspaceRole.MEMBER))
        db.add(WorkspaceMember(workspace_id=south.id, user_id=bob.id, role=WorkspaceRole.MEMBER))
        dmt_note = PinnedNote(
            workspace_id=north.id, title="Targets", body="DMT target is 2 crore this quarter."
        )
        old_note = PinnedNote(
            workspace_id=north.id, title="Office", body="The office moves in June."
        )
        south_note = PinnedNote(workspace_id=south.id, title="South", body="South secret plan.")
        db.add_all([dmt_note, old_note, south_note])
        db.flush()
        for cid in (other, secret):  # bob's meeting pinned where alice can see the pin
            db.add(
                PinnedItem(
                    workspace_id=north.id, item_type=PinnedItemType.CONVERSATION, item_id=str(cid)
                )
            )
        db.flush()
        return {
            "alice": alice.id,
            "bob": bob.id,
            "mine": mine,
            "mine_lines": mine_lines,
            "other": other,
            "item": str(item.id),
            "secret": secret,
            "secret_lines": secret_lines,
            "north": north.id,
            "south": south.id,
            "dmt_note": str(dmt_note.id),
            "south_note": str(south_note.id),
        }


def load(sessions: sessionmaker[Session], user_id: uuid.UUID) -> User:
    with sessions() as db:
        u = db.get(User, user_id)
        assert u is not None
        return u


def assemble(
    sessions: sessionmaker[Session],
    world: dict[str, Any],
    who: str = "alice",
    *,
    session: SessionInput | None = None,
    switches: Switches | None = None,
    budgets: Budgets = ROOMY,
    counter: TokenCounter | None = None,
    hierarchy: HierarchyBuilder | None = None,
) -> AssembledContext:
    assembler = Assembler(counter or COUNTERS[0], budgets, hierarchy=hierarchy)
    with sessions() as db:
        return assembler.assemble(
            db,
            load(sessions, world[who]),
            session or SessionInput(conversation_id=world["mine"]),
            switches,
        )


def kinds(context: Any, kind: str) -> list[str]:  # noqa: ANN401
    return [b.source_id for b in context.blocks if b.kind == kind]


# --- relevance ----------------------------------------------------------------------


def test_only_relevant_glossary_terms_and_people_go_in(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    context = assemble(sessions, world)

    terms = [b.text for b in context.blocks if b.source == Source.GLOSSARY]
    names = [m.group(1) for t in terms if (m := re.search(r'name="(\w+)"', t))]
    assert names == ["AEPS", "DMT"]
    people = [b.text for b in context.blocks if b.source == Source.PEOPLE]
    assert len(people) == 1 and 'name="Priya Sharma"' in people[0]  # found as प्रिया
    assert "Customer Service Point" not in context.text and "Ravi" not in context.text


# --- budgets ------------------------------------------------------------------------


@pytest.mark.parametrize("counter", COUNTERS, ids=lambda c: c.name)
@pytest.mark.parametrize("size", [0, 25, 60, 120, 400])
def test_budgets_are_never_exceeded(
    sessions: sessionmaker[Session], world: dict[str, Any], counter: TokenCounter, size: int
) -> None:
    budgets = Budgets(global_=size, workspace=size, session=max(size, 100))
    question = SessionInput(
        question="DMT?",
        conversation_id=world["mine"],
        retrieved=[Retrieved("summary_item", world["item"], 0.9)],
    )

    context = assemble(sessions, world, session=question, budgets=budgets, counter=counter)

    for layer in Layer:
        text = render_sections([b for b in context.blocks if b.layer == layer])
        assert (counter.count(text) if text else 0) == context.layer_tokens[layer]
        assert context.layer_tokens[layer] <= budgets.of(layer)
    if size == 0:
        assert not [b for b in context.blocks if b.layer != Layer.SESSION]


def test_content_that_may_not_be_cut_is_refused_not_trimmed(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    lines = [
        VerbatimLine(f"S{i}", sid, f"[S{i}] 00:00:0{i} Speaker 1: line {i}", f"line {i}")
        for i, sid in enumerate(world["mine_lines"], 1)
    ]
    with pytest.raises(ContextBudgetError):
        assemble(
            sessions,
            world,
            session=SessionInput(conversation_id=world["mine"], verbatim=lines),
            budgets=Budgets(0, 0, 20),
        )


# --- switches -----------------------------------------------------------------------


def test_switched_off_sources_never_appear(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    everything = assemble(sessions, world)
    assert {b.source for b in everything.blocks} >= {
        Source.GLOSSARY,
        Source.PEOPLE,
        Source.NOTES,
        Source.PINNED,
        Source.TRANSCRIPT,
    }

    no_glossary = assemble(sessions, world, switches=Switches(exclude=frozenset({Source.GLOSSARY})))
    assert not kinds(no_glossary, "glossary_term") and "<glossary>" not in no_glossary.text
    assert kinds(no_glossary, "person")

    session_only = assemble(sessions, world, switches=Switches(layers=frozenset({Layer.SESSION})))
    assert {b.layer for b in session_only.blocks} == {Layer.SESSION}

    not_that_note = assemble(
        sessions, world, switches=Switches(exclude_ids=frozenset({world["dmt_note"]}))
    )
    assert (
        world["dmt_note"] not in kinds(not_that_note, "pinned_note")
        and "2 crore" not in not_that_note.text
    )

    elsewhere = assemble(sessions, world, switches=Switches(workspaces=frozenset({uuid.uuid4()})))
    assert not [b for b in elsewhere.blocks if b.layer == Layer.WORKSPACE]

    no_meeting = assemble(
        sessions, world, switches=Switches(exclude_ids=frozenset({str(world["mine"])}))
    )
    assert not kinds(no_meeting, "transcript_segment") and "AEPS ka volume" not in no_meeting.text


# --- permissions --------------------------------------------------------------------


def test_permissions_hold_in_every_layer(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    probe = SessionInput(
        question="What is the plan?",
        conversation_id=world["secret"],  # bob's meeting
        retrieved=[
            Retrieved("transcript_segment", world["secret_lines"][0], 0.99),  # bob's line
            Retrieved("pinned_note", world["south_note"], 0.98),  # a workspace she is not in
            Retrieved("summary_item", world["item"], 0.5),  # her own: allowed
            Retrieved("document_chunk", "share://x#1", 0.4),  # no indexer yet: nothing
        ],
    )

    context = assemble(sessions, world, session=probe)

    assert (
        "Secret" not in context.text and "salary" not in context.text
    )  # session: transcript + retrieved
    assert "South" not in context.text  # workspace notes of another team, and retrieved
    assert str(world["secret"]) not in kinds(context, "conversation")  # a pin does not grant access
    assert kinds(context, "summary_item") == [world["item"]]
    with pytest.raises(PermissionError):
        assemble(
            sessions,
            world,
            session=SessionInput(
                conversation_id=world["secret"],
                verbatim=[VerbatimLine("S1", world["secret_lines"][0], "x", "x")],
            ),
        )

    # Bob sees his own meeting and his own team, and nothing of North.
    bobs = assemble(sessions, world, "bob", session=SessionInput(conversation_id=world["secret"]))
    assert "salary revision" in bobs.text and "South secret plan." in bobs.text
    assert "2 crore" not in bobs.text and "North" not in bobs.text


# --- manifest -----------------------------------------------------------------------


def test_the_manifest_matches_the_prompt_exactly(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    counter = COUNTERS[0]
    context = assemble(
        sessions,
        world,
        session=SessionInput(
            question="DMT targets?",
            conversation_id=world["mine"],
            retrieved=[Retrieved("summary_item", world["item"])],
        ),
    )

    assert context.text == render_sections(context.blocks)
    manifest = context.manifest()
    assert [m["ref"] for m in manifest] == [b.ref for b in context.blocks]
    assert len({m["ref"] for m in manifest}) == len(manifest)  # refs are unique
    for block, entry in zip(context.blocks, manifest, strict=True):
        assert context.text.count(block.text) == 1
        assert entry["tokens"] == counter.count(block.text)
        assert entry["layer"] == block.layer.value
    # Every element in the prompt has its manifest entry, and nothing else is there.
    tagged_refs = re.findall(r'ref="([A-Z]\d+)"', context.text)
    line_refs = re.findall(r"^\[(S\d+)\]", context.text, re.M)
    assert sorted(tagged_refs + line_refs) == sorted(m["ref"] for m in manifest if m["ref"] != "Q1")
    assert all(m["cites"] for m in manifest if m["kind"] == "transcript_segment")

    # The gateway stores the manifest with the snapshot.
    class Echo:
        model_name, endpoint, params = "fake", "http://fake", {}

        def complete_json(self, messages: list[dict[str, str]]) -> ChatResult:
            return ChatResult("{}", prompt_tokens=1, completion_tokens=1)

    completion = LLMGateway(Echo(), PostgresSnapshotStore(sessions)).complete_json(
        RenderedPrompt("test", 1, [{"role": "user", "content": context.text}]),
        purpose="test",
        context=context.context_items(),
    )
    with sessions() as db:
        stored = db.get(LLMSnapshot, completion.snapshot_id).context  # type: ignore[union-attr]
    assert [(c["ref"], c["layer"], c["tokens"], c["id"]) for c in stored] == [
        (m["ref"], m["layer"], m["tokens"], m["source_id"]) for m in manifest
    ]


# --- hierarchical summaries ---------------------------------------------------------


class CitingClient:
    """A fake LLM that condenses whatever it gets: one point citing the first and
    last refs it sees, one citing a ref that does not exist, one citing nothing."""

    model_name, endpoint, params = "fake-llm:test", "http://fake", {}

    def __init__(self) -> None:
        self.calls = 0

    def complete_json(self, messages: list[dict[str, str]]) -> ChatResult:
        self.calls += 1
        refs = re.findall(r"^\[([SP]\d+)\]", messages[-1]["content"], re.M)
        import json

        reply = {
            "points": [
                {"text": f"Point over {refs[0]}-{refs[-1]}", "citations": [refs[0], refs[-1]]},
                {"text": "Made up", "citations": ["S999", "P999"]},
                {"text": "Uncited"},
            ]
        }
        return ChatResult(json.dumps(reply), prompt_tokens=10, completion_tokens=5)


def test_long_meetings_use_cached_hierarchical_summaries_that_cite_valid_segments(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    with sessions.begin() as db:
        alice = db.get(User, world["alice"])
        long_id, long_lines = meeting(
            db,
            alice,
            "Long review",
            [f"Point number {i} about the DMT rollout." for i in range(60)],
        )  # type: ignore[arg-type]
    client = CitingClient()
    builder = HierarchyBuilder(
        sessions,
        LLMGateway(client, PostgresSnapshotStore(sessions)),
        COUNTERS[0],
        chunk_tokens=120,
        section_chunks=3,
        language="English",
    )
    session = SessionInput(conversation_id=long_id)

    lines_fit = assemble(sessions, world, session=session, hierarchy=builder)
    assert lines_fit.transcript_level == "lines" and client.calls == 0  # no summarizing needed

    small = Budgets(600, 1000, 400)
    context = assemble(sessions, world, session=session, budgets=small, hierarchy=builder)

    assert context.transcript_level == "chunk"  # 60 lines do not fit 400 tokens; chunks do
    calls = client.calls
    with sessions() as db:
        nodes = db.scalars(
            select(ContextSummary).where(ContextSummary.conversation_id == long_id)
        ).all()
    by_level: dict[str, list[ContextSummary]] = {}
    for n in nodes:
        by_level.setdefault(n.level.value, []).append(n)
    assert set(by_level) == {"chunk", "section", "meeting"}
    assert len(by_level["meeting"]) == 1
    valid = set(long_lines)
    for node in nodes:
        assert set(node.covers) <= valid
        assert node.points, "a node keeps its cited point"
        for point in node.points:
            assert point["segment_ids"] and set(point["segment_ids"]) <= set(node.covers)
        assert all(
            p["text"] not in ("Made up", "Uncited") for p in node.points
        )  # invalid citations dropped
    assert set(by_level["meeting"][0].covers) == valid  # the meeting level covers the whole meeting
    for block in context.blocks:
        if block.kind == "context_summary_point":
            assert block.cites and set(block.cites) <= valid

    # Cached: the next assembly makes no LLM calls.
    assemble(sessions, world, session=session, budgets=small, hierarchy=builder)
    assert client.calls == calls
    # Smaller budgets pick coarser levels, never more tokens than allowed.
    detail = ["lines", "chunk", "section", "meeting", "trimmed"]
    levels = []
    for size in (10_000, 400, 250, 150, 100, 60):
        c = assemble(
            sessions, world, session=session, budgets=Budgets(600, 1000, size), hierarchy=builder
        )
        assert c.layer_tokens[Layer.SESSION] <= size
        levels.append(c.transcript_level)
    assert [detail.index(lv) for lv in levels] == sorted(detail.index(lv) for lv in levels)
    assert {"lines", "chunk"} <= set(levels) and set(levels) & {"section", "meeting"}, levels
    assert client.calls == calls  # all from the cache
