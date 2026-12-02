"""Reading when an AI usage limit resets (plan 10.19)."""

from datetime import UTC, datetime

from smriti_backend.llm.claude_cli import ClaudeUsageLimitError
from smriti_backend.llm.usage_limit import reset_time, waiting_until

NOW = datetime(2026, 12, 2, 7, 56, tzinfo=UTC)


def test_reads_the_reset_time_claude_states() -> None:
    msg = "You've hit your 5-hour limit · resets 9:30am (UTC)"
    assert reset_time(msg, NOW) == datetime(2026, 12, 2, 9, 31, tzinfo=UTC)  # + a minute
    # Already past today: tomorrow.
    assert reset_time("resets 7am (UTC)", NOW) == datetime(2026, 12, 3, 7, 1, tzinfo=UTC)
    assert reset_time("limit reached, resets 3pm (Asia/Kolkata)", NOW) == datetime(
        2026, 12, 2, 9, 31, tzinfo=UTC
    )
    assert reset_time("resets Dec 5, 9am (UTC)", NOW) == datetime(2026, 12, 5, 9, 1, tzinfo=UTC)
    assert reset_time("usage limit reached", NOW) is None


def test_the_error_carries_it_even_when_wrapped() -> None:
    when = datetime(2026, 12, 2, 9, 31, tzinfo=UTC)
    inner = ClaudeUsageLimitError("limit", resets_at=when)
    try:
        try:
            raise inner
        except ClaudeUsageLimitError as exc:
            raise RuntimeError("summarize failed") from exc
    except RuntimeError as outer:
        assert waiting_until(outer) == when
    assert waiting_until(ValueError("x")) is None
