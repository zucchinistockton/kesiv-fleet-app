"""Change containers on their servers (issue #15): power, ports, limits, login key, deletion.

The console signs each order with the agents' authority and puts it into the database. The listener
hands it out once, and the agent carries it out only for containers that root on the server has
named with ``kesiv-agent manage``.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import pki
from app.core.audit import SYSTEM, Actor, audit
from app.core.deps import DB, Me, MeStepUp, Res, Resources
from app.core.errors import Conflict, NotFound
from app.models import Container, ContainerOrder, Node, Server
from app.modules import containers, nodes, prefs, secrets, telegram
from app.modules.abuse_rules import Strict

router = APIRouter(tags=["orders"])
LIFE = dt.timedelta(minutes=10)
UNDO = dt.timedelta(hours=24)
DELETES_AN_HOUR = 3  # the agent counts too
Port = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,4}(-[1-9][0-9]{0,4})?$")]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100,
                                        pattern=r"^[^\x00-\x1f\x7f]*$")]  # fmt: skip


class NewPort(Strict):
    protocol: Literal["tcp", "udp"]
    external: Port
    internal: Port
    note: Note = ""


class OldPort(Strict):
    protocol: Literal["tcp", "udp"]
    listen: Annotated[str, StringConstraints(min_length=3, max_length=200)]


class Power(Strict):
    action: Literal["start", "stop", "restart", "kill"]


class Ports(Strict):
    action: Literal["ports"]
    add: Annotated[list[NewPort], Field(max_length=200, default_factory=list)]
    remove: Annotated[list[OldPort], Field(max_length=300, default_factory=list)]

    @model_validator(mode="after")
    def something(self) -> Ports:
        if not self.add and not self.remove:
            raise ValueError("no rule is given")
        return self


class NewLimits(Strict):
    action: Literal["limits"]
    cpu: Annotated[int, Field(ge=1, le=256)] | None = None
    memory: Annotated[int, Field(ge=64, le=4 * 1024 * 1024)] | None = None  # MiB

    @model_validator(mode="after")
    def something(self) -> NewLimits:
        if self.cpu is None and self.memory is None:
            raise ValueError("no limit is given")
        return self


PUBLIC_KEY = r"^(ssh-|ecdsa-|sk-ssh-)[a-z0-9@.-]+ [A-Za-z0-9+/=]{60,}( [ -~]{1,100})?$"


class Key(Strict):
    action: Literal["key"]
    key: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=3000, pattern=PUBLIC_KEY)
    ]


OrderIn = Annotated[Power | Ports | NewLimits | Key, Field(discriminator="action")]


async def _target(db: AsyncSession, server_id: uuid.UUID, name: str) -> tuple[Server, Node]:
    """Only a container that its server lets the console change, and one change at a time."""
    server = await db.get(Server, server_id)
    node = await db.scalar(select(Node).where(Node.server_id == server_id).with_for_update())
    if server is None or node is None or node.observed is None:
        raise NotFound
    seen = next((c for c in node.observed["containers"] if c["name"] == name), None)
    if seen is None:
        raise NotFound
    if not seen.get("managed"):
        raise Conflict("This server does not let the console change it", code="not_managed")
    if nodes.state(node, dt.datetime.now(dt.UTC)) != "online":
        raise Conflict("There is no contact with this server", code="node_offline")
    busy = select(func.count()).where(
        ContainerOrder.node_id == node.id,
        ContainerOrder.container == name,
        ContainerOrder.state.in_(("waiting", "sent")),
    )
    if await db.scalar(busy):
        raise Conflict("Another change of this container is still running", code="order_busy")
    return server, node


async def give(
    res: Resources, db: AsyncSession, actor: Actor, server: Server, node: Node, name: str,
    action: str, args: dict[str, Any],
) -> uuid.UUID:  # fmt: skip
    now = dt.datetime.now(dt.UTC)
    ident, until = uuid.uuid4(), now + LIFE
    text = json.dumps({"id": str(ident), "node": str(node.id), "until": until.isoformat(),
                       "container": name, "action": action, "args": args})  # fmt: skip
    signature = pki.sign_order(await nodes.authority(db, res.vault, now), text)
    db.add(ContainerOrder(id=ident, node_id=node.id, container=name, action=action, args=args,
                          text=text, signature=signature, until=until,
                          actor=actor.name))  # fmt: skip
    audit(db, actor, f"instance.{action}", target=("server", server.id, server.alias),
          after={"container": name, **args})  # fmt: skip
    return ident


@router.post("/servers/{server_id}/instances/{name}/orders", status_code=202)
async def order(
    server_id: uuid.UUID, name: str, body: OrderIn, me: MeStepUp, db: DB, res: Res
) -> dict[str, Any]:
    server, node = await _target(db, server_id, name)
    args = body.model_dump(exclude={"action"}, exclude_none=True)
    ident = await give(res, db, me.actor, server, node, name, body.action, args)
    await db.commit()
    return {"id": ident}


# ---------------------------------------------------------------- deletion
class DeleteIn(Strict):
    name: str  # typed in by hand


async def _tell(res: Resources, db: AsyncSession, text: dict[str, str]) -> None:
    """Every step of a deletion goes to Telegram: the owner may not be the one who asked."""
    p = await prefs.load(db)
    token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
    if token and p.telegram_chat_id:
        await telegram.send(res.http, token, p.telegram_chat_id, text[p.language])


@router.post("/servers/{server_id}/instances/{name}/deletion", status_code=202)
async def ask_deletion(
    server_id: uuid.UUID, name: str, body: DeleteIn, me: MeStepUp, db: DB, res: Res
) -> dict[str, Any]:
    """Stops the container now and deletes it in a day, unless the owner changes their mind."""
    if body.name != name:
        raise Conflict("The name is not the same", code="name_differs")
    server, node = await _target(db, server_id, name)
    stmt = select(Container).where(Container.server_id == server_id, Container.name == name)
    c = await db.scalar(stmt.with_for_update())
    if c is None:
        raise Conflict("Put this container on record first", code="not_recorded")
    now = dt.datetime.now(dt.UTC)
    others = select(func.count()).where(Container.delete_at > now + UNDO - dt.timedelta(hours=1))
    if (await db.scalar(others) or 0) >= DELETES_AN_HOUR:
        raise Conflict("At most three deletions an hour", code="too_many_deletions")
    c.delete_at = now + UNDO
    seen = next(x for x in (node.observed or {})["containers"] if x["name"] == name)
    if seen["state"] != "stopped":
        await give(res, db, me.actor, server, node, name, "stop", {})
    audit(db, me.actor, "instance.deletion_planned", target=("server", server.id, server.alias),
          after={"container": name, "delete_at": c.delete_at.isoformat()})  # fmt: skip
    await db.commit()
    await _tell(res, db, telegram.deletion(server.alias, name, "planned"))
    return {"delete_at": c.delete_at}


@router.delete("/servers/{server_id}/instances/{name}/deletion", status_code=204)
async def undo_deletion(server_id: uuid.UUID, name: str, me: Me, db: DB) -> None:
    """No second factor: keeping it is always the safe direction. It stays stopped."""
    stmt = select(Container).where(Container.server_id == server_id, Container.name == name)
    c = await db.scalar(stmt.with_for_update())
    if c is None or c.delete_at is None:
        raise NotFound
    going = select(ContainerOrder.id).join(Node, Node.id == ContainerOrder.node_id)
    going = going.where(Node.server_id == server_id, ContainerOrder.container == name,
                        ContainerOrder.action == "delete",
                        ContainerOrder.state.in_(("waiting", "sent")))  # fmt: skip
    if await db.scalar(going):
        raise Conflict("The deletion has already begun", code="order_busy")
    c.delete_at = None
    server = await db.get_one(Server, server_id)
    audit(db, me.actor, "instance.deletion_undone", target=("server", server_id, server.alias),
          after={"container": name})  # fmt: skip
    await db.commit()


# ---------------------------------------------------------------- in the background
async def follow(res: Resources, db: AsyncSession, now: dt.datetime) -> int:
    """Close what nobody answered, delete what has waited long enough, drop records of the gone."""
    o = ContainerOrder
    late = (o.state.in_(("waiting", "sent")), o.until < now - dt.timedelta(minutes=2))
    for x in await db.scalars(select(o).where(*late).with_for_update(skip_locked=True)):
        # "sent" without an answer: it may have happened. The next report shows it.
        x.state, x.finished_at = ("expired" if x.state == "waiting" else "unknown"), now
    await db.commit()

    due = select(Container, Node, Server).join(Node, Node.server_id == Container.server_id)
    due = due.join(Server, Server.id == Container.server_id).where(Container.delete_at <= now)
    news: list[tuple[str, str, str]] = []
    for c, node, server in (await db.execute(due.with_for_update(of=Container))).all():
        last = select(o).where(o.node_id == node.id, o.container == c.name, o.action == "delete")
        last = last.where(o.created_at >= c.delete_at).order_by(o.created_at.desc()).limit(1)
        done = await db.scalar(last)
        target = ("server", server.id, server.alias)
        if done and done.state == "done":
            before = containers.state_of(c)
            containers.event(db, c, "deleted", SYSTEM, before=before, automatic=True)
            audit(db, SYSTEM, "instance.deleted", target=target, before=before)
            await db.delete(c)
            news.append((server.alias, c.name, "done"))
        elif done and done.state not in ("waiting", "sent"):
            c.delete_at = None  # the owner decides again
            audit(db, SYSTEM, "instance.deletion_failed", target=target,
                  after={"container": c.name, "error": done.error})  # fmt: skip
            news.append((server.alias, c.name, "failed"))
        elif done is None and nodes.state(node, now) == "online":
            await give(res, db, SYSTEM, server, node, c.name, "delete", {})
    await db.commit()
    for alias, name, step in news:
        await _tell(res, db, telegram.deletion(alias, name, step))
    return len(news)


async def recent(db: AsyncSession, node: Node | None, name: str) -> list[dict[str, Any]]:
    if node is None:
        return []
    stmt = select(ContainerOrder).where(ContainerOrder.node_id == node.id,
                                        ContainerOrder.container == name)  # fmt: skip
    keys = ("id", "action", "args", "state", "error", "actor", "created_at", "finished_at")
    found = await db.scalars(stmt.order_by(ContainerOrder.created_at.desc()).limit(20))
    return [{k: getattr(x, k) for k in keys} for x in found]
