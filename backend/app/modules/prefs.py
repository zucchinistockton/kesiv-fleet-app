"""Owner preferences, stored as one JSON document."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Literal
from zoneinfo import available_timezones

from pydantic import AfterValidator, BaseModel, Field, StringConstraints
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import today_in
from app.models import Setting
from app.schemas import Currency


def _timezone(v: str) -> str:
    if v not in available_timezones():
        raise ValueError("unknown time zone")
    return v


class Prefs(BaseModel):
    timezone: Annotated[str, AfterValidator(_timezone)] = "UTC"
    report_currency: Currency = "USD"
    language: Literal["en", "zh-CN"] = "en"  # of Telegram messages; the console has its own switch
    reminder_days: Annotated[
        list[Annotated[int, Field(ge=0, le=365)]],
        Field(min_length=1, max_length=8),
        AfterValidator(lambda v: sorted(set(v), reverse=True)),
    ] = [14, 3, 1]
    overdue_daily: bool = True
    reminder_hour: Annotated[int, Field(ge=0, le=23)] = 9
    telegram_chat_id: Annotated[str, StringConstraints(pattern=r"^-?\d{1,20}$")] | None = None

    def today(self) -> dt.date:
        return today_in(self.timezone)


async def read(db: AsyncSession, key: str) -> dict[str, object] | None:
    row = await db.get(Setting, key)
    return row.value if row else None


async def write(db: AsyncSession, key: str, value: dict[str, object]) -> None:
    stmt = insert(Setting).values(key=key, value=value)
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": stmt.excluded.value}
        )
    )


async def load(db: AsyncSession) -> Prefs:
    return Prefs.model_validate(await read(db, "prefs") or {})
