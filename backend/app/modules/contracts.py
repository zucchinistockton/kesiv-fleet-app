"""Renewals: one click to renew or to let a server expire, with the history kept."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import SYSTEM, Actor, audit
from app.core.dates import CYCLE_MONTHS, anchor_for, first_due_after, next_period
from app.core.deps import DB, Me
from app.core.errors import Conflict, Invalid, NotFound
from app.core.money import from_minor, to_minor
from app.models import LIVE_STATUS, Contract, ContractEvent, Server
from app.schemas import ContractIn, RenewIn

router = APIRouter(tags=["contracts"])


def due_price(c: Contract) -> int | None:
    """What the next renewal costs: the renewal price, or the first price if none was given."""
    return c.renewal_price_minor if c.renewal_price_minor is not None else c.price_minor


def monthly_cost(c: Contract) -> Decimal | None:
    """In the contract's own currency; None when no price is known."""
    months = CYCLE_MONTHS.get(c.cycle)
    if months is None:
        return Decimal(0)
    price = due_price(c)
    return None if price is None else from_minor(price, c.currency) / months


def event(c: Contract, kind: str, **fields: Any) -> ContractEvent:
    return ContractEvent(contract_id=c.id, kind=kind, currency=c.currency, **fields)


def apply(db: AsyncSession, server: Server, body: ContractIn, today: dt.date) -> None:
    """Create or edit the contract of a server that has been flushed."""
    c = server.contract
    old_price = (due_price(c), c.currency) if c else None
    if c is None:
        c = Contract(id=uuid.uuid4(), server_id=server.id)
        server.contract = c
    c.started_on, c.cycle, c.currency = body.started_on, body.cycle, body.currency
    c.price_minor = None if body.price is None else to_minor(body.price, c.currency)
    c.renewal_price_minor = (
        None if body.renewal_price is None else to_minor(body.renewal_price, c.currency)
    )
    due = body.next_due_on
    if due is None and body.started_on:
        due = first_due_after(body.started_on, body.cycle, today)
    if due != c.next_due_on or c.anchor_day is None:
        c.anchor_day = anchor_for(due, body.started_on)
    c.next_due_on = due
    c.auto_renew, c.promo_code, c.order_ref = body.auto_renew, body.promo_code, body.order_ref
    c.invoice_urls = body.invoice_urls
    c.cancel_at_period_end = server.status == "cancelling"
    if old_price is not None and old_price != (due_price(c), c.currency):
        db.add(event(c, "price_changed", amount_minor=due_price(c)))


async def _load(db: AsyncSession, server_id: uuid.UUID) -> tuple[Server, Contract]:
    stmt = (
        select(Server, Contract)
        .join(Contract, Contract.server_id == Server.id)
        .where(Server.id == server_id)
        .with_for_update()
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise NotFound
    return row[0], row[1]


def _state(server: Server, c: Contract) -> dict[str, Any]:
    due = c.next_due_on.isoformat() if c.next_due_on else None
    return {"status": server.status, "next_due_on": due, "auto_renew": c.auto_renew}


@router.post("/servers/{server_id}/contract/renew", status_code=204)
async def renew(server_id: uuid.UUID, body: RenewIn, me: Me, db: DB) -> None:
    server, c = await _load(db, server_id)
    if c.next_due_on != body.expected_due_on:
        raise Conflict("This contract was already changed", code="already_changed")
    before, due_before = _state(server, c), c.next_due_on
    due = body.next_due_on
    if due is None and due_before:
        due = next_period(due_before, c.cycle, c.anchor_day)
    if due is None:
        raise Invalid("Enter the next due date", code="due_date_needed")
    if due_before and due <= due_before:
        raise Invalid("The new date must be later than the current one", code="due_date_not_later")
    amount = due_price(c)
    if body.amount is not None:
        try:
            amount = to_minor(body.amount, c.currency)
        except ValueError as exc:
            raise Invalid(str(exc)) from exc
    if body.next_due_on:
        c.anchor_day = anchor_for(due, c.started_on)
    c.next_due_on, c.cancel_at_period_end = due, False
    if server.status in ("cancelling", "expired", "suspended"):
        server.status = "active"
    db.add(
        event(
            c,
            "renewed",
            due_before=due_before,
            due_after=due,
            amount_minor=amount,
            note=body.note,
        )
    )
    _audit(db, me.actor, "contract.renewed", server, before, _state(server, c))
    await db.commit()


@router.post("/servers/{server_id}/contract/let-expire", status_code=204)
async def let_expire(server_id: uuid.UUID, me: Me, db: DB) -> None:
    await _switch(db, me.actor, server_id, cancel=True)


@router.post("/servers/{server_id}/contract/keep", status_code=204)
async def keep(server_id: uuid.UUID, me: Me, db: DB) -> None:
    await _switch(db, me.actor, server_id, cancel=False)


async def _switch(db: AsyncSession, actor: Actor, server_id: uuid.UUID, *, cancel: bool) -> None:
    server, c = await _load(db, server_id)
    if server.status not in LIVE_STATUS:
        raise Conflict("This server is not active", code="not_active")
    if c.cancel_at_period_end == cancel:
        return
    before = _state(server, c)
    c.cancel_at_period_end = cancel
    server.status = "cancelling" if cancel else "active"
    db.add(event(c, "cancelled" if cancel else "kept", due_before=c.next_due_on))
    action = "contract.let_expire" if cancel else "contract.kept"
    _audit(db, actor, action, server, before, _state(server, c))
    await db.commit()


def _audit(
    db: AsyncSession,
    actor: Actor,
    action: str,
    server: Server,
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    audit(db, actor, action, target=("server", server.id, server.alias), before=before, after=after)


def renewal_expected(c: Contract, today: dt.date) -> bool:
    """The provider should have charged by now, but nobody has checked that it did."""
    return bool(
        c.auto_renew
        and not c.cancel_at_period_end
        and c.cycle in CYCLE_MONTHS
        and c.next_due_on
        and c.next_due_on < today
    )


async def pass_due_dates(db: AsyncSession, today: dt.date) -> int:
    """After a due date, servers set to "let expire" become expired.

    Every other contract stays put until the owner says that it was paid, also one that the
    provider renews by itself: a failed charge would otherwise look like a paid server.
    """
    stmt = (
        select(Server, Contract)
        .join(Contract, Contract.server_id == Server.id)
        .where(
            Server.status.in_(LIVE_STATUS),
            Contract.next_due_on < today,
            Contract.cancel_at_period_end,
        )
        .with_for_update()
    )
    moved = 0
    for server, c in (await db.execute(stmt)).all():
        before = _state(server, c)
        server.status = "expired"
        db.add(event(c, "expired", due_before=c.next_due_on, automatic=True))
        _audit(db, SYSTEM, "server.expired", server, before, _state(server, c))
        moved += 1
    await db.commit()
    return moved
