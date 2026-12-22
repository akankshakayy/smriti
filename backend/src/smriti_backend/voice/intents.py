"""Understanding short spoken commands (plan 18.9): rules, no LLM, any script.

The recognizer's text (Devanagari, Roman or mixed) is romanized with `textnorm` and
matched word by word, tolerating spelling ("rikording" ~ "recording"). Only the few
commands of the voice dialogue are understood here, quickly: yes, no, cancel, repeat,
start or stop a recording, in the room or online, and the meeting's name when it was
asked for. Anything else goes to the Smriti Assistant as typed text would (`assistant`);
text with no words is `unclear`, and the app asks again.

During a recording (`recording=True`) only "Smriti, stop recording" counts: the word
Smriti and a stop word and the word recording; everything else is ignored, never sent on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from rapidfuzz import fuzz

from smriti_backend import textnorm


class Expect(StrEnum):
    """What the app just asked, so a short answer can be read right."""

    NOTHING = "nothing"
    YES_NO = "yes_no"  # "Do you want to start recording?", a confirmation
    MEETING_NAME = "meeting_name"
    MEETING_TYPE = "meeting_type"  # in the room or online


class Intent(StrEnum):
    YES = "yes"
    NO = "no"
    CANCEL = "cancel"
    REPEAT = "repeat"
    START_RECORDING = "start_recording"
    STOP_RECORDING = "stop_recording"
    MEETING_TYPE = "meeting_type"
    MEETING_NAME = "meeting_name"
    ASSISTANT = "assistant"  # anything else: the assistant plans it like a typed message
    UNCLEAR = "unclear"
    IGNORED = "ignored"  # during a recording, anything but "Smriti, stop recording"


@dataclass
class Heard:
    intent: Intent
    slots: dict[str, str] = field(default_factory=dict)
    text: str = ""


def _keys(*phrases: str) -> set[str]:
    return {k for p in phrases for k in _words(p)}


def _words(text: str) -> list[str]:
    return [w for w in textnorm.romanized(text).split() if w]


YES = _keys(
    "yes yeah yep ok okay sure correct right haan han ha haanji ji hanji theek thik sahi bilkul",
    "हाँ हां जी हांजी ठीक सही बिल्कुल ज़रूर जरूर ओके यस",
)
NO = _keys("no nope nahi nahin na mat", "नहीं नही ना मत नो")
CANCEL = _keys("cancel nevermind chhodo chodo rehne rahne band", "कैंसल छोड़ो रहने")
REPEAT = _keys("repeat again dobara phirse dubara", "दोबारा दुबारा रिपीट")
STOP = _keys("stop end finish band roko rok khatam bas", "स्टॉप बंद रोको रोक ख़त्म खत्म बस")
START = _keys("start begin shuru chalu chalao", "स्टार्ट शुरू चालू")
RECORD = _keys("recording record rikording", "रिकॉर्डिंग रिकॉर्ड")
WAKE = _keys("smriti", "स्मृति")
ROOM = _keys("room kamra kamre office yahan yahin here person", "रूम कमरे कमरा ऑफिस यहाँ यहीं")
ONLINE = _keys("online call teams meet zoom video phone", "ऑनलाइन कॉल टीम्स मीट ज़ूम वीडियो फ़ोन")
# Words before a name: "the name is X", "naam hai X", "called X", "X naam se".
NAME_LEAD = re.compile(
    r"^(?:(?:the\s+)?(?:meeting(?:'s)?\s+)?name\s+(?:is|will be)|call(?:ed)?\s+it|it'?s|"
    r"(?:meeting\s+ka\s+)?naam\s+(?:hai|rakho|rakh\s+do)|मीटिंग\s+का\s+नाम\s+है|नाम\s+है|नाम)\s*[:,-]?\s*",
    re.IGNORECASE,
)
SIMILAR = 82  # rapidfuzz ratio: a spelling variant of the same word
SPELLED_OUT = 85  # the same for joined words, a little stricter
# A plain English "No" is often written as the Hindi number "नौ" (nine). It counts only
# as the whole answer to a yes/no question; no changes nothing, so it is safe to read so.
NO_ALONE = _keys("नौ")


def _has(words: list[str], vocab: set[str]) -> bool:
    for w in words:
        if w in vocab:
            return True
        if len(w) >= 4 and any(len(v) >= 4 and fuzz.ratio(w, v) >= SIMILAR for v in vocab):
            return True
    return False


def _woken(words: list[str]) -> bool:
    """The word Smriti, also when the recognizer spelled its letters out
    ("एस एम रीति" = "S M riti"): neighbouring words are joined and compared."""
    return _has(words, WAKE) or any(
        fuzz.ratio("".join(words[i : i + n]), wake) >= SPELLED_OUT
        for wake in WAKE
        for n in (2, 3)
        for i in range(len(words) - n + 1)
    )


def _place(words: list[str]) -> str | None:
    room, online = _has(words, ROOM), _has(words, ONLINE)
    if room != online:
        return "in_room" if room else "online"
    return None


def clean_name(text: str) -> str:
    """The meeting's name as said, without "the name is" and end punctuation."""
    name = NAME_LEAD.sub("", text.strip()).strip(" .,!?।")
    return name[:120]


def understand(text: str, expect: Expect = Expect.NOTHING, *, recording: bool = False) -> Heard:
    words = _words(text)
    if recording:
        if _woken(words) and _has(words, STOP) and _has(words, RECORD):
            return Heard(Intent.STOP_RECORDING, text=text)
        return Heard(Intent.IGNORED)
    if not words:
        return Heard(Intent.UNCLEAR, text=text)
    short = len(words) <= 4
    if expect == Expect.YES_NO and len(words) == 1 and words[0] in NO_ALONE:
        return Heard(Intent.NO, text=text)
    if _has(words, STOP) and _has(words, RECORD) and not _has(words, START):
        return Heard(Intent.STOP_RECORDING, text=text)
    if _has(words, START) and _has(words, RECORD):
        slots = {}
        place = _place(words)
        if place:
            slots["meeting_type"] = place
        return Heard(Intent.START_RECORDING, slots, text)
    if expect == Expect.MEETING_NAME:
        if short and _has(words, CANCEL) and not _has(words, RECORD):
            return Heard(Intent.CANCEL, text=text)
        name = clean_name(text)
        return (
            Heard(Intent.MEETING_NAME, {"name": name}, text)
            if name
            else Heard(Intent.UNCLEAR, text=text)
        )
    if expect == Expect.MEETING_TYPE:
        place = _place(words)
        if place:
            return Heard(Intent.MEETING_TYPE, {"meeting_type": place}, text)
        if short and _has(words, CANCEL) and not _has(words, RECORD):
            return Heard(Intent.CANCEL, text=text)
        return Heard(Intent.UNCLEAR, text=text)  # "pata nahi": ask again
    if short:
        yes, no = _has(words, YES), _has(words, NO)
        if no and not yes:
            return Heard(Intent.NO, text=text)
        if yes and not no:
            return Heard(Intent.YES, text=text)
        if _has(words, CANCEL):
            return Heard(Intent.CANCEL, text=text)
        if _has(words, REPEAT):
            return Heard(Intent.REPEAT, text=text)
    if expect in (Expect.YES_NO, Expect.MEETING_TYPE):
        return Heard(Intent.UNCLEAR, text=text)  # an answer was asked for: ask again
    return Heard(Intent.ASSISTANT, text=text)
