"""Containers: who has which one until when. These are records; nothing here acts on a host.

The state follows from the end time with the rules of ``vps-lxc-lifecycle``: after the end the
container runs through its grace days, is frozen for its frozen days, and is then deleted.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import Actor, audit, changed, snapshot
from app.core.dates import in_zone
from app.core.db import commit
from app.core.deps import DB, Me
from app.core.errors import NotFound
from app.models import Container, ContainerEvent, Server
from app.modules import prefs
from app.schemas import ContainerIn

router = APIRouter(tags=["containers"])
DUPLICATE = "This name is already used on this server"


# ---------------------------------------------------------------- state
def phases(c: Container) -> tuple[dt.datetime, dt.datetime] | None:
    """When the frozen phase starts and when it ends."""
    if c.expires_at is None:
        return None
    frozen = c.expires_at + dt.timedelta(days=c.grace_days)
    return frozen, frozen + dt.timedelta(days=c.freeze_days)


def state_at(c: Container, now: dt.datetime) -> str:
    marks = phases(c)
    if marks is None or c.expires_at is None or now < c.expires_at:
        return "active"
    if now < marks[0]:
        return "grace"
    # Without automatic deletion a container stays frozen until the owner decides.
    return "frozen" if now < marks[1] or not c.auto_destroy else "ended"


def out(c: Container, now: dt.datetime, tz: str) -> dict[str, Any]:
    """Times carry the offset of the owner's zone, so the console need not know the zone."""
    ends = in_zone(c.expires_at, tz) if c.expires_at else None
    marks = phases(c)
    keys = ("id", "server_id", "name", "role", "customer", "expires_source", "cycle",
            "auto_renew", "grace_days", "freeze_days", "auto_destroy", "notes",
            "agrees_since")  # fmt: skip
    return {
        **{k: getattr(c, k) for k in keys},
        "expires_at": ends,
        "frozen_from": in_zone(marks[0], tz) if marks else None,
        "deleted_from": in_zone(marks[1], tz) if marks and c.auto_destroy else None,
        "days_left": (ends.date() - in_zone(now, tz).date()).days if ends else None,
        "state": state_at(c, now),
    }


# ---------------------------------------------------------------- changes
def fill(c: Container, body: ContainerIn, tz: str) -> None:
    before = (c.expires_at, c.cycle)
    values = body.model_dump()
    ends = in_zone(body.expires_at, tz) if body.expires_at else None
    values["expires_at"] = ends and ends.astimezone(dt.UTC)
    for key, value in values.items():
        setattr(c, key, value)
    if (c.expires_at, c.cycle) != before:
        c.anchor_day = ends.day if ends and c.cycle != "none" else None


def event(
    db: AsyncSession,
    c: Container,
    kind: str,
    actor: Actor,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    automatic: bool = False,
) -> None:
    """The history of one container, in the same transaction as the change."""
    db.add(
        ContainerEvent(
            server_id=c.server_id,
            container_id=c.id,
            name=c.name,
            kind=kind,
            before=before,
            after=after,
            actor=actor.name,
            automatic=automatic,
        )
    )


def state_of(c: Container) -> dict[str, Any]:
    values = snapshot(c)
    values.pop("server_id")
    values.pop("agrees_since")  # measured, not decided by anybody
    return values


def new(server_id: uuid.UUID, body: ContainerIn, tz: str) -> Container:
    c = Container(id=uuid.uuid4(), server_id=server_id, cycle="none")
    fill(c, body, tz)
    return c


async def _target(db: AsyncSession, server_id: uuid.UUID) -> tuple[str, uuid.UUID, str]:
    server = await db.get(Server, server_id)
    if server is None:
        raise NotFound
    return "server", server.id, server.alias


async def _load(db: AsyncSession, container_id: uuid.UUID) -> Container:
    c = await db.get(Container, container_id, with_for_update=True)
    if c is None:
        raise NotFound
    return c


def add(db: AsyncSession, server: Server, body: ContainerIn, actor: Actor, tz: str) -> Container:
    c = new(server.id, body, tz)
    db.add(c)
    after = state_of(c)
    event(db, c, "created", actor, after=after)
    target = ("server", server.id, server.alias)
    audit(db, actor, "container.created", target=target, after=after)
    return c


def change(
    db: AsyncSession, server: Server, c: Container, body: ContainerIn, actor: Actor, tz: str
) -> bool:
    before, ended = state_of(c), c.expires_at
    fill(c, body, tz)
    b, a = changed(before, state_of(c))
    if not a:
        return False
    later = ended is not None and c.expires_at is not None and c.expires_at > ended
    event(db, c, "renewed" if later else "modified", actor, before=b, after=a)
    target = ("server", server.id, server.alias)
    audit(db, actor, "container.updated", target=target, before=b, after=a)
    return True


def values_of(c: Container) -> dict[str, Any]:
    """What an owner can set, to change only a part of it."""
    return {k: getattr(c, k) for k in ContainerIn.model_fields}


async def by_server(
    db: AsyncSession, ids: Sequence[uuid.UUID], *, lock: bool = False
) -> dict[uuid.UUID, list[Container]]:
    stmt = select(Container).where(Container.server_id.in_(ids)).order_by(Container.name)
    out: dict[uuid.UUID, list[Container]] = defaultdict(list)
    for c in await db.scalars(stmt.with_for_update() if lock else stmt):
        out[c.server_id].append(c)
    return out


@router.post("/servers/{server_id}/containers", status_code=201)
async def create(server_id: uuid.UUID, body: ContainerIn, me: Me, db: DB) -> dict[str, Any]:
    server = await db.get(Server, server_id)
    if server is None:
        raise NotFound
    c = add(db, server, body, me.actor, (await prefs.load(db)).timezone)
    await commit(db, DUPLICATE)
    return {"id": c.id}


@router.put("/containers/{container_id}", status_code=204)
async def update(container_id: uuid.UUID, body: ContainerIn, me: Me, db: DB) -> None:
    c = await _load(db, container_id)
    server = await db.get_one(Server, c.server_id)
    if change(db, server, c, body, me.actor, (await prefs.load(db)).timezone):
        await commit(db, DUPLICATE)


@router.delete("/containers/{container_id}", status_code=204)
async def delete(container_id: uuid.UUID, me: Me, db: DB) -> None:
    """Removes the record. The container on the server is not touched."""
    c = await _load(db, container_id)
    before, target = state_of(c), await _target(db, c.server_id)
    event(db, c, "deleted", me.actor, before=before)
    audit(db, me.actor, "container.deleted", target=target, before=before)
    await db.delete(c)
    await db.commit()


@router.get("/containers/{container_id}/events")
async def events(container_id: uuid.UUID, _: Me, db: DB) -> list[dict[str, Any]]:
    stmt = (
        select(ContainerEvent)
        .where(ContainerEvent.container_id == container_id)
        .order_by(ContainerEvent.at.desc())
        .limit(200)
    )
    keys = ("id", "kind", "at", "name", "before", "after", "actor", "automatic")
    return [{k: getattr(e, k) for k in keys} for e in await db.scalars(stmt)]
