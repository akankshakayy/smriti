"""Echo removal in online meetings, on a synthetic echo fixture.

The fixture: two different "voices" (noise bursts at a syllable rate). The
system track has the remote voice; the mic has the local voice plus the remote
one played through the speakers: 120 ms later, room-filtered, 9 dB down, with
background noise. Remote only: 0-6 s, 12-14 s, 17-20 s. Local only: 7-11 s.
Both at once: 14-16 s.
"""

import io
import json
import logging
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import LocalFileStorage
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord
from smriti_worker.diarization import SpeakerTurn
from smriti_worker.diarize import ECHO, ME, diarize_conversation, mic_turns
from smriti_worker.echo import EchoConfig, EchoRegion, envelope, find_echo
from smriti_worker.transcribe import transcribe_conversation

SR = 16_000
SECONDS = 20
REMOTE = [(0, 6), (12, 16), (17, 20)]
LOCAL = [(7, 11), (14, 16)]
ECHO_ONLY = [(0, 6), (12, 14), (17, 20)]
DOUBLE_TALK = [(14, 16)]


def voice(seed: int, spans: list[tuple[float, float]]) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros(SECONDS * SR)
    t = 0.0
    while t < SECONDS:
        duration, gap = rng.uniform(0.08, 0.3), rng.uniform(0.03, 0.2)
        if any(a <= t < b for a, b in spans):
            i, j = int(t * SR), min(len(out), int((t + duration) * SR))
            burst = rng.normal(0, 1, j - i) * np.hanning(j - i) * rng.uniform(0.3, 1.0)
            out[i:j] += np.convolve(burst, np.ones(4) / 4, mode="same")
        t += duration + gap
    return out * 0.2


def fixture(*, with_echo: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """(mic, system) samples."""
    remote, local = voice(1, REMOTE), voice(2, LOCAL)
    room = np.exp(-np.arange(int(0.05 * SR)) / (0.01 * SR))
    room /= np.sqrt((room**2).sum())
    delay = int(0.12 * SR)
    played = np.zeros_like(remote)
    played[delay:] = np.convolve(remote, room)[: len(remote) - delay]
    noise = np.random.default_rng(9).normal(0, 0.002, len(remote))
    return local + (0.35 * played if with_echo else 0) + noise, remote


def wav(samples: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
    return buffer.getvalue()


def covered(regions: list[EchoRegion], spans: list[tuple[float, float]]) -> float:
    """Seconds of `spans` inside the regions."""
    return sum(
        max(0.0, min(r.end_ms / 1000, b) - max(r.start_ms / 1000, a))
        for r in regions
        for a, b in spans
    )


def total(spans: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in spans)


# --- detection ---------------------------------------------------------------------


def test_finds_the_echo_and_keeps_local_and_overlapping_speech() -> None:
    mic, system = fixture()

    analysis = find_echo(envelope(mic), envelope(system), EchoConfig())

    assert analysis.delay_ms == 120
    assert covered(analysis.regions, ECHO_ONLY) >= 0.9 * total(ECHO_ONLY)
    assert covered(analysis.regions, [(7, 11)]) == 0  # the local person alone
    assert covered(analysis.regions, DOUBLE_TALK) <= 0.1 * total(DOUBLE_TALK)
    assert all(r.score >= 0.8 for r in analysis.regions)


def test_no_echo_with_headphones() -> None:
    mic, system = fixture(with_echo=False)

    assert find_echo(envelope(mic), envelope(system), EchoConfig()).regions == []


def test_nothing_to_compare_with_a_silent_system_track() -> None:
    mic, _ = fixture()

    analysis = find_echo(envelope(mic), envelope(np.zeros_like(mic)), EchoConfig())

    assert (analysis.delay_ms, analysis.regions) == (None, [])


def test_the_threshold_is_configurable() -> None:
    mic, system = fixture()

    strict = find_echo(envelope(mic), envelope(system), EchoConfig(threshold=0.99))
    loose = find_echo(envelope(mic), envelope(system), EchoConfig(threshold=0.6))

    assert strict.regions == []
    assert covered(loose.regions, DOUBLE_TALK) > 0  # too loose: eats overlapping speech


def test_mic_turns_cover_the_track() -> None:
    turns = mic_turns(10_000, [EchoRegion(1_000, 3_000, 0.9), EchoRegion(5_000, 6_000, 0.95)])

    assert turns == [
        SpeakerTurn(0, 1_000, ME),
        SpeakerTurn(1_000, 3_000, ECHO),
        SpeakerTurn(3_000, 5_000, ME),
        SpeakerTurn(5_000, 6_000, ECHO),
        SpeakerTurn(6_000, 10_000, ME),
    ]


# --- through the diarize stage -----------------------------------------------------

MIC, SYSTEM = fixture()
MIC_WAV, SYSTEM_WAV = wav(MIC), wav(SYSTEM)


def w(start: float, end: float, text: str) -> AsrWord:
    return AsrWord(int(start * 1000), int(end * 1000), text, 0.9)


def seg(words: list[AsrWord]) -> AsrSegment:
    text = "".join(x.word for x in words).strip()
    return AsrSegment(words[0].start_ms, words[-1].end_ms, text, None, -0.2, 0.01, words)


ASR = {
    # What Whisper would hear on the mic: the remote side again, then the local person.
    MIC_WAV: AsrResult("hi", 0.9, SECONDS * 1000, [
        seg([w(1.2, 1.8, " Budget"), w(1.9, 2.6, " final"), w(2.7, 3.4, " hai?")]),  # echo
        seg([w(4.6, 5.2, " Vendor"), w(5.3, 5.9, " signed."),  # echo, then the local reply
             w(7.2, 7.8, " Main"), w(7.9, 8.6, " deck"), w(8.7, 9.6, " bhejungi.")]),
        seg([w(9.8, 10.8, " Friday tak.")]),  # local
    ]),
    SYSTEM_WAV: AsrResult("hi", 0.9, SECONDS * 1000, [
        seg([w(1.1, 1.7, " Budget"), w(1.8, 2.5, " final"), w(2.6, 3.3, " hai?")]),
        seg([w(4.5, 5.1, " Vendor"), w(5.2, 5.8, " signed.")]),
    ]),
}  # fmt: skip


class FakeTranscriber:
    model_name = "fake-asr:test"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        return ASR[audio.read()]


class FakeDiarizer:
    model_name = "fake-diarizer:test"

    def __init__(self) -> None:
        self.tracks: list[bytes] = []

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        data = audio.read()
        self.tracks.append(data)
        return [SpeakerTurn(0, SECONDS * 1000, 0)]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def online_meeting(sessions: sessionmaker[Session], storage: LocalFileStorage) -> uuid.UUID:
    with sessions.begin() as session:
        owner = create_local_user(session, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        conversation = Conversation(
            title="Vendor call", owner_id=owner.id, meeting_type=MeetingType.ONLINE,
            recording_completed_at=datetime.now(UTC),
        )  # fmt: skip
        session.add(conversation)
        session.flush()
        for source, data in ((TrackSource.MIC, MIC_WAV), (TrackSource.SYSTEM, SYSTEM_WAV)):
            key = f"conversations/{conversation.id}/audio/{source.value}.wav"
            storage.save(key, data)
            session.add(
                AudioTrack(
                    conversation_id=conversation.id, source=source, storage_key=key,
                    content_type="audio/wav", size_bytes=len(data), sha256="0" * 64,
                )
            )  # fmt: skip
        return conversation.id


def lines(session: Session, transcript_id: uuid.UUID) -> list[tuple[str, str | None, str]]:
    segments = session.scalars(
        select(TranscriptSegment)
        .where(TranscriptSegment.transcript_id == transcript_id)
        .order_by(TranscriptSegment.start_ms, TranscriptSegment.source)
    )
    return [(s.source.value, s.speaker_label, s.text) for s in segments]  # type: ignore[union-attr]


@pytest.mark.integration
def test_online_meeting_drops_mic_echo_and_labels_the_mic_me(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    conversation_id = online_meeting(sessions, storage)
    raw_id = transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)
    assert raw_id is not None
    with sessions() as session:
        raw_before = lines(session, raw_id)
    diarizer = FakeDiarizer()

    with caplog.at_level(logging.INFO, logger="smriti_worker.diarize"):
        diarized = diarize_conversation(
            conversation_id, sessions, storage, diarizer, queue, EchoConfig()
        )

    assert diarized is not None
    with sessions() as session:
        assert lines(session, raw_id) == raw_before  # rule 2: raw keeps the echo
        result = lines(session, diarized)
        version = session.get(Transcript, diarized)
        audit = session.scalars(select(AuditLog).where(AuditLog.resource_id == str(diarized))).one()
    # Each remote line once, from the system track; the local person is "Me".
    assert result == [
        ("system", "Speaker 1", "Budget final hai?"),
        ("system", "Speaker 1", "Vendor signed."),
        ("mic", "Me", "Main deck bhejungi."),
        ("mic", "Me", "Friday tak."),
    ]
    assert diarizer.tracks == [SYSTEM_WAV]  # the mic is not diarized
    assert version is not None and version.kind == TranscriptKind.DIARIZED

    record = json.loads(storage.open(version.raw_output_key).read())  # type: ignore[arg-type]
    echo = record["echo"]
    assert echo["delay_ms"] == 120
    assert [r["text"] for r in echo["removed"]] == ["Budget final hai?", "Vendor signed."]
    assert echo["removed_ms"] == (3400 - 1200) + (5900 - 4600)
    assert audit.details["echo_removed_ms"] == echo["removed_ms"]
    assert "removed 3.5 s of mic echo (2 piece(s); echo delay 120 ms)" in caplog.text


@pytest.mark.integration
def test_echo_removal_can_be_switched_off(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    conversation_id = online_meeting(sessions, storage)
    transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)

    diarized = diarize_conversation(
        conversation_id, sessions, storage, FakeDiarizer(), queue, EchoConfig(enabled=False)
    )

    with sessions() as session:
        mic = [line for line in lines(session, diarized) if line[0] == "mic"]  # type: ignore[arg-type]
    assert [label for _, label, _ in mic] == ["Me", "Me", "Me"]
    assert mic[0][2] == "Budget final hai?"  # kept: nothing removed


def test_defaults_match_the_settings() -> None:
    from smriti_backend.settings import Settings

    assert EchoConfig.from_settings(Settings()) == EchoConfig()
