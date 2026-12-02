"""When an AI provider's usage limit resets (plan 10.19).

Claude Code says, e.g., "You've hit your 5-hour limit · resets 9:30am (UTC)" or
"... resets Dec 3, 9am (Asia/Calcutta)". `reset_time` reads that into an aware UTC
datetime (the next such moment after `now`, plus a minute's margin); None when no time
is stated. The runner then waits until it instead of using up the stage's attempts.
"""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MARGIN = timedelta(minutes=1)
_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTHS = {m: i for i, m in enumerate(_NAMES, 1)}
_RESET = re.compile(
    r"resets?\s+(?:at\s+)?"
    r"(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?"
    r"\s*(?:\((?P<tz>[A-Za-z_/+\-0-9]+)\))?",
    re.IGNORECASE,
)


def reset_time(message: str, now: datetime | None = None) -> datetime | None:
    match = _RESET.search(message or "")
    if match is None:
        return None
    hour, minute = int(match["h"]), int(match["m"] or 0)
    if match["ap"]:
        hour = hour % 12 + (12 if match["ap"].lower() == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    try:
        zone = ZoneInfo(match["tz"]) if match["tz"] and match["tz"].upper() != "UTC" else UTC
    except (ZoneInfoNotFoundError, ValueError):
        zone = UTC
    now = (now or datetime.now(UTC)).astimezone(zone)
    if match["mon"] and match["mon"][:3].lower() in MONTHS:
        month, day = MONTHS[match["mon"][:3].lower()], int(match["day"])
        try:
            when = now.replace(
                month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0
            )
        except ValueError:
            return None
        if when < now - timedelta(days=180):
            when = when.replace(year=when.year + 1)
    else:
        when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if when <= now:
            when += timedelta(days=1)
    return when.astimezone(UTC) + MARGIN


def waiting_until(exc: BaseException) -> datetime | None:
    """The reset time an exception (or what caused it) carries, if any."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        when = getattr(current, "resets_at", None)
        if isinstance(when, datetime):
            return when
        current = current.__cause__ or current.__context__
    return None
