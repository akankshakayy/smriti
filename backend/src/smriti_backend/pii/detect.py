"""Spoken and written PII in transcript text (plan task 6.2.1).

Numbers in speech arrive as words as often as digits: "चार पाँच सात ...",
"four five seven ...", "char paanch saat ...", "डबल नाइन ...", or digits split
into groups. Consecutive number words and digit groups (separated only by spaces
or light punctuation) are joined into one digit string, which is then classified:

- Aadhaar: 12 digits, not starting with 0 or 1, valid Verhoeff check digit;
- card: 13-19 digits with a valid Luhn check digit;
- phone: an Indian mobile number: 10 digits from 6-9, or with 0 / 91 in front;
- bank account: 9-18 digits, only next to a word like "account" or "खाता" (no
  checksum exists, so the word is the evidence);
- PAN: the written pattern AAAAA9999A (the 4th letter is the holder type).

Each match is a character span of the original text, so redaction is a view over
the untouched transcript. Pure functions: no database, fast enough for every line.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

DETECTOR_VERSION = 1


class PiiKind(StrEnum):
    AADHAAR = "aadhaar"
    PAN = "pan"
    ACCOUNT = "account"
    CARD = "card"
    PHONE = "phone"


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: PiiKind


# --- spoken digits --------------------------------------------------------------

_DIGIT_WORDS: dict[str, str] = {}
for digit, words in {
    "0": "zero shunya शून्य जीरो",
    "1": "one ek एक वन",
    "2": "two do दो टू",
    "3": "three teen tin तीन थ्री",
    "4": "four char chaar चार फोर",
    "5": "five paanch panch पांच पाच फाइव फाईव",
    "6": "six chhah chhe chah cheh छह छः छे छै सिक्स",
    "7": "seven saat सात सेवन",
    "8": "eight aath आठ एट",
    "9": "nine nau नौ नाइन नाईन",
}.items():
    for word in words.split():
        _DIGIT_WORDS[word] = digit
_REPEAT = {"double": 2, "triple": 3, "डबल": 2, "ट्रिपल": 3}
_DEVANAGARI_DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}

# Words (incl. Devanagari letters and signs, without the dandas) with their offsets.
_TOKEN = re.compile("[\\wऀ-ॣ०-ॿ]+")
# What may sit between the pieces of one spoken number.
_GAP = re.compile(r"^[\s,.\-/–]*$")
_PAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{3}[PCHFATBLJGpchfatbljg][A-Za-z]\d{4}[A-Za-z](?![A-Za-z0-9])"
)
_ACCOUNT_WORDS = (
    "account", "acount", "acct", "a/c", "khata", "khaata", "खाता", "खाते",
    "अकाउंट", "एकाउंट", "अकॉउंट", "bank", "बैंक",
)  # fmt: skip
_ACCOUNT_WINDOW = 40


def _norm(word: str) -> str:
    """Case, nukta and chandrabindu folded, so "पाँच" and "फ़ोर" match their lists."""
    word = unicodedata.normalize("NFD", word).replace("़", "")
    return unicodedata.normalize("NFC", word).replace("ँ", "ं").casefold()


def _digits_of(token: str) -> str | None:
    """The digits a token stands for, or None if it is not a number word."""
    plain = "".join(_DEVANAGARI_DIGITS.get(ch, ch) for ch in token)
    if plain.isascii() and plain.isdigit():
        return plain
    return _DIGIT_WORDS.get(_norm(token))


@dataclass(frozen=True)
class _Run:
    start: int
    end: int
    digits: str


def digit_runs(text: str) -> list[_Run]:
    """Maximal runs of number words and digit groups, joined into digit strings."""
    runs: list[_Run] = []
    current: list[tuple[int, int, str]] = []
    repeat = 1
    repeat_start: int | None = None  # where a "double"/"triple" began
    last_end = 0

    def close() -> None:
        if current:
            runs.append(_Run(current[0][0], current[-1][1], "".join(d for _, _, d in current)))
            current.clear()

    for match in _TOKEN.finditer(text):
        token = match.group()
        if current and not _GAP.match(text[last_end : match.start()]):
            close()
            repeat, repeat_start = 1, None
        multiplier = _REPEAT.get(_norm(token))
        if multiplier is not None:
            repeat, repeat_start = multiplier, match.start()
            last_end = match.end()
            continue
        digits = _digits_of(token)
        if digits is None:
            close()
            repeat, repeat_start = 1, None
            continue
        start = repeat_start if repeat_start is not None else match.start()
        current.append((start, match.end(), digits * repeat if len(digits) == 1 else digits))
        repeat, repeat_start = 1, None
        last_end = match.end()
    close()
    return runs


# --- checksums ------------------------------------------------------------------

_V_MUL = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]  # fmt: skip
_V_PERM = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]  # fmt: skip
_V_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(digits: str) -> bool:
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _V_MUL[check][_V_PERM[i % 8][int(ch)]]
    return check == 0


def verhoeff_check_digit(digits: str) -> str:
    """The digit that makes `digits` + it Verhoeff-valid (for building examples)."""
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _V_MUL[check][_V_PERM[(i + 1) % 8][int(ch)]]
    return str(_V_INV[check])


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


# --- classification -------------------------------------------------------------


def _near_account_word(text: str, start: int, end: int) -> bool:
    window = text[max(0, start - _ACCOUNT_WINDOW) : end + _ACCOUNT_WINDOW].casefold()
    return any(word in window for word in _ACCOUNT_WORDS)


def classify(digits: str, text: str, start: int, end: int) -> PiiKind | None:
    n = len(digits)
    if n == 12 and digits[0] not in "01" and verhoeff_valid(digits):
        return PiiKind.AADHAAR
    if 13 <= n <= 19 and luhn_valid(digits):
        return PiiKind.CARD
    if (
        (n == 10 and digits[0] in "6789")
        or (n == 11 and digits[0] == "0" and digits[1] in "6789")
        or (n == 12 and digits.startswith("91") and digits[2] in "6789")
    ):
        return PiiKind.PHONE
    if 9 <= n <= 18 and _near_account_word(text, start, end):
        return PiiKind.ACCOUNT
    return None


def detect(text: str) -> list[Span]:
    """Every PII span in `text`, in order, not overlapping."""
    spans = [Span(m.start(), m.end(), PiiKind.PAN) for m in _PAN.finditer(text)]
    for run in digit_runs(text):
        kind = classify(run.digits, text, run.start, run.end)
        if kind is not None:
            spans.append(Span(run.start, run.end, kind))
    spans.sort(key=lambda s: s.start)
    kept: list[Span] = []
    for span in spans:
        if not kept or span.start >= kept[-1].end:
            kept.append(span)
    return kept


def redact(text: str, spans: list[Span] | list[tuple[int, int, str]]) -> str:
    """`text` with each span replaced by a marker such as "[AADHAAR]"."""
    out, cursor = [], 0
    for span in sorted(
        (s if isinstance(s, Span) else Span(s[0], s[1], PiiKind(s[2])) for s in spans),
        key=lambda s: s.start,
    ):
        if span.start < cursor or span.end > len(text):
            continue  # stale or overlapping: never cut text in the middle
        out.append(text[cursor : span.start])
        out.append(f"[{span.kind.value.upper()}]")
        cursor = span.end
    out.append(text[cursor:])
    return "".join(out)
