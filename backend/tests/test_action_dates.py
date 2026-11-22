"""Plan 10.3: deadlines as said, resolved to dates relative to the meeting day
(IST), in English, Hindi and Roman Hindi; anything vague stays without a date."""

from datetime import date

import pytest

from smriti_backend.actions.dates import resolve_deadline

WEDNESDAY = date(2026, 11, 18)


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("by Friday", date(2026, 11, 20)),
        ("शुक्रवार तक", date(2026, 11, 20)),
        ("shukravar tak", date(2026, 11, 20)),
        ("next Friday", date(2026, 11, 27)),
        ("by Wednesday", date(2026, 11, 25)),  # same weekday: a week later
        ("tomorrow", date(2026, 11, 19)),
        ("kal tak", date(2026, 11, 19)),
        ("कल तक", date(2026, 11, 19)),
        ("parso", date(2026, 11, 20)),
        ("आज ही", WEDNESDAY),
        ("this week", date(2026, 11, 20)),
        ("इस हफ्ते", date(2026, 11, 20)),
        ("next week", date(2026, 11, 27)),
        ("agle hafte", date(2026, 11, 27)),
        ("end of the month", date(2026, 11, 30)),
        ("महीने के अंत तक", date(2026, 11, 30)),
        ("in 3 days", date(2026, 11, 21)),
        ("3 din mein", date(2026, 11, 21)),
        ("two weeks", date(2026, 12, 2)),
        ("25 November", date(2026, 11, 25)),
        ("Nov 25", date(2026, 11, 25)),
        ("25/11", date(2026, 11, 25)),
        ("by 2 January", date(2027, 1, 2)),
        ("25th", date(2026, 11, 25)),
        ("5 तारीख", date(2026, 12, 5)),
        ("10/11", date(2027, 11, 10)),  # already past this year: next year
    ],
)
def test_deadlines_resolve_in_three_languages(said: str, expected: date) -> None:
    assert resolve_deadline(said, WEDNESDAY) == expected


@pytest.mark.parametrize("said", ["soon", "jaldi", "asap", "जल्दी", "when possible", "31/02"])
def test_vague_or_impossible_deadlines_stay_without_a_date(said: str) -> None:
    assert resolve_deadline(said, WEDNESDAY) is None
