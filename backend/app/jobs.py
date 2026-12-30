"""Scheduled work, run hourly by ``kesiv-fleet-jobs.timer``: exchange rates, due dates,
reminders. Each step is safe to repeat, and one failing step does not stop the others."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import SYSTEM, audit
from app.core.deps import Resources
from app.core.errors import Upstream
from app.models import (
    LIVE_STATUS,
    Container,
    ContainerReminderSent,
    FxRate,
    ReminderSent,
    Server,
)
from app.modules import abuse, containers, contracts, prefs, secrets, telegram
from app.modules.fleet import View, latest_rates, with_children

log = logging.getLogger("app.jobs")

# Reference rates of the European Central Bank: official, free, no key, one small file a day.
ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def parse_ecb(xml: str) -> tuple[dt.date, dict[str, Decimal]]:
    day = re.search(r"time=['\"](\d{4}-\d{2}-\d{2})['\"]", xml)
    pairs = re.findall(r"currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([0-9.]+)['\"]", xml)
    if not day or len(pairs) < 10:
        raise ValueError("unexpected answer from the ECB")
    return dt.date.fromisoformat(day[1]), {c: Decimal(r) for c, r in pairs}


async def exchange_rates(res: Resources, db: AsyncSession, now: dt.datetime) -> str:
    newest, _ = await latest_rates(db)
    checked = await prefs.read(db, "fx_checked")
    recent = checked and now - dt.datetime.fromisoformat(str(checked["at"])) < dt.timedelta(hours=6)
    if newest and (newest >= now.date() or recent):
        return "up to date"
    r = await res.http.get(ECB, timeout=20)
    r.raise_for_status()
    day, rates = parse_ecb(r.text)
    values = [{"rate_date": day, "currency": c, "per_eur": v} for c, v in rates.items()]
    await db.execute(insert(FxRate).values(values).on_conflict_do_nothing())
    await prefs.write(db, "fx_checked", {"at": now.isoformat()})
    await db.commit()
    return f"{len(rates)} rates of {day}"


async def due_dates(_: Resources, db: AsyncSession, now: dt.datetime) -> str:
    today = now.astimezone(ZoneInfo((await prefs.load(db)).timezone)).date()
    return f"{await contracts.pass_due_dates(db, today)} moved"


EXPIRY_DAYS = (14, 7, 3, 1)


def expiry_mark(days_left: int) -> str | None:
    """A server that is let go needs its containers moved in time, whatever the preferences say."""
    passed = [n for n in EXPIRY_DAYS if 0 <= days_left <= n]
    return f"expiry:{min(passed)}" if passed else None


def mark_for(days_left: int, p: prefs.Prefs, today: dt.date) -> str | None:
    """The reminder that applies now. The closest offset wins, so a server added two days before
    it is due gets one message, and an offset missed during downtime is still sent."""
    if days_left < 0:
        return f"overdue:{today}" if p.overdue_daily else None
    passed = [offset for offset in p.reminder_days if days_left <= offset]
    return str(min(passed)) if passed else None


async def channel(
    res: Resources, db: AsyncSession, p: prefs.Prefs, now: dt.datetime
) -> tuple[str, str] | str:
    """Bot token and chat, or why nothing is sent now."""
    if now.astimezone(ZoneInfo(p.timezone)).hour < p.reminder_hour:
        return f"waiting until {p.reminder_hour}:00"
    token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
    if not token or not p.telegram_chat_id:
        return "Telegram is not set up"
    return token, p.telegram_chat_id


async def reminders(res: Resources, db: AsyncSession, now: dt.datetime) -> str:
    p = await prefs.load(db)
    to = await channel(res, db, p, now)
    if isinstance(to, str):
        return to
    view = await View.load(db, now)
    servers = await db.scalars(with_children().where(Server.status.in_(LIVE_STATUS)))
    fresh = []
    for s in servers:
        c = s.contract
        if c is None or c.next_due_on is None:
            continue
        days = (c.next_due_on - view.today).days
        if c.cancel_at_period_end:
            mark = expiry_mark(days)
        elif contracts.renewal_expected(c, view.today):
            mark = f"expected:{view.today}"  # daily until the owner has checked the charge
        else:
            mark = mark_for(days, p, view.today)
        if mark is None:
            continue
        claim = insert(ReminderSent).values(contract_id=c.id, due_on=c.next_due_on, mark=mark)
        claim = claim.on_conflict_do_nothing().returning(ReminderSent.contract_id)
        if await db.scalar(claim):
            fresh.append({**view.server(s), "containers": []})
    if not fresh:
        return "nothing new"
    fresh.sort(key=lambda r: (r["contract"]["days_left"], r["alias"]))
    leaving = {r["id"]: r for r in fresh if r["contract"]["cancel_at_period_end"]}
    stmt = select(Container).where(Container.server_id.in_(leaving)).order_by(Container.name)
    for box in await db.scalars(stmt):
        row = view.container(box)
        if row["state"] in ("active", "grace"):
            leaving[box.server_id]["containers"].append(row)
    # Sent before the commit: if Telegram fails, the claims roll back and the next run retries.
    text = telegram.renewal_message(fresh, p.language)
    await telegram.send(res.http, *to, text)
    audit(db, SYSTEM, "reminder.sent", after={"servers": [r["alias"] for r in fresh]})
    await db.commit()
    return f"{len(fresh)} sent"


CONTAINER_DAYS = (7, 3, 1)


def container_mark(row: dict[str, Any]) -> str | None:
    """One message per offset before the end, then one when each later phase starts."""
    if row["state"] != "active":
        return str(row["state"])
    passed = [n for n in CONTAINER_DAYS if row["days_left"] <= n]
    return str(min(passed)) if passed else None


async def container_reminders(res: Resources, db: AsyncSession, now: dt.datetime) -> str:
    p = await prefs.load(db)
    to = await channel(res, db, p, now)
    if isinstance(to, str):
        return to
    stmt = (
        select(Container, Server.alias)
        .join(Server, Server.id == Container.server_id)
        .where(Server.status.in_(LIVE_STATUS), Container.expires_at.is_not(None))
        .order_by(Container.expires_at, Server.alias, Container.name)
    )
    fresh = []
    for c, alias in (await db.execute(stmt)).all():
        row = containers.out(c, now, p.timezone)
        mark = container_mark(row)
        if mark is None:
            continue
        claim = insert(ContainerReminderSent).values(
            container_id=c.id, expires_at=c.expires_at, mark=mark
        )
        claim = claim.on_conflict_do_nothing().returning(ContainerReminderSent.container_id)
        if await db.scalar(claim):
            fresh.append({**row, "server": alias})
    if not fresh:
        return "nothing new"
    # As above: a failed message rolls the claims back.
    for text in telegram.container_messages(fresh, p.language):
        await telegram.send(res.http, *to, text)
    names = [f"{r['server']}/{r['name']}" for r in fresh]
    audit(db, SYSTEM, "container.reminder_sent", after={"containers": names})
    await db.commit()
    return f"{len(fresh)} sent"


async def abuse_alerts(res: Resources, db: AsyncSession, now: dt.datetime) -> str:
    """Repeats an urgent message that failed, sends the others once a day, drops old numbers."""
    urgent = await abuse.alert(res, db, now, summary=False)
    p = await prefs.load(db)
    today = str(now.astimezone(ZoneInfo(p.timezone)).date())
    done = await prefs.read(db, "abuse_summary")
    daily = "sent today"
    if done != {"day": today}:
        ready = await channel(res, db, p, now)
        daily = ready if isinstance(ready, str) else await abuse.alert(res, db, now, summary=True)
        if not isinstance(ready, str):
            await prefs.write(db, "abuse_summary", {"day": today})
            await db.commit()
    return f"urgent: {urgent}; daily: {daily}; {await abuse.forget(db, now)} old samples dropped"


STEPS: dict[str, Callable[[Resources, AsyncSession, dt.datetime], Awaitable[str]]] = {
    "exchange rates": exchange_rates,
    "due dates": due_dates,
    "reminders": reminders,
    "container reminders": container_reminders,
    "abuse alerts": abuse_alerts,
}


async def run(res: Resources, now: dt.datetime | None = None) -> bool:
    """Run every step; True when all of them worked (the unit fails otherwise)."""
    now = now or dt.datetime.now(dt.UTC)
    failed = set()
    for name, step in STEPS.items():
        async with res.db() as db:
            try:
                log.info("%s: %s", name, await step(res, db, now))
            except Exception as exc:
                # Class name only: an HTTP error message can carry the bot token in its URL.
                reason = exc.message if isinstance(exc, Upstream) else type(exc).__name__
                log.error("%s failed: %s", name, reason)
                failed.add(name)
    if not failed & {"due dates", "reminders", "container reminders", "abuse alerts"}:
        async with res.db() as db:
            await prefs.write(db, "jobs_ok", {"at": now.isoformat()})
            await db.commit()
    return not failed
