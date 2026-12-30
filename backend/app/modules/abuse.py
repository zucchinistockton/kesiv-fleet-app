"""Abuse cases (docs/10-abuse-monitoring.md). Measurements become signals, signals become cases,
and the owner decides. Nothing in this module acts on a server or a container."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from fastapi import APIRouter
from pydantic import AwareDatetime, Field, StringConstraints
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import SYSTEM, audit, changed
from app.core.deps import DB, Me, Resources
from app.core.errors import Conflict, Invalid, NotFound
from app.models import (
    CASE_DONE,
    CASE_LEVELS,
    AbuseCase,
    AbuseCaseEvent,
    AbuseException,
    Container,
    Server,
    UsageSample,
)
from app.modules import prefs, secrets, telegram
from app.modules.abuse_rules import RULES, Address, Limits, Sample, Signal, evaluate
from app.modules.abuse_rules import unusual_traffic as unusual
from app.schemas import Body, Name

router = APIRouter(prefix="/abuse", tags=["abuse"])

QUIET = dt.timedelta(hours=6)  # one message per container and rule, unless it gets worse
KEEP = dt.timedelta(days=8)
LONGEST = dt.timedelta(days=90)
AT_ONCE = ("high", "critical")
LIMITS_KEY = "abuse_limits"
# Where the owner can move a case by hand. "appealed" is entered and left by the appeal itself.
MOVES = {
    "open": {"watching", "confirmed", "dismissed", "closed"},
    "watching": {"confirmed", "dismissed", "closed"},
    "confirmed": {"watching", "dismissed", "closed"},
    "appealed": set[str](),
    "dismissed": {"open"},
    "closed": {"open"},
}


async def limits(db: AsyncSession) -> Limits:
    return Limits.model_validate(await prefs.read(db, LIMITS_KEY) or {})


# ---------------------------------------------------------------- from measurements to cases
async def ingest(
    db: AsyncSession, box: Container, samples: Sequence[Sample], now: dt.datetime
) -> list[AbuseCase]:
    """Store what a node measured and judge each new minute once. A repeated delivery is ignored,
    as is anything from the future or older than a day: the node's clock is not trusted."""
    known = {s.minute: s for s in samples}
    rows = [
        {"container_id": box.id, "minute": m, "rx": s.rx, "tx": s.tx,
         "data": s.model_dump(mode="json", exclude={"minute", "rx", "tx"}, exclude_defaults=True)}
        for m, s in known.items()
        if now - dt.timedelta(days=1) < m <= now + dt.timedelta(minutes=2)
    ]  # fmt: skip
    if not rows:
        return []
    stmt = insert(UsageSample).values(rows).on_conflict_do_nothing().returning(UsageSample.minute)
    fresh = sorted(await db.scalars(stmt))
    if not fresh:
        return []
    hour = dt.timedelta(hours=1)
    past = await db.scalars(
        select(UsageSample)
        .where(
            UsageSample.container_id == box.id,
            UsageSample.minute > fresh[0] - hour,
            UsageSample.minute <= fresh[-1],
        )
        .order_by(UsageSample.minute)
    )
    history = [
        Sample.model_validate({**u.data, "minute": u.minute, "rx": u.rx, "tx": u.tx}) for u in past
    ]
    k, touched = await limits(db), {}
    for minute in fresh:
        window = [s for s in history if minute - hour < s.minute <= minute]
        found = evaluate(window, k)
        if minute.minute % 15 == 0 and (s := await _traffic(db, box.id, minute, k)):
            found.append(s)
        for signal in found:
            if case := await _signal(db, box, signal, minute, now):
                touched[case.id] = case
    return list(touched.values())


async def _traffic(
    db: AsyncSession, container_id: uuid.UUID, at: dt.datetime, k: Limits
) -> Signal | None:
    days_ago = func.floor(func.extract("epoch", at - UsageSample.minute) / 86400).label("d")
    stmt = (
        select(days_ago, func.sum(UsageSample.tx), func.count())
        .where(UsageSample.container_id == container_id, UsageSample.minute <= at)
        .group_by(days_ago)
    )
    # A day with less than 20 hours of measurements says nothing about what is usual.
    days = {int(d): int(tx) for d, tx, n in (await db.execute(stmt)).all() if d == 0 or n >= 1200}
    return unusual(days.pop(0, 0), [tx for d, tx in days.items() if d <= 7], k)


async def _signal(
    db: AsyncSession, box: Container, s: Signal, at: dt.datetime, now: dt.datetime
) -> AbuseCase | None:
    """Add a signal to the case it belongs to, or open one. ``None`` when an exception fits."""
    allowed = select(AbuseException.id).where(
        AbuseException.container_id == box.id,
        AbuseException.rule == s.rule,
        AbuseException.until > now,
        or_(AbuseException.port.is_(None), AbuseException.port == s.port),
    )
    if await db.scalar(allowed.limit(1)):
        return None
    evidence = {**s.facts, "examples": s.examples}
    # An answered case takes signals quietly for a while; after that a new one is opened.
    recent = or_(AbuseCase.state.not_in(CASE_DONE), AbuseCase.updated_at > now - QUIET)
    stmt = (
        select(AbuseCase)
        .where(AbuseCase.container_id == box.id, AbuseCase.rule == s.rule, recent)
        .order_by(AbuseCase.state.in_(CASE_DONE), AbuseCase.opened_at.desc())
        .limit(1)
        .with_for_update()
    )
    case = await db.scalar(stmt)
    if case and case.state in CASE_DONE and _rank(s.level) > _rank(case.level):
        case = None  # it came back worse than what the owner had answered
    if case is None:
        case = AbuseCase(
            id=uuid.uuid4(), server_id=box.server_id, container_id=box.id, name=box.name,
            rule=s.rule, level=s.level, state="open", port=s.port, evidence=evidence, signals=1,
            opened_at=at, last_seen_at=at,
        )  # fmt: skip
        db.add(case)
        await db.flush()
        _event(db, case, "signal", SYSTEM.name, after=s.level, data=evidence)
        return case
    worse, case.signals = _rank(s.level) > _rank(case.level), case.signals + 1
    if worse or at - case.last_seen_at > QUIET:
        _event(db, case, "signal", SYSTEM.name, before=case.level, after=s.level, data=evidence)
    if worse:
        case.level = s.level
    if worse or max(s.facts.values(), default=0) >= _peak(case.evidence):
        case.evidence, case.port = evidence, s.port
    if worse or (
        case.state == "open" and case.alerted_at is not None and now - case.alerted_at > QUIET
    ):
        case.alerted_at = None
    case.last_seen_at = max(case.last_seen_at, at)
    return case


def _rank(level: str) -> int:
    return CASE_LEVELS.index(level)


def _peak(evidence: dict[str, Any]) -> int:
    return max((v for v in evidence.values() if isinstance(v, int)), default=0)


def _event(db: AsyncSession, case: AbuseCase, kind: str, actor: str, **values: Any) -> None:
    db.add(AbuseCaseEvent(case_id=case.id, kind=kind, actor=actor, **values))


# ---------------------------------------------------------------- messages
async def _due(db: AsyncSession, levels: Sequence[str]) -> list[tuple[AbuseCase, str]]:
    stmt = (
        select(AbuseCase, Server.alias)
        .join(Server, Server.id == AbuseCase.server_id)
        .where(
            AbuseCase.alerted_at.is_(None),
            AbuseCase.level.in_(levels),
            AbuseCase.state.not_in(CASE_DONE),
            AbuseCase.rule != "report",
        )
        .order_by(AbuseCase.opened_at)
        .with_for_update(of=AbuseCase, skip_locked=True)
    )
    return [(c, alias) for c, alias in (await db.execute(stmt)).all()]


async def alert(res: Resources, db: AsyncSession, now: dt.datetime, *, summary: bool) -> str:
    """High and critical cases at any hour; ``summary``: the others. A failed message is tried
    again with the next measurement, and by the hourly jobs."""
    p = await prefs.load(db)
    token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
    if not token or not p.telegram_chat_id:
        return "Telegram is not set up"
    levels = [x for x in CASE_LEVELS if (x in AT_ONCE) != summary]
    due = await _due(db, levels)
    if not due:
        return "nothing new"
    rows = [
        {"server": alias, "name": c.name, "rule": c.rule, "level": c.level, "at": c.opened_at,
         "evidence": c.evidence}
        for c, alias in due
    ]  # fmt: skip
    for text in telegram.abuse_messages(rows, p.language, p.timezone):
        await telegram.send(res.http, token, p.telegram_chat_id, text)
    for case, _ in due:
        case.alerted_at = now
    audit(db, SYSTEM, "abuse.alert_sent", after={"cases": [str(c.id) for c, _ in due]})
    await db.commit()
    return f"{len(due)} sent"


async def forget(db: AsyncSession, now: dt.datetime) -> int:
    gone = await db.execute(delete(UsageSample).where(UsageSample.minute < now - KEEP))
    await db.commit()
    return int(gone.rowcount)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- the owner's side
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]


class ReportIn(Body):
    """A provider wrote. The container may not be known yet."""

    server_id: uuid.UUID
    container_id: uuid.UUID | None = None
    text: Words
    address: Address | None = None
    port: Annotated[int, Field(ge=1, le=65535)] | None = None
    at: AwareDatetime | None = None


class StateIn(Body):
    state: Literal["open", "watching", "confirmed", "dismissed", "closed"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)] = ""


class WordsIn(Body):
    kind: Literal["note", "appeal", "answer"]
    text: Words


class ExceptionIn(Body):
    container_id: uuid.UUID
    rule: Literal[RULES]
    port: Annotated[int, Field(ge=0, le=65535)] | None = None
    reason: Name
    until: AwareDatetime


def _out(c: AbuseCase, alias: str) -> dict[str, Any]:
    keys = ("id", "server_id", "container_id", "name", "rule", "level", "state", "port",
            "evidence", "signals", "opened_at", "last_seen_at", "alerted_at")  # fmt: skip
    return {**{k: getattr(c, k) for k in keys}, "server": alias}


async def _case(db: AsyncSession, case_id: uuid.UUID, *, lock: bool = False) -> AbuseCase:
    case = await db.get(AbuseCase, case_id, with_for_update=lock)
    if case is None:
        raise NotFound
    return case


@router.get("/cases")
async def cases(_: Me, db: DB, done: bool = False) -> list[dict[str, Any]]:
    stmt = (
        select(AbuseCase, Server.alias)
        .join(Server, Server.id == AbuseCase.server_id)
        .where(AbuseCase.state.in_(CASE_DONE) if done else AbuseCase.state.not_in(CASE_DONE))
        .order_by(AbuseCase.last_seen_at.desc())
        .limit(200)
    )
    rows = [_out(c, alias) for c, alias in (await db.execute(stmt)).all()]
    return rows if done else sorted(rows, key=lambda r: -_rank(r["level"]))


@router.get("/cases/{case_id}")
async def case(case_id: uuid.UUID, _: Me, db: DB) -> dict[str, Any]:
    c = await _case(db, case_id)
    server = await db.get(Server, c.server_id)
    stmt = select(AbuseCaseEvent).where(AbuseCaseEvent.case_id == c.id)
    keys = ("id", "at", "kind", "before", "after", "text", "data", "actor")
    events = await db.scalars(stmt.order_by(AbuseCaseEvent.id.desc()).limit(200))
    return {
        **_out(c, server.alias if server else ""),
        "moves": sorted(MOVES[c.state]),
        "events": [{k: getattr(e, k) for k in keys} for e in events],
    }


@router.post("/cases", status_code=201)
async def report(body: ReportIn, me: Me, db: DB) -> dict[str, Any]:
    server = await db.get(Server, body.server_id)
    box = await db.get(Container, body.container_id) if body.container_id else None
    if server is None or (body.container_id and (box is None or box.server_id != server.id)):
        raise NotFound
    now = dt.datetime.now(dt.UTC)
    facts = body.model_dump(mode="json", include={"address", "at"}, exclude_none=True)
    c = AbuseCase(
        id=uuid.uuid4(), server_id=server.id, container_id=body.container_id,
        name=box.name if box else None, rule="report", level="high", state="open", port=body.port,
        evidence={**facts, "examples": []}, signals=1, opened_at=now, last_seen_at=now,
        alerted_at=now,
    )  # fmt: skip
    db.add(c)
    await db.flush()
    _event(db, c, "note", me.actor.name, text=body.text)
    audit(db, me.actor, "abuse.reported", target=("abuse_case", c.id, server.alias))
    await db.commit()
    return {"id": c.id}


@router.post("/cases/{case_id}/state", status_code=204)
async def move(case_id: uuid.UUID, body: StateIn, me: Me, db: DB) -> None:
    c = await _case(db, case_id, lock=True)
    if body.state == c.state:
        return
    if c.state == "appealed":
        raise Conflict("Answer the appeal first", code="appeal_open")
    if body.state not in MOVES[c.state]:
        raise Conflict("This step is not possible from here", code="case_state")
    if body.state in CASE_DONE and not body.reason:
        raise Invalid("Say why", code="reason_required")
    if body.state == "open":
        same = select(AbuseCase.id).where(
            AbuseCase.container_id == c.container_id,
            AbuseCase.rule == c.rule,
            AbuseCase.rule != "report",
            AbuseCase.state.not_in(CASE_DONE),
        )
        if await db.scalar(same.limit(1)):
            raise Conflict("There is an open case for the same rule", code="case_exists")
    before, c.state = c.state, body.state
    _event(db, c, "state", me.actor.name, before=before, after=c.state, text=body.reason or None)
    audit(db, me.actor, "abuse.case_state", target=("abuse_case", c.id, c.name),
          before={"state": before}, after={"state": c.state, "reason": body.reason})  # fmt: skip
    await db.commit()


@router.post("/cases/{case_id}/words", status_code=204)
async def words(case_id: uuid.UUID, body: WordsIn, me: Me, db: DB) -> None:
    """A note; an appeal, which must be answered before the case can end; or that answer."""
    c = await _case(db, case_id, lock=True)
    before = c.state
    if body.kind == "appeal":
        if c.state in CASE_DONE:
            raise Conflict("Open the case again first", code="case_state")
        c.state = "appealed"
    elif body.kind == "answer":
        if c.state != "appealed":
            raise Conflict("There is no appeal to answer", code="case_state")
        c.state = "confirmed"  # the owner then keeps, dismisses or closes it
    _event(db, c, body.kind, me.actor.name, before=before, after=c.state, text=body.text)
    audit(db, me.actor, f"abuse.{body.kind}", target=("abuse_case", c.id, c.name),
          before={"state": before}, after={"state": c.state})  # fmt: skip
    await db.commit()


@router.get("/exceptions")
async def exceptions(_: Me, db: DB) -> list[dict[str, Any]]:
    stmt = (
        select(AbuseException, Container.name, Server.alias)
        .join(Container, Container.id == AbuseException.container_id)
        .join(Server, Server.id == Container.server_id)
        .order_by(AbuseException.until)
    )
    keys = ("id", "container_id", "rule", "port", "reason", "until", "created_by")
    now = dt.datetime.now(dt.UTC)
    return [
        {**{k: getattr(e, k) for k in keys}, "name": name, "server": alias, "over": e.until <= now}
        for e, name, alias in (await db.execute(stmt)).all()
    ]


@router.post("/exceptions", status_code=201)
async def allow(body: ExceptionIn, me: Me, db: DB) -> dict[str, Any]:
    now = dt.datetime.now(dt.UTC)
    if not now < body.until <= now + LONGEST + dt.timedelta(days=1):
        raise Invalid("The end must lie within the next 90 days", code="exception_until")
    box = await db.get(Container, body.container_id)
    if box is None:
        raise NotFound
    e = AbuseException(id=uuid.uuid4(), **body.model_dump(), created_by=me.actor.name)
    db.add(e)
    audit(db, me.actor, "abuse.exception_added", target=("container", box.id, box.name),
          after=body.model_dump(mode="json", exclude={"container_id"}))  # fmt: skip
    await db.commit()
    return {"id": e.id}


@router.delete("/exceptions/{exception_id}", status_code=204)
async def disallow(exception_id: uuid.UUID, me: Me, db: DB) -> None:
    e = await db.get(AbuseException, exception_id)
    if e is None:
        raise NotFound
    audit(db, me.actor, "abuse.exception_removed", target=("container", e.container_id, None),
          before={"rule": e.rule, "port": e.port, "reason": e.reason,
                  "until": e.until.isoformat()})  # fmt: skip
    await db.delete(e)
    await db.commit()


@router.get("/limits")
async def read_limits(_: Me, db: DB) -> dict[str, Any]:
    return {"now": (await limits(db)).model_dump(), "default": Limits().model_dump()}


@router.put("/limits", status_code=204)
async def write_limits(body: Limits, me: Me, db: DB) -> None:
    b, a = changed((await limits(db)).model_dump(), body.model_dump())
    if not a:
        return
    await prefs.write(db, LIMITS_KEY, body.model_dump())
    audit(db, me.actor, "abuse.limits", before=b, after=a)
    await db.commit()
