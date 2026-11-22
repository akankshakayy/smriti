"""Resolving a deadline as said ("by Friday", "शुक्रवार तक", "agle hafte") to a date,
relative to the meeting's date in the organization's time zone (IST). Code, not the
LLM, does this; the words said are always kept next to the date.

Conventions (documented, deterministic):
- "Friday" / "by Friday": the next Friday after the meeting day (a meeting on a
  Friday means the Friday a week later); "next Friday": a week after that;
- today / aaj / आज: the meeting day; tomorrow / kal / कल: +1 (in a deadline,
  "kal" means tomorrow); day after tomorrow / parso / परसों: +2;
- this week / is hafte / इस हफ्ते / end of the week: the coming Friday;
- next week / agle hafte / अगले हफ्ते: Friday of the following week;
- end of the month / month end / महीने के अंत: the last day of the month;
- "in 3 days" / "3 din mein" / "3 दिन में": +3; "in 2 weeks": +14;
- "25 November", "Nov 25", "25/11", "25th", "25 तारीख": that date (the next one on
  or after the meeting day).

Anything else returns None: the deadline is kept as said, without a date.
"""

import calendar
import re
import unicodedata
from datetime import date, timedelta

_WEEKDAYS: dict[str, int] = {}
for index, names in enumerate(
    [
        "monday mon somvar somwar सोमवार",
        "tuesday tue tues mangalvar mangalwar मंगलवार",
        "wednesday wed budhvar budhwar बुधवार",
        "thursday thu thurs guruvar guruwar veervar brihaspativar गुरुवार बृहस्पतिवार वीरवार",
        "friday fri shukravar shukrawar शुक्रवार",
        "saturday sat shanivar shaniwar शनिवार",
        "sunday sun ravivar raviwar itvaar itwar रविवार इतवार",
    ]
):
    for name in names.split():
        _WEEKDAYS[name] = index

_MONTHS: dict[str, int] = {}
for index, names in enumerate(
    [
        "january jan जनवरी", "february feb फरवरी", "march mar मार्च", "april apr अप्रैल",
        "may मई", "june jun जून", "july jul जुलाई", "august aug अगस्त",
        "september sep sept सितंबर सितम्बर", "october oct अक्टूबर", "november nov नवंबर नवम्बर",
        "december dec दिसंबर दिसम्बर",
    ],
    start=1,
):  # fmt: skip
    for name in names.split():
        _MONTHS[name] = index

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "एक": 1, "दो": 2, "तीन": 3, "चार": 4,
    "पांच": 5,
}  # fmt: skip
_TOKEN = re.compile("[\\wऀ-ॣ०-ॿ]+")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFD", text).replace("़", "")
    text = unicodedata.normalize("NFC", text).replace("ँ", "ं").casefold()
    return "".join(str(ord(c) - 0x0966) if "०" <= c <= "९" else c for c in text)


def _next_weekday(start: date, weekday: int) -> date:
    days = (weekday - start.weekday()) % 7
    return start + timedelta(days=days or 7)


def _end_of_month(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _on_or_after(meeting: date, month: int, day: int) -> date | None:
    for year in (meeting.year, meeting.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if candidate >= meeting:
            return candidate
    return None


def resolve_deadline(stated: str, meeting: date) -> date | None:
    """The date `stated` means for a meeting held on `meeting`, or None."""
    text = _norm(stated)
    words = _TOKEN.findall(text)
    joined = " ".join(words)

    if re.search(r"\b(day after tomorrow|parso|parson)\b|परसों", joined):
        return meeting + timedelta(days=2)
    if re.search(r"\b(today|aaj|tonight)\b|आज", joined):
        return meeting
    if re.search(r"\b(tomorrow|kal)\b|कल", joined):
        return meeting + timedelta(days=1)
    if re.search(
        r"\b(end of (the )?month|month end|month s end)\b|mahine (ke )?(end|ant)|महीने के (अंत|एंड)",
        joined,
    ):  # noqa: E501
        return _end_of_month(meeting)
    if re.search(r"\b(next week|agle hafte|agle week)\b|अगले हफ्ते|अगले सप्ताह", joined):
        return _next_weekday(meeting, 0) + timedelta(days=4)
    if re.search(r"\b(this week|end of (the )?week|week end|is hafte)\b|इस हफ्ते|इस सप्ताह", joined):
        friday = _next_weekday(meeting - timedelta(days=1), 4)
        return friday if friday >= meeting else _next_weekday(meeting, 4)

    match = re.search(r"\b(?:in|within)?\s*(\d+|\w+)\s+(days?|din|दिन|weeks?|hafte|हफ्ते)\b", joined)
    if match:
        count = (
            int(match.group(1)) if match.group(1).isdigit() else _NUMBER_WORDS.get(match.group(1))
        )
        if count:
            unit = 7 if match.group(2).startswith(("week", "hafte", "हफ्ते")) else 1
            return meeting + timedelta(days=count * unit)

    for i, word in enumerate(words):
        if word in _WEEKDAYS:
            target = _next_weekday(meeting, _WEEKDAYS[word])
            return (
                target + timedelta(days=7) if i > 0 and words[i - 1] in ("next", "agle") else target
            )

    match = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", text)
    if match:
        day, month = int(match.group(1)), int(match.group(2))
        if match.group(3):
            year = int(match.group(3)) + (2000 if len(match.group(3)) == 2 else 0)
            try:
                return date(year, month, day)
            except ValueError:
                return None
        return _on_or_after(meeting, month, day)
    for i, word in enumerate(words):
        if word in _MONTHS:
            around = words[max(0, i - 1) : i] + words[i + 1 : i + 2]
            for near in around:
                digits = re.sub(r"(st|nd|rd|th)$", "", near)
                if digits.isdigit() and 1 <= int(digits) <= 31:
                    return _on_or_after(meeting, _MONTHS[word], int(digits))
    match = re.search(r"\b(\d{1,2})(st|nd|rd|th)\b|\b(\d{1,2})\s*तारीख", text)
    if match:
        day = int(match.group(1) or match.group(3))
        month_start = meeting.replace(day=1)
        for _ in range(3):  # this month, else the next month that has that day
            try:
                candidate = month_start.replace(day=day)
            except ValueError:
                candidate = None
            if candidate is not None and candidate >= meeting:
                return candidate
            month_start = _end_of_month(month_start) + timedelta(days=1)
        return None
    return None
