"""The Sarvam credit meter (plan 4.11): audio seconds sent to a paid speech provider,
per day and month, against SARVAM_MONTHLY_BUDGET_HOURS.

Sarvam has no balance or usage API (its docs: "Credits Left" is only on the
dashboard), and it bills per second of audio, so Smriti counts what it sent itself.
Admins get one notification per month at 80% and one at 100% of the budget.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Date, Float, Integer, String, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from smriti_backend.db import Base
from smriti_backend.killswitch.models import AppSetting
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.settings import Settings

THRESHOLDS = (80, 100)


class ProviderUsageDay(Base):
    __tablename__ = "provider_usage_days"

    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    requests: Mapped[int] = mapped_column(Integer, default=0)


@dataclass(frozen=True)
class Usage:
    provider: str
    today_hours: float
    month_hours: float
    budget_hours: float | None

    @property
    def percent(self) -> float | None:
        if not self.budget_hours:
            return None
        return round(100 * self.month_hours / self.budget_hours, 1)


def _today(settings: Settings, now: datetime | None) -> date:
    zone = ZoneInfo(settings.local_timezone)
    return (now.astimezone(zone) if now else datetime.now(zone)).date()


def usage(
    db: Session, settings: Settings, provider: str = "sarvam", now: datetime | None = None
) -> Usage:
    today = _today(settings, now)
    month_start = today.replace(day=1)
    rows = db.execute(
        select(ProviderUsageDay.day, ProviderUsageDay.seconds).where(
            ProviderUsageDay.provider == provider, ProviderUsageDay.day >= month_start
        )
    ).all()
    month = sum(s for _, s in rows)
    day = sum(s for d, s in rows if d == today)
    return Usage(
        provider, round(day / 3600, 3), round(month / 3600, 3), settings.sarvam_monthly_budget_hours
    )


def record_usage(
    db: Session,
    settings: Settings,
    seconds: float,
    *,
    provider: str = "sarvam",
    conversation_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> Usage:
    """Add `seconds` to today's meter (in the caller's transaction) and tell admins
    the first time this month the budget passes 80% and 100%."""
    today = _today(settings, now)
    stmt = insert(ProviderUsageDay).values(
        provider=provider, day=today, seconds=seconds, requests=1
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["provider", "day"],
            set_={
                "seconds": ProviderUsageDay.seconds + stmt.excluded.seconds,
                "requests": ProviderUsageDay.requests + 1,
            },
        )
    )
    db.flush()
    current = usage(db, settings, provider, now)
    percent = current.percent
    if percent is None:
        return current
    key = f"{provider}_budget_alerts:{today:%Y-%m}"
    row = db.get(AppSetting, key, with_for_update=True)
    sent: dict[str, str] = dict(row.value) if row is not None else {}
    new = [t for t in THRESHOLDS if percent >= t and str(t) not in sent]
    for threshold in new:
        notify_admins(
            db,
            "sarvam_budget",
            {
                "threshold_percent": threshold,
                "used_hours": current.month_hours,
                "budget_hours": current.budget_hours,
                "month": f"{today:%Y-%m}",
            },
            conversation_id=conversation_id,
        )
        sent[str(threshold)] = datetime.now(ZoneInfo(settings.local_timezone)).isoformat()
    if new:
        if row is None:
            db.add(AppSetting(key=key, value=sent))
        else:
            row.value = sent
    return current


def month_total_seconds(db: Session, provider: str, month_start: date) -> float:
    return float(
        db.scalar(
            select(func.coalesce(func.sum(ProviderUsageDay.seconds), 0.0)).where(
                ProviderUsageDay.provider == provider, ProviderUsageDay.day >= month_start
            )
        )
        or 0.0
    )
