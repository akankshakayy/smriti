"""Plan 18.9: short spoken commands understood by rules, in any script."""

import threading
import uuid

import pytest

from smriti_backend.voice.broker import CommandBroker
from smriti_backend.voice.intents import Expect, Intent, clean_name, understand


@pytest.mark.parametrize(
    ("text", "expect", "intent", "slots"),
    [
        ("हाँ", Expect.YES_NO, Intent.YES, {}),
        ("haan ji", Expect.YES_NO, Intent.YES, {}),
        ("Yes, please", Expect.YES_NO, Intent.YES, {}),
        ("ठीक है", Expect.YES_NO, Intent.YES, {}),
        ("नहीं", Expect.YES_NO, Intent.NO, {}),
        ("nahi rehne do", Expect.YES_NO, Intent.NO, {}),
        ("cancel", Expect.YES_NO, Intent.CANCEL, {}),
        ("umm", Expect.YES_NO, Intent.UNCLEAR, {}),
        ("recording band karo", Expect.NOTHING, Intent.STOP_RECORDING, {}),
        ("रिकॉर्डिंग शुरू करो", Expect.NOTHING, Intent.START_RECORDING, {}),
        ("start recording, we are online", Expect.NOTHING, Intent.START_RECORDING,
         {"meeting_type": "online"}),
        ("The name is Budget review", Expect.MEETING_NAME, Intent.MEETING_NAME,
         {"name": "Budget review"}),
        ("मीटिंग का नाम है टीम मीटिंग", Expect.MEETING_NAME, Intent.MEETING_NAME,
         {"name": "टीम मीटिंग"}),
        ("कमरे में", Expect.MEETING_TYPE, Intent.MEETING_TYPE, {"meeting_type": "in_room"}),
        ("room mein", Expect.MEETING_TYPE, Intent.MEETING_TYPE, {"meeting_type": "in_room"}),
        ("online call hai", Expect.MEETING_TYPE, Intent.MEETING_TYPE, {"meeting_type": "online"}),
        ("pata nahi", Expect.MEETING_TYPE, Intent.UNCLEAR, {}),
        ("open my action points", Expect.NOTHING, Intent.ASSISTANT, {}),
        ("मेरे एक्शन पॉइंट्स खोलो", Expect.NOTHING, Intent.ASSISTANT, {}),
        ("dobara bolo", Expect.NOTHING, Intent.REPEAT, {}),
        ("", Expect.NOTHING, Intent.UNCLEAR, {}),
    ],
)  # fmt: skip
def test_understand(text: str, expect: Expect, intent: Intent, slots: dict) -> None:
    heard = understand(text, expect)
    assert heard.intent == intent
    assert heard.slots == slots


def test_during_a_recording_only_smriti_stop_recording_counts() -> None:
    for said in ("Smriti, stop recording", "स्मृति रिकॉर्डिंग बंद करो", "smriti recording band karo"):
        assert understand(said, recording=True).intent == Intent.STOP_RECORDING
    for said in ("stop recording", "smriti open my action points", "haan", "delete everything"):
        heard = understand(said, recording=True)
        assert heard.intent == Intent.IGNORED and heard.text == ""


def test_what_the_recognizer_really_writes_for_smriti_and_no() -> None:
    """Measured on the R730 (18.8): "Smriti" spelled as letters, "No" as nine."""
    assert understand("एस एम रीति स्टॉप रिकॉर्डिंग", recording=True).intent == Intent.STOP_RECORDING
    assert understand("हम रीति से रिकॉर्डिंग बंद करो", recording=True).intent == Intent.IGNORED
    assert understand("नौ", Expect.YES_NO).intent == Intent.NO
    assert understand("नौ", Expect.MEETING_NAME).intent == Intent.MEETING_NAME
    assert understand("नौ लोग", Expect.YES_NO).intent == Intent.UNCLEAR
    # "Yes" once heard as "cash": never guessed as a yes, Smriti asks again.
    assert understand("कैश", Expect.YES_NO).intent == Intent.UNCLEAR


def test_a_name_is_kept_as_said() -> None:
    assert clean_name("naam hai Sprint planning.") == "Sprint planning"
    assert clean_name("Weekly sync") == "Weekly sync"


def test_the_broker_hands_audio_over_once_and_keeps_none() -> None:
    broker, org, other = CommandBroker(), uuid.uuid4(), uuid.uuid4()
    cmd = broker.submit(org, b"\x01\x00" * 100)
    assert broker.claim(other, 0.01) is None  # another organization's recognizer
    got = broker.claim(org, 0.01)
    assert got is cmd and broker.take_audio(got) == b"\x01\x00" * 100
    assert cmd.audio is None and broker.take_audio(got) == b""
    assert not broker.finish(cmd.id, other, text="x")  # not its command
    threading.Timer(0.05, lambda: broker.finish(cmd.id, org, text="haan", recognize_ms=5)).start()
    done = broker.wait(cmd, 2)
    assert done.text == "haan" and done.recognize_ms == 5
    assert broker.alive(org, 60)
    assert broker.alive(other, 60)  # it asked, even though it got nothing


def test_a_command_nobody_took_is_withdrawn_and_its_audio_dropped() -> None:
    broker, org = CommandBroker(), uuid.uuid4()
    cmd = broker.wait(broker.submit(org, b"\x00\x00" * 10), 0.01)
    assert cmd.error == "timeout" and cmd.audio is None
    assert broker.claim(org, 0.01) is None and broker.waiting() == 0
