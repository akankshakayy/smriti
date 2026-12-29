"""How a meeting was recorded and how well its labelled speech can be heard (plan
10.72): why speakers are hard to separate. Numbers, codec names and a browser family
only; nobody is named (P1 = most labelled speech).

- `recording`: how it arrived, container and codec, sampling, bit rate, and the kind of
  device the uploader was signed in on (from the sign-in's User-Agent, families only).
  The microphone and where it stood are not recorded anywhere.
- `blocks`: per labelled 5-minute block, the room's noise floor, and per person how loud
  their speech is, how far above the noise, and how much of it has no line at all.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.settings import Settings
from smriti_backend.storage import Storage

FRAME = 800  # 50 ms at 16 kHz


def device_family(agent: str | None) -> dict[str, str]:
    """Browser and system families of a User-Agent; never the string itself."""
    a = agent or ""
    system = next(
        (name for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                 ("Windows", "Windows"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"),
                                 ("Linux", "Linux")) if mark in a),
        "unknown",
    )  # fmt: skip
    browser = next(
        (name for mark, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                 ("CriOS/", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"))
         if mark in a),
        "unknown",
    )  # fmt: skip
    kind = "phone" if re.search(r"iPhone|Mobile", a) else "tablet" if "iPad" in a else "computer"
    return {"system": system, "browser": browser, "kind": kind if a else "unknown"}


def codec_facts(f: Any) -> dict[str, Any]:  # noqa: ANN401 - binary file
    import av

    with av.open(f) as container:
        s = next(x for x in container.streams if x.type == "audio")
        return {
            "container": container.format.name.split(",")[0],
            "codec": s.codec_context.name,
            "sample_rate": s.codec_context.sample_rate,
            "channels": s.codec_context.channels,
        }


def recording(db: Session, storage: Storage, cid: uuid.UUID) -> list[dict[str, Any]]:
    from smriti_backend.auth.models import RefreshToken
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.recordings.models import AudioTrack

    c = db.get(Conversation, cid)
    assert c is not None
    out = []
    for t in db.scalars(
        select(AudioTrack).where(AudioTrack.conversation_id == cid).order_by(AudioTrack.part)
    ):
        with storage.open(t.storage_key) as f:
            facts = codec_facts(f)
        # Every sign-in of the uploader that was open when the track arrived.
        agents = db.scalars(
            select(RefreshToken.user_agent)
            .where(
                RefreshToken.user_id == t.uploaded_by,
                RefreshToken.created_at <= t.created_at,
                RefreshToken.session_expires_at >= c.created_at,
            )
            .distinct()
        ).all()
        devices = {tuple(sorted(device_family(a).items())) for a in agents if a}
        out.append(
            {
                "source": t.source.value,
                "part": t.part,
                "capture": t.capture,
                "content_type": t.content_type.split(";")[0],
                "megabytes": round(t.size_bytes / 1e6, 1),
                **facts,
                "possible_devices": [dict(d) for d in sorted(devices)],
            }
        )
    return out


def frame_levels(pcm: np.ndarray) -> np.ndarray:
    """dBFS of every 50 ms."""
    n = len(pcm) // FRAME
    x = pcm[: n * FRAME].astype(np.float32).reshape(n, FRAME) / 32768.0
    return 20 * np.log10(np.maximum(np.sqrt((x * x).mean(axis=1)), 1e-6))


def high_share(pcm: np.ndarray) -> float:
    """Share of the energy above 3.4 kHz: little of it means a phone-like or far, dull
    recording."""
    if len(pcm) < 1024:
        return 0.0
    n = len(pcm) // 1024
    x = pcm[: n * 1024].astype(np.float32).reshape(n, 1024) * np.hanning(1024)
    power = (np.abs(np.fft.rfft(x, axis=1)) ** 2).sum(axis=0)
    return float(power[int(3400 / 16000 * 1024) :].sum() / max(power.sum(), 1e-9))


def bandwidth_hz(pcm: np.ndarray) -> int:
    """Up to which frequency speech stands at least 6 dB above the room's noise (250 Hz
    steps, at most 8000): about 3400 is a phone or Bluetooth microphone, 7000 or more a
    full one (10.77)."""
    n = len(pcm) // 1024
    if n < 20:
        return 0
    x = pcm[: n * 1024].astype(np.float32).reshape(n, 1024) * np.hanning(1024)
    power = np.abs(np.fft.rfft(x, axis=1)) ** 2
    level = power.sum(axis=1)
    speech = power[level >= np.percentile(level, 70)].mean(axis=0)
    noise = power[level <= np.percentile(level, 10)].mean(axis=0)
    top = 0
    for band in range(32):  # 16 bins of 15.6 Hz
        a, b = band * 16, band * 16 + 16
        if speech[a:b].sum() >= 4 * max(float(noise[a:b].sum()), 1e-6):
            top = (band + 1) * 250
    return top


def audio(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    conversation_id: uuid.UUID,
    number: int | None,
    requested_by: str | None = None,
) -> dict[str, Any] | None:
    from smriti_backend.conversations.models import TrackSource
    from smriti_worker import key_eval as k
    from smriti_worker.speakers import SpeakerAudio

    with sessions() as db:
        key = k._load(db, conversation_id, number)
        if key is None or not key.labelled:
            return None
        spans = [
            s
            for s in k.key_spans(key.lines, key.labelled, k._voiced(db))
            if s.kind in k.SCORED_KINDS and s.person
        ]
        _, segments = k._current_segments(db, conversation_id)
        reader = SpeakerAudio(db, storage, conversation_id)
        tracks = {src.value: reader.pcm(TrackSource(src)) for src in reader.tracks}
        facts = recording(db, storage, conversation_id)
        number, labelled = key.number, key.labelled
    seconds: dict[str, float] = defaultdict(float)
    for s in spans:
        seconds[s.person or ""] += (s.end_ms - s.start_ms) / 1000
    alias = {p: f"P{i + 1}" for i, p in enumerate(sorted(seconds, key=lambda p: -seconds[p]))}
    lines = defaultdict(list)
    for x in segments:
        if x.source is not None:
            lines[x.source.value].append((x.start_ms, x.end_ms))
    blocks = []
    for n in sorted({s.start_ms // k.BLOCK_MS for s in spans}):
        lo, hi = n * k.BLOCK_MS, (n + 1) * k.BLOCK_MS
        for source, pcm in tracks.items():
            here = [s for s in spans if s.source == source and lo <= s.start_ms < hi]
            if pcm is None or not here:
                continue
            per_ms = k.SAMPLE_RATE // 1000
            levels = frame_levels(pcm[lo * per_ms : hi * per_ms])
            noise = float(np.percentile(levels, 10)) if len(levels) else -120.0
            people = []
            for person in sorted({s.person or "" for s in here}, key=lambda p: alias[p]):
                own = [(s.start_ms, s.end_ms) for s in here if s.person == person]
                joined = np.concatenate([pcm[a * per_ms : b * per_ms] for a, b in own])
                got = frame_levels(joined)
                if not len(got):
                    continue
                loud = float(np.percentile(got, 70))
                missed = k.subtract(own, lines[source])
                quiet = [frame_levels(pcm[a * per_ms : b * per_ms]) for a, b in missed]
                quiet = [q for q in quiet if len(q)]
                people.append(
                    {
                        "person": alias[person],
                        "seconds": round(sum(b - a for a, b in own) / 1000, 1),
                        "level_dbfs": round(loud, 1),
                        "above_noise_db": round(loud - noise, 1),
                        "above_3400hz": round(high_share(joined), 3),
                        "missed_seconds": round(sum(b - a for a, b in missed) / 1000, 1),
                        "missed_level_dbfs": (
                            round(float(np.percentile(np.concatenate(quiet), 70)), 1)
                            if quiet
                            else None
                        ),
                    }
                )
            blocks.append(
                {
                    "from_minute": n * 5,
                    "source": source,
                    "noise_dbfs": round(noise, 1),
                    "speech_up_to_hz": bandwidth_hz(pcm[lo * per_ms : hi * per_ms]),
                    "people": people,
                }
            )
    result = {
        "key_number": number,
        "labelled_seconds": round(sum(b - a for a, b in labelled) / 1000),
        "recording": facts,
        "blocks": blocks,
    }
    k._log("AUDIO", result)
    k._store(sessions, conversation_id, number, "audio", result, requested_by)
    return result
