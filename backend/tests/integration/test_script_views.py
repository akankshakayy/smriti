"""Transcript script views (plan 10.29), with synthetic sentences only.

- Roman (default) and the original one click away; the choice is remembered per
  person and meeting; raw text never changes; a view older than the line (after a
  correction) is never shown.
- The Indic worker gets the meeting's words only (no lines) for a transliteration job
  and its candidates make the Roman view again.
- The English machine translation is made only on request, keeps only lines the model
  was shown, and is searchable like the Roman words; citations keep the line ids.
"""

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.context.models import GlossaryTerm
from smriti_backend.conversations.models import (
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue, get_job_queue
from smriti_backend.llm.testing import fake_gateway
from smriti_backend.remote_asr.service import TRANSLIT_STAGE, bootstrap_token
from smriti_backend.scripts_view.queue import ROMANIZE_STAGE, TRANSLATE_STAGE
from smriti_backend.textnorm import basic
from smriti_worker.scripts import romanize_rules, translate_transcript

from .conftest import MakeActor, index
from .test_summaries_api import create

pytestmark = pytest.mark.integration

TOKEN = "swt_test_eko_" + "c" * 40
LINES = ["कल की मीटिंग में एईपीएस पर बात हुई", "ठीक है"]


@pytest.fixture
def queue(client: TestClient, sessions: sessionmaker[Session]) -> PostgresJobQueue:
    q = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    client.app.dependency_overrides[get_job_queue] = lambda: q  # type: ignore[attr-defined]
    return q


def meeting(client: TestClient, sessions: sessionmaker[Session], actor: object) -> uuid.UUID:
    cid = uuid.UUID(create(client, actor))  # type: ignore[arg-type]
    with sessions.begin() as db:
        db.add(GlossaryTerm(term="AePS", aliases=["एईपीएस"], expansion="Aadhaar payments"))
        raw = Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR)
        db.add(raw)
        db.flush()
        for n, text in enumerate(LINES):
            db.add(
                TranscriptSegment(
                    conversation_id=cid,
                    transcript_id=raw.id,
                    source=TrackSource.MIC,
                    start_ms=n * 2000,
                    end_ms=n * 2000 + 1500,
                    text=text,
                )
            )
    return cid


def lines(client: TestClient, cid: uuid.UUID, headers: dict[str, str], script: str | None = None):  # noqa: ANN201
    params = {"script": script} if script else {}
    r = client.get(f"/conversations/{cid}/segments", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_roman_by_default_original_one_click_away_and_the_choice_remembered(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    cid = meeting(client, sessions, alice)
    counts = romanize_rules(cid, sessions, queue)
    assert counts["lines"] == 2 and counts["words"] == 10 and counts["glossary"] == 1

    roman = lines(client, cid, alice.headers, "roman")
    assert [s["script"] for s in roman] == ["roman", "roman"]
    assert "meeting" in roman[0]["text"].split() and "AePS" in roman[0]["text"].split()
    assert not any("ऀ" <= ch <= "ॿ" for s in roman for ch in s["text"])
    original = lines(client, cid, alice.headers)
    assert [s["text"] for s in original] == LINES
    assert [s["id"] for s in original] == [s["id"] for s in roman]  # citations jump alike

    state = client.get(f"/conversations/{cid}/scripts", headers=alice.headers).json()
    assert (state["lines"], state["roman"]["lines"], state["choice"]) == (2, 2, "roman")
    assert state["translation"] == "none"
    put = client.put(
        f"/conversations/{cid}/scripts/choice", json={"script": "original"}, headers=alice.headers
    )
    assert put.status_code == 200
    assert (
        client.get(f"/conversations/{cid}/scripts", headers=alice.headers).json()["choice"]
        == "original"
    )
    assert client.get(f"/conversations/{cid}/scripts", headers=bob.headers).status_code == 404
    assert (
        client.put(
            f"/conversations/{cid}/scripts/choice", json={"script": "roman"}, headers=bob.headers
        ).status_code
        == 404
    )

    # A corrected line: its old Roman text is never shown; romanize is queued again.
    first = original[0]["id"]
    fix = client.patch(
        f"/conversations/{cid}/segments/{first}", json={"text": "परसों की मीटिंग"},
        headers=alice.headers,
    )  # fmt: skip
    assert fix.status_code == 200, fix.text
    after = lines(client, cid, alice.headers, "roman")
    assert after[0]["text"] == "परसों की मीटिंग" and after[0]["script"] == "original"
    with sessions() as db:
        waiting = db.scalars(
            select(Job).where(Job.stage == ROMANIZE_STAGE, Job.conversation_id == cid)
        ).all()
        assert [j.status for j in waiting] == [JobStatus.PENDING]
        raw_texts = db.scalars(
            select(TranscriptSegment.text)
            .join(Transcript, Transcript.id == TranscriptSegment.transcript_id)
            .where(Transcript.conversation_id == cid, Transcript.kind == TranscriptKind.RAW_ASR)
            .order_by(TranscriptSegment.start_ms)
        ).all()
    assert list(raw_texts) == LINES  # raw never changes
    romanize_rules(cid, sessions, queue)
    assert lines(client, cid, alice.headers, "roman")[0]["script"] == "roman"


def test_the_indic_worker_gets_words_only_and_its_candidates_remake_the_view(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = meeting(client, sessions, alice)
    romanize_rules(cid, sessions, queue)
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN) == "created"
        queue.enqueue(TRANSLIT_STAGE, {"conversation_id": str(cid)}, session=db)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    # The transcription claim never takes a transliteration job.
    assert client.post("/worker/transcription/claim", headers=auth).status_code == 204
    claim = client.post(
        "/worker/transcription/claim", params={"stage": TRANSLIT_STAGE}, headers=auth
    )
    assert claim.status_code == 200, claim.text
    job = claim.json()
    words = client.get(
        f"/worker/transcription/jobs/{job['job_id']}/words",
        headers={**auth, "X-Lease-Token": job["lease_token"]},
    )
    assert words.status_code == 200
    got = words.json()["words"]
    assert basic("बात") in got and len(got) == len(set(got))
    assert not any(" " in w for w in got)  # words, never lines
    wrong = client.get(
        f"/worker/transcription/jobs/{job['job_id']}/words",
        headers={**auth, "X-Lease-Token": str(uuid.uuid4())},
    )
    assert wrong.status_code in (404, 409)

    sent = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/transliteration",
        json={
            "lease_token": job["lease_token"],
            "model": "indicxlit-test",
            "candidates": {basic("बात"): ["baat"], basic("हुई"): ["hui"]},
        },
        headers=auth,
    )
    assert sent.status_code == 202, sent.text
    roman = lines(client, cid, alice.headers, "roman")
    assert roman[0]["text"].endswith("baat hui")
    state = client.get(f"/conversations/{cid}/scripts", headers=alice.headers).json()
    assert state["roman"]["converter"].startswith("indicxlit-test+")
    with sessions() as db:
        assert db.get(Job, uuid.UUID(job["job_id"])).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]


def test_english_only_on_request_labelled_and_searchable(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = meeting(client, sessions, alice)
    romanize_rules(cid, sessions, queue)
    assert lines(client, cid, alice.headers, "english")[0]["script"] == "original"  # not made yet

    asked = client.post(f"/conversations/{cid}/translation", headers=alice.headers)
    assert asked.status_code == 202 and asked.json()["job_id"]
    again = client.post(f"/conversations/{cid}/translation", headers=alice.headers)
    assert again.json()["job_id"] is None  # one waiting request is enough
    state = client.get(f"/conversations/{cid}/scripts", headers=alice.headers).json()
    assert state["translation"] == "waiting"

    reply = {
        "lines": [
            {"ref": "S1", "text": "Yesterday's meeting discussed AePS."},
            {"ref": "S9", "text": "Invented line."},  # never shown to the model: dropped
        ]
    }
    gateway, _, store = fake_gateway([json.dumps(reply)])
    counts = translate_transcript(cid, sessions, gateway, 4000, queue)
    assert counts == {"lines": 2, "translated": 1}
    [snapshot] = store.snapshots
    assert snapshot.purpose == "transcript.translate"
    english = lines(client, cid, alice.headers, "english")
    assert english[0]["text"] == "Yesterday's meeting discussed AePS."
    assert english[0]["script"] == "english"
    assert english[1]["script"] == "original"  # not translated: shown as it was

    index(sessions, cid)
    for q in ("yesterday", "meeting"):  # English and Roman words find the Devanagari line
        body = client.get("/search", params={"q": q}, headers=alice.headers).json()
        assert {r["conversation_id"] for r in body["results"]} == {str(cid)}, q
        assert english[0]["id"] in body["results"][0]["segment_ids"]
    with sessions() as db:
        assert db.scalar(
            select(Job.id).where(Job.stage == TRANSLATE_STAGE, Job.conversation_id == cid)
        )
