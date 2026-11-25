"""Number words to digits, for scoring only (eval/golden/CONVENTIONS.md).

References write numbers as digits ("3 SBY"); recognizers write them as digits
or as words in either script (तीन, teen, three). Both sides go through
`fold_numbers` before comparing, so "तीन SBY", "teen SBY", "three SBY" and
"3 SBY" are the same words.

Works on tokens after `textnorm.basic` (case folded, nukta dropped, chandrabindu
as anusvara, Devanagari digits as ASCII). Rules:

- A run of number words is one number: "two hundred five", "दो सौ पांच" -> 205,
  "1 crore 20 lakh" -> 12000000, "twenty five" -> 25 (a unit adds to an English
  tens word, or to anything after a larger multiplier).
- Otherwise neighbouring numbers stay separate: "दो तीन दिन" (two or three days)
  -> "2 3 दिन", never 5.
- Roman spellings that are also common English or Hindi words are left alone:
  "so", "sat", "saath" (साथ, with), "che"; "do" (the English verb) is 2 only
  right before a multiplier ("do sau", "do lakh").
- Fractions said as words (डेढ़, ढाई, साढ़े) are not converted.
"""

from collections.abc import Iterable

# Devanagari, as `textnorm.basic` leaves it (no nukta, ँ as ं).
_HI = (  # noqa: SIM905 - rows of words read better than 100 quoted items
    "शून्य एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह "
    "उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस "
    "तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अडतीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस "
    "पैंतालीस छियालीस सैंतालीस अडतालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन "
    "सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सडसठ अडसठ उनहत्तर सत्तर "
    "इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्यासी अस्सी इक्यासी "
    "बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे इक्यानवे बानवे तिरानवे "
    "चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()
_HI_VARIANTS = {
    "छः": 6, "छे": 6, "छै": 6, "पंदरह": 15, "अठ्ठाईस": 28, "अठ्ठावन": 58, "अठ्ठासी": 88,
    "उन्नतीस": 29, "चौंतीस": 34, "चौतीस": 34, "पैतीस": 35, "सैतीस": 37,
}  # fmt: skip

# Roman Hindi: only spellings that are not also everyday English or Hindi words.
_ROMAN_HI = {
    "shunya": 0, "ek": 1, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "chhah": 6, "chah": 6, "chheh": 6, "saat": 7, "aath": 8, "aat": 8, "nau": 9,
    "das": 10, "gyarah": 11, "gyaarah": 11, "barah": 12, "baarah": 12, "terah": 13,
    "chaudah": 14, "pandrah": 15, "pandarah": 15, "solah": 16, "satrah": 17, "sattrah": 17,
    "atharah": 18, "athaarah": 18, "unnis": 19, "unnees": 19, "bees": 20, "bis": 20,
    "pachis": 25, "pachees": 25, "pachchis": 25, "tees": 30, "chalis": 40, "chaalis": 40,
    "chalees": 40, "pachas": 50, "pachaas": 50, "sattar": 70, "assi": 80, "assee": 80,
    "nabbe": 90,
}  # fmt: skip

_EN = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}  # fmt: skip
_EN_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip

MULTIPLIERS = {
    "hundred": 100, "सौ": 100, "sau": 100,
    "thousand": 1_000, "हजार": 1_000, "hazar": 1_000, "hazaar": 1_000, "hajar": 1_000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "laakh": 100_000, "लाख": 100_000,
    "million": 1_000_000,
    "crore": 10_000_000, "crores": 10_000_000, "karod": 10_000_000, "karor": 10_000_000,
    "करोड": 10_000_000,
}  # fmt: skip

# Numbers only when a multiplier follows ("do lakh"), else ordinary words.
BEFORE_MULTIPLIER = {"do": 2}

UNITS: dict[str, int] = {
    **{word: n for n, word in enumerate(_HI)},
    **_HI_VARIANTS,
    **_ROMAN_HI,
    **_EN,
}
assert _HI[-1] == "निन्यानवे" and len(_HI) == 100, "Hindi 0-99 table is off by one"


def _value(token: str) -> tuple[str, int] | None:
    if token.isascii() and token.isdigit():
        return "num", int(token)
    if token in UNITS:
        return "unit", UNITS[token]
    if token in _EN_TENS:
        return "tens", _EN_TENS[token]
    if token in MULTIPLIERS:
        return "mult", MULTIPLIERS[token]
    return None


def fold_numbers(tokens: Iterable[str]) -> list[str]:
    """Tokens with every run of number words replaced by its digits."""
    out: list[str] = []
    total = current = 0
    last_kind: str | None = None  # None: no number in progress
    last_mult = 0

    def flush() -> None:
        nonlocal total, current, last_kind, last_mult
        if last_kind is not None:
            out.append(str(total + current))
        total = current = last_mult = 0
        last_kind = None

    tokens = list(tokens)
    for index, token in enumerate(tokens):
        parsed = _value(token)
        if parsed is None and token in BEFORE_MULTIPLIER:
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            if following in MULTIPLIERS:
                parsed = "unit", BEFORE_MULTIPLIER[token]
        if parsed is None:
            flush()
            out.append(token)
            continue
        kind, value = parsed
        if kind == "mult":
            if value == 100:
                current = (current or 1) * 100  # "do sau" -> 200, "sau" -> 100
            else:
                total += (current or 1) * value  # "2 lakh", "lakh" -> 100000
                current = 0
            last_mult, last_kind = value, kind
            continue
        joins = last_kind is not None and (
            (last_kind == "tens" and value < 10) or (last_kind == "mult" and value < last_mult)
        )
        if not joins:
            flush()
        current += value
        last_kind = kind
    flush()
    return out
