"""Golden tests for spoken PII detection (plan 6.2.1), in Hindi, English and
Hinglish. All numbers are synthetic (valid checksums built here, not real ones)."""

import pytest

from smriti_backend.pii.detect import (
    PiiKind,
    detect,
    luhn_valid,
    redact,
    verhoeff_check_digit,
    verhoeff_valid,
)

AADHAAR = "23456789012" + verhoeff_check_digit("23456789012")  # synthetic, valid
HI = {"0": "शून्य", "1": "एक", "2": "दो", "3": "तीन", "4": "चार", "5": "पाँच", "6": "छह",
      "7": "सात", "8": "आठ", "9": "नौ"}  # fmt: skip
EN = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six",
      "7": "seven", "8": "eight", "9": "nine"}  # fmt: skip
ROMAN = {"0": "shunya", "1": "ek", "2": "do", "3": "teen", "4": "char", "5": "paanch",
         "6": "chhe", "7": "saat", "8": "aath", "9": "nau"}  # fmt: skip


def spoken(digits: str, words: dict[str, str]) -> str:
    return " ".join(words[d] for d in digits)


GOLDEN: list[tuple[str, str]] = [
    # Aadhaar: spoken in Hindi, English and Roman Hindi, and written in groups.
    (f"मेरा आधार नंबर है {spoken(AADHAAR, HI)} ठीक है", "मेरा आधार नंबर है [AADHAAR] ठीक है"),
    (f"my aadhaar is {spoken(AADHAAR, EN)}, please note", "my aadhaar is [AADHAAR], please note"),
    (f"aadhaar {spoken(AADHAAR, ROMAN)} hai", "aadhaar [AADHAAR] hai"),
    (f"Aadhaar: {AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]}.", "Aadhaar: [AADHAAR]."),
    (f"आधार {''.join(chr(0x0966 + int(d)) for d in AADHAAR)} है", "आधार [AADHAAR] है"),
    # Phone: spoken with "double", in Devanagari-written English, with +91.
    ("मेरा नंबर डबल नाइन आठ सात छह पाँच चार तीन दो एक है", "मेरा नंबर [PHONE] है"),
    ("call me on nine eight seven six five four three two one zero tomorrow",
     "call me on [PHONE] tomorrow"),
    ("whatsapp karo 91 98765 43210 pe", "whatsapp karo [PHONE] pe"),
    ("फोन नंबर 9876543210 पर भेज दो", "फोन नंबर [PHONE] पर भेज दो"),
    # Card (Luhn), PAN (written), account (needs the word "account" / "खाता").
    ("card number 4111 1111 1111 1111 expiry next year", "card number [CARD] expiry next year"),
    ("PAN है ABCPE1234F, उसी से फाइल होगा", "PAN है [PAN], उसी से फाइल होगा"),
    ("khata number 123456789012 hai SBI mein", "khata number [ACCOUNT] hai SBI mein"),
    ("मेरा खाता संख्या एक दो तीन चार पाँच छह सात आठ नौ है",
     "मेरा खाता संख्या [ACCOUNT] है"),
    ("account no. 50100 23456 789 for the refund", "account no. [ACCOUNT] for the refund"),
]  # fmt: skip

NOT_PII = [
    "the budget is 4500000 rupees and 2026 targets",  # amount, year
    "do teen din mein report bhejo",  # "two three days": a short run
    "मीटिंग दो बजे है, कमरा नंबर 304",  # time, room
    "the meeting is on 22 11 2026 at 10 30",  # a date and a time
    f"aadhaar {AADHAAR[:-1]}{(int(AADHAAR[-1]) + 1) % 10} galat hai",  # bad checksum
    "card 4111 1111 1111 1112 declined",  # bad Luhn
    "order id 123456789012 shipped",  # 12 digits, no account word, not Aadhaar
    "ABCDE1234F is not a PAN holder type",  # 4th letter D is not a holder type
    "DMT ka target 1500 transactions per day",
]


def test_the_synthetic_numbers_have_valid_checksums() -> None:
    assert verhoeff_valid(AADHAAR) and not verhoeff_valid(AADHAAR[:-1] + "0")
    assert luhn_valid("4111111111111111") and not luhn_valid("4111111111111112")


@pytest.mark.parametrize(("text", "expected"), GOLDEN)
def test_golden_examples_are_redacted(text: str, expected: str) -> None:
    assert redact(text, detect(text)) == expected


@pytest.mark.parametrize("text", NOT_PII)
def test_ordinary_numbers_are_left_alone(text: str) -> None:
    assert detect(text) == [], text


def test_spans_point_into_the_original_text() -> None:
    text = f"Aadhaar {AADHAAR}, phone 9876543210, PAN ABCPE1234F"
    spans = detect(text)
    assert [(s.kind, text[s.start : s.end]) for s in spans] == [
        (PiiKind.AADHAAR, AADHAAR),
        (PiiKind.PHONE, "9876543210"),
        (PiiKind.PAN, "ABCPE1234F"),
    ]


def test_stale_spans_never_cut_text() -> None:
    assert redact("short", [(0, 50, "phone")]) == "short"
    assert redact("abc 9876543210", [(4, 14, "phone"), (6, 9, "card")]) == "abc [PHONE]"


def test_low_confidence_words_become_spans_of_the_shown_text() -> None:
    from smriti_backend.conversations.confidence import low_confidence_spans

    words = [
        [0, 1, " Priya", 0.95],
        [1, 2, " will", 0.31],
        [2, 3, " send", 0.9],
        [3, 4, " 98765", 0.2],
        [4, 5, " deck", 0.4],
    ]
    shown = "Priya will send [PHONE] deck"  # the number is redacted in what is shown
    assert low_confidence_spans(shown, words, 0.5) == [[6, 10, 0.31], [24, 28, 0.4]]
    assert low_confidence_spans(shown, words, 0.3) == []
