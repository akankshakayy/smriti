"""Labelling mode (plans 10.54-10.57): the answer key's draft, append-only versions with
who and when, conflicts, any number of speakers and guests, time-range file import,
permissions, audio clips and peaks, scoring/learning jobs, deletion. Synthetic only."""

import io
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.answer_key.models import AnswerKeyVersion
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import SpeakerName, TrackSource
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import LocalFileStorage, get_storage

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

RATE = 16_000


def wav(seconds: float) -> bytes:
    t = np.arange(int(seconds * RATE)) / RATE
    pcm = (8000 * np.sin(2 * np.pi * 300 * t) * (t > seconds / 2)).astype(np.int16)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session], tmp_path: Path
) -> dict[str, Any]:
    owner, editor, viewer, admin = (
        make_actor("owner"),
        make_actor("editor"),
        make_actor("viewer"),
        make_actor("root", Role.ADMIN),
    )
    lines = [(f"Speaker {i % 3 + 1}", f"line {i}") for i in range(6)]
    cid = meeting(sessions, owner, "Planning", 20, lines)
    store = LocalFileStorage(tmp_path / "storage")
    client.app.dependency_overrides[get_storage] = lambda: store  # type: ignore[attr-defined]
    key = f"conversations/{cid}/audio/mic.wav"
    store.save(key, wav(60))
    with sessions.begin() as db:
        db.add(
            AudioTrack(
                conversation_id=cid,
                source=TrackSource.MIC,
                storage_key=key,
                content_type="audio/wav",
                size_bytes=1,
                sha256="0" * 64,
            )
        )
        db.add(ConversationAccess(conversation_id=cid, user_id=editor.id, level=AccessLevel.EDITOR))
        db.add(ConversationAccess(conversation_id=cid, user_id=viewer.id, level=AccessLevel.VIEWER))
        db.add(
            SpeakerName(
                conversation_id=cid,
                speaker_label="Speaker 1",
                user_id=editor.id,
                display_name="editor",
            )
        )
    return {"cid": cid, "owner": owner, "editor": editor, "viewer": viewer, "admin": admin}


def url(cid: uuid.UUID, tail: str = "") -> str:
    return f"/conversations/{cid}/answer-key{tail}"


def many_speakers(owner: Actor, n: int) -> list[dict[str, Any]]:
    """n lines, each a different speaker: one person and n-1 guests."""
    out = [
        {
            "id": "a0",
            "source": "mic",
            "start_ms": 0,
            "end_ms": 1000,
            "speaker": {"kind": "person", "user_id": str(owner.id)},
            "text": "x",
        }
    ]
    for i in range(1, n):
        out.append(
            {
                "id": f"a{i}",
                "source": "mic",
                "start_ms": i * 1000,
                "end_ms": i * 1000 + 900,
                "speaker": {"kind": "guest", "guest": i},
            }
        )
    return out


def test_draft_carries_only_decided_names(client: TestClient, world: dict[str, Any]) -> None:
    r = client.get(url(world["cid"]), headers=world["owner"].headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["draft"] is True and body["number"] is None and len(body["lines"]) == 6
    kinds = {x["was"]: x["speaker"] for x in body["lines"]}
    assert kinds["Speaker 1"] == {"kind": "person", "user_id": str(world["editor"].id)}
    assert kinds["Speaker 2"] == {"kind": "none"}  # never a suggestion
    names = [p["name"] for p in body["people"]]
    assert names[:2] == sorted(names[:2])  # used-in-meeting people first
    assert {p["in_meeting"] for p in body["people"][:2]} == {True}
    assert body["sources"] == ["mic"]


def test_versions_any_number_of_speakers_and_conflict(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner, editor = world["cid"], world["owner"], world["editor"]
    lines = many_speakers(owner, 25)
    r = client.put(
        url(cid),
        json={"lines": lines, "labelled": [[0, 25000]], "base_number": None},
        headers=owner.headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["number"] == 1
    # The editor still on "no version" is told someone saved meanwhile.
    stale = client.put(url(cid), json={"lines": lines, "base_number": None}, headers=editor.headers)
    assert stale.status_code == 409
    r2 = client.put(
        url(cid),
        json={"lines": lines[:3], "labelled": [[0, 2000], [1500, 3000]], "base_number": 1},
        headers=editor.headers,
    )
    assert r2.status_code == 200 and r2.json()["number"] == 2
    got = client.get(url(cid), headers=owner.headers).json()
    assert got["number"] == 2 and got["created_by"] == "editor" and got["labelled"] == [[0, 3000]]
    versions = client.get(url(cid, "/versions"), headers=owner.headers).json()
    assert [v["number"] for v in versions] == [2, 1]
    assert versions[1]["lines"] == 25
    with sessions() as db:
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "answer_key", AuditLog.action == "edit"
            )
        ).all()
        assert audit and all("text" not in str(a.details) for a in audit)
        assert max(a.details["guests"] for a in audit) == 24
        # Append-only: a saved version cannot be changed.
        with pytest.raises(DBAPIError):
            db.execute(text("UPDATE answer_key_versions SET source = 'x'"))
            db.flush()


def test_bad_keys_are_refused(
    client: TestClient, world: dict[str, Any], make_actor: MakeActor
) -> None:
    cid, owner = world["cid"], world["owner"]
    base = {"id": "a", "source": "mic", "start_ms": 100, "end_ms": 50, "speaker": {"kind": "none"}}
    assert client.put(url(cid), json={"lines": [base]}, headers=owner.headers).status_code == 422
    good = {**base, "end_ms": 200}
    twice = client.put(url(cid), json={"lines": [good, good]}, headers=owner.headers)
    assert twice.status_code == 422
    nobody = {**good, "speaker": {"kind": "person", "user_id": str(uuid.uuid4())}}
    assert client.put(url(cid), json={"lines": [nobody]}, headers=owner.headers).status_code == 422


def test_only_owner_and_editors(client: TestClient, world: dict[str, Any]) -> None:
    cid = world["cid"]
    assert client.get(url(cid), headers=world["viewer"].headers).status_code == 403
    # Admins get no meeting content by role.
    assert client.get(url(cid), headers=world["admin"].headers).status_code == 404
    q = "/audio?source=mic&start_ms=0&end_ms=1000"
    assert client.get(url(cid, q), headers=world["viewer"].headers).status_code == 403


def test_import_time_ranges(client: TestClient, world: dict[str, Any]) -> None:
    cid, owner = world["cid"], world["owner"]
    data = (
        "start,end,person\n"
        "0:00,0:05.5,editor\n"
        "5.5,9,Priya\n"
        "9,12,Guest 1\n"
        "12,13,overlap\n"
        "13,14,unsure\n"
        "0:00:14,0:00:20,priya\n"
    )
    r = client.post(
        url(cid, "/import"), files={"file": ("k.csv", data.encode())}, headers=owner.headers
    )
    assert r.status_code == 200, r.text
    key = client.get(url(cid), headers=owner.headers).json()
    assert key["source"] == "file" and key["labelled"] == [[0, 20000]]
    sp = [x["speaker"] for x in key["lines"]]
    assert sp[0] == {"kind": "person", "user_id": str(world["editor"].id)}
    # Guest 1 is taken by the file, so the unknown name Priya becomes guest 2, twice.
    assert sp[1] == {"kind": "guest", "guest": 2} and sp[5] == sp[1]
    assert sp[2] == {"kind": "guest", "guest": 1}
    assert sp[3]["kind"] == "overlap" and sp[4]["kind"] == "unsure"
    bad = client.post(
        url(cid, "/import"), files={"file": ("k.csv", b"5,1,x\n")}, headers=owner.headers
    )
    assert bad.status_code == 422


def test_clip_and_peaks(client: TestClient, world: dict[str, Any]) -> None:
    cid, owner = world["cid"], world["owner"]
    r = client.get(url(cid, "/audio?source=mic&start_ms=10000&end_ms=12500"), headers=owner.headers)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(r.content)) as w:
        assert w.getframerate() == RATE and abs(w.getnframes() - 2.5 * RATE) < RATE * 0.05
    p = client.get(
        url(cid, "/peaks?source=mic&start_ms=20000&end_ms=40000&bins=20"), headers=owner.headers
    ).json()
    assert len(p["peaks"]) == 20
    assert max(p["peaks"][:10]) < 0.01 < min(p["peaks"][11:])  # silent, then the tone at 30 s
    too_long = url(cid, "/audio?source=mic&start_ms=0&end_ms=400000")
    assert client.get(too_long, headers=owner.headers).status_code == 422
    assert (
        client.get(
            url(cid, "/audio?source=system&start_ms=0&end_ms=10"), headers=owner.headers
        ).status_code
        == 404
    )


def test_score_and_learn_need_a_labelled_stretch(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner = world["cid"], world["owner"]
    assert client.post(url(cid, "/score"), headers=owner.headers).status_code == 409
    client.put(
        url(cid),
        json={"lines": many_speakers(owner, 3), "labelled": [[0, 3000]]},
        headers=owner.headers,
    )
    assert client.post(url(cid, "/score"), headers=owner.headers).json() == {"queued": ["key_eval"]}
    assert client.post(url(cid, "/score"), headers=owner.headers).json() == {"queued": []}
    # 10.71: one run at a time, and its state is always visible.
    assert client.post(url(cid, "/learn"), headers=owner.headers).json() == {"queued": []}
    [run] = client.get(url(cid, "/runs"), headers=owner.headers).json()
    assert run["state"] == "waiting" and run["kind"] == "score" and not run["automatic"]
    from smriti_backend.jobs.progress import report

    with sessions.begin() as db:
        job = db.scalars(select(Job).where(Job.stage == "key_eval")).one()
        job.transition(JobStatus.RUNNING)
        job.started_at = job.first_started_at = datetime.now(UTC)
    report(sessions, "key_eval", cid, "matching", 3, 3)
    [run] = client.get(url(cid, "/runs"), headers=owner.headers).json()
    assert run["state"] == "running" and run["started_at"]
    assert (run["step"], run["done"], run["total"]) == ("matching", 3, 3)
    with sessions.begin() as db:
        job = db.scalars(select(Job).where(Job.stage == "key_eval")).one()
        job.transition(JobStatus.FAILED)
        job.finished_at = datetime.now(UTC)
        job.last_error = "Traceback: a line of the meeting\nFileNotFoundError: /data/x.wav"
    [run] = client.get(url(cid, "/runs"), headers=owner.headers).json()
    assert run["state"] == "failed" and run["duration_seconds"] is not None
    assert run["reason"] == "The meeting's audio could not be read."  # no raw error
    learn = client.post(url(cid, "/learn"), headers=owner.headers).json()
    assert learn == {"queued": ["learn_from_key"]}
    with sessions() as db:
        jobs = db.scalars(select(Job).where(Job.conversation_id == cid)).all()
        stages = {j.stage: j.payload for j in jobs}
        assert stages["key_eval"]["key_number"] == 1
    assert client.get(url(cid, "/scores"), headers=owner.headers).json() == []


def test_deleting_the_meeting_deletes_its_keys(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner = world["cid"], world["owner"]
    client.put(url(cid), json={"lines": many_speakers(owner, 2)}, headers=owner.headers)
    r = client.post(
        f"/conversations/{cid}/delete", json={"confirm_title": "Planning"}, headers=owner.headers
    )
    assert r.status_code == 200, r.text
    with sessions() as db:
        assert db.scalar(select(AnswerKeyVersion.id)) is None
