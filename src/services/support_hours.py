"""EXT-03.D: working hours, staff presence and the away message for conversations waiting for staff.

A customer handed off outside working hours, or while no staff member has the dashboard open, gets the away
message instead of "a staff member will reply soon". While still waiting, a new customer message repeats it at
most once per AWAY_REPEAT. Overdue conversations are computed at read time; there is no scheduler.
Everything is deterministic: no model call.
"""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from db.tenant import bind_tenant
from models.relational import StaffPresence, SupportSettings

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$")
PRESENCE_WINDOW = timedelta(seconds=90)
PRESENCE_WRITE_EVERY = timedelta(seconds=30)
AWAY_REPEAT = timedelta(hours=4)
DEFAULT_OVERDUE_MINUTES = 15
AWAY = {
    "ar": "شكرًا لتواصلك. فريق خدمة العملاء مش متاح دلوقتي، وهنرد عليك هنا أول ما نرجع.",
    "en": "Thanks for reaching out. Our team isn't available right now; we'll reply here as soon as we're back.",
}


def minutes(value):
    hours, mins = value.split(":")
    return int(hours) * 60 + int(mins)


class Interval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    open: str = Field(pattern=TIME.pattern)
    close: str = Field(pattern=TIME.pattern)

    @model_validator(mode="after")
    def ordered(self):
        if minutes(self.close) <= minutes(self.open):
            raise ValueError("Closing time must be after opening time (use 24:00 for midnight)")
        return self


class SupportSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, le=2_000_000_000, strict=True)  # 0 creates the row
    hours_enabled: bool = False
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    weekly: dict[str, list[Interval]] = Field(default_factory=dict)
    away_message_ar: str | None = Field(default=None, max_length=500)
    away_message_en: str | None = Field(default=None, max_length=500)
    overdue_minutes: int = Field(default=DEFAULT_OVERDUE_MINUTES, ge=1, le=1440, strict=True)

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        if value not in available_timezones():
            raise ValueError("Unknown timezone")
        return value

    @field_validator("weekly")
    @classmethod
    def days(cls, value):
        for day, intervals in value.items():
            if day not in DAYS:
                raise ValueError("Days are mon..sun")
            if len(intervals) > 3:
                raise ValueError("At most three periods per day")
            spans = sorted((minutes(i.open), minutes(i.close)) for i in intervals)
            if any(previous[1] > current[0] for previous, current in zip(spans, spans[1:])):
                raise ValueError("Periods in one day must not overlap")
        return value

    @field_validator("away_message_ar", "away_message_en")
    @classmethod
    def message(cls, value):
        if value is None:
            return None
        value = value.strip()
        if "\x00" in value:
            raise ValueError("Invalid text")
        return value or None


def is_open(row, now):
    """True when there are no working hours configured or `now` falls in today's local periods."""
    if row is None or not row.hours_enabled:
        return True
    try:
        local = now.astimezone(ZoneInfo(row.timezone))
    except ZoneInfoNotFoundError:
        return True  # validated on save; never silence customers on a broken zone
    current = local.hour * 60 + local.minute
    for interval in (row.weekly or {}).get(DAYS[local.weekday()], []):
        if minutes(interval["open"]) <= current < minutes(interval["close"]):
            return True
    return False


def away_text(row, language):
    custom = getattr(row, "away_message_ar" if language == "ar" else "away_message_en", None) if row else None
    return custom or AWAY.get(language, AWAY["en"])


def overdue_minutes(row):
    return row.overdue_minutes if row else DEFAULT_OVERDUE_MINUTES


async def load(session, org_id):
    return await session.scalar(select(SupportSettings).where(SupportSettings.org_id == org_id))


async def staff_present(session, org_id, now):
    return await session.scalar(select(StaffPresence.user_id).where(StaffPresence.org_id == org_id,
        StaffPresence.seen_at > now - PRESENCE_WINDOW).limit(1)) is not None


async def away_message(sessions, tenant, language, *, now=None):
    """The away text when the team is closed or absent, else None. Read in its own short transaction."""
    async with sessions() as session:
        await bind_tenant(session, tenant)
        now = now or await session.scalar(select(text("now()")))
        row = await load(session, tenant.org_id)
        away = not is_open(row, now) or not await staff_present(session, tenant.org_id, now)
        result = away_text(row, language) if away else None
        await session.rollback()
    return result


def reminder_due(conversation, now):
    return conversation.away_notified_at is None or conversation.away_notified_at <= now - AWAY_REPEAT


async def mark_present(session, tenant):
    """Called from the inbox summary poll (every ~20 s); writes at most once per PRESENCE_WRITE_EVERY.
    Presence is best effort: a failed write never breaks the inbox (customers then get the away message)."""
    from sqlalchemy.exc import SQLAlchemyError
    try:
        await bind_tenant(session, tenant)
        statement = insert(StaffPresence).values(org_id=tenant.org_id, user_id=tenant.user_id, seen_at=func.now())
        await session.execute(statement.on_conflict_do_update(index_elements=["org_id", "user_id"],
            set_={"seen_at": func.now()}, where=StaffPresence.seen_at < func.now() - PRESENCE_WRITE_EVERY))
        await session.commit()
    except SQLAlchemyError:
        await session.rollback()


def view(row, now):
    return {"revision": row.revision if row else 0, "hours_enabled": bool(row and row.hours_enabled),
            "timezone": row.timezone if row else "UTC", "weekly": (row.weekly if row else {}) or {},
            "away_message_ar": row.away_message_ar if row else None,
            "away_message_en": row.away_message_en if row else None,
            "overdue_minutes": overdue_minutes(row), "open_now": is_open(row, now),
            "default_away_message": AWAY}


def utcnow():
    return datetime.now(timezone.utc)
