"""Node agents from the owner's side: connect one, see what it sees, cut it off."""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets as pysecrets
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import pki
from app.core.audit import Actor, audit
from app.core.config import Settings
from app.core.deps import DB, Me, MeStepUp, Res
from app.core.errors import Conflict, NotFound
from app.core.vault import Vault
from app.models import CertificateRequest, Container, Node, NodeEnrolment, Server, ServerDay
from app.modules import containers, prefs, reality, secrets
from app.modules.fleet import View
from app.schemas import ContainerIn

router = APIRouter(tags=["nodes"])
AUTHORITY_KEY = "agent_authority"
TOKEN_TTL = dt.timedelta(minutes=30)
ONLINE = dt.timedelta(minutes=3)
DATES = ("expires_at", "grace_days", "freeze_days", "auto_destroy")


async def authority(db: AsyncSession, vault: Vault, now: dt.datetime) -> str:
    """The certificate authority, made at the first use. The caller commits."""
    # Two processes at once must not make two of them.
    await db.execute(text("SELECT pg_advisory_xact_lock(4301)"))
    found = await secrets.get_setting(db, vault, AUTHORITY_KEY)
    if found is None:
        found = pki.new_authority(now)
        await secrets.put_setting(db, vault, AUTHORITY_KEY, found)
    return found


def state(n: Node, now: dt.datetime) -> str:
    if n.revoked_at:
        return "revoked"
    if n.last_seen_at is None:
        return "waiting"
    return "online" if now - n.last_seen_at < ONLINE else "silent"


# ---------------------------------------------------------------- the owner's side
@lru_cache
def _checksum(path: Path, _: float) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_command(s: Settings, token: str) -> str:
    """Run as root on the server. The checksum pins the program; the token pins the controller."""
    assert s.agent_binary
    digest = _checksum(s.agent_binary, s.agent_binary.stat().st_mtime)
    return (
        f"curl -fsSk https://{s.agent_address}/agent/v1/program -o /tmp/kesiv-agent && "
        f"echo '{digest}  /tmp/kesiv-agent' | sha256sum -c && "
        f"install -m 755 /tmp/kesiv-agent /usr/local/bin/kesiv-agent && rm /tmp/kesiv-agent && "
        f"kesiv-agent install {s.agent_address} {token}"
    )


async def _server(db: AsyncSession, server_id: uuid.UUID) -> Server:
    server = await db.get(Server, server_id)
    if server is None:
        raise NotFound
    return server


@router.get("/nodes")
async def listing(_: Me, db: DB) -> list[dict[str, Any]]:
    now = dt.datetime.now(dt.UTC)
    stmt = select(Node, Server.alias).join(Server, Server.id == Node.server_id)
    rows = (await db.execute(stmt.order_by(Server.alias))).all()
    keys = ("id", "server_id", "agent_version", "last_seen_at", "cert_until")
    few = ("cpu", "memory", "memory_free", "disk", "disk_free")
    return [{**{k: getattr(n, k) for k in keys}, "server": a, "state": state(n, now),
             "load": {k: n.facts.get(k) for k in few} if n.facts else None}
            for n, a in rows]  # fmt: skip


async def traffic(db: AsyncSession, server_id: uuid.UUID, today: dt.date) -> dict[str, Any]:
    """Through the server's card, as counted since the agent came."""
    first = today.replace(day=1)
    stmt = select(ServerDay).where(ServerDay.server_id == server_id, ServerDay.day >= first)
    days = (await db.scalars(stmt.order_by(ServerDay.day))).all()
    add = lambda rows: {"rx": sum(d.rx for d in rows), "tx": sum(d.tx for d in rows)}  # noqa: E731
    return {
        "today": add([d for d in days if d.day == today]),
        "month": add(days),
        "since": days[0].day if days else None,
    }


@router.get("/servers/{server_id}/node")
async def detail(server_id: uuid.UUID, _: Me, db: DB, res: Res) -> dict[str, Any]:
    await _server(db, server_id)
    node = await db.scalar(select(Node).where(Node.server_id == server_id))
    out: dict[str, Any] = {"port_open": bool(res.settings.agent_address and
                                             res.settings.agent_binary), "node": None}  # fmt: skip
    if node is None:
        return out
    view = await View.load(db)
    stmt = select(Container).where(Container.server_id == server_id)
    records = [view.container(c) for c in await db.scalars(stmt)]
    keys = ("id", "agent_version", "last_seen_at", "cert_until", "facts", "usage")
    now = dt.datetime.now(dt.UTC)
    out["node"] = {
        **{k: getattr(node, k) for k in keys},
        "state": state(node, now),
        "containers": reality.compare(records, node.observed) if node.observed else [],
        "traffic": await traffic(db, server_id, view.today),
    }
    return out


@router.post("/servers/{server_id}/node", status_code=201)
async def connect(server_id: uuid.UUID, me: MeStepUp, db: DB, res: Res) -> dict[str, Any]:
    """A new one-time token. An agent that was connected before is cut off at once."""
    s = res.settings
    if not s.agent_address or not s.agent_binary:
        raise Conflict("The port for agents is not open yet", code="agent_port_closed")
    server = await _server(db, server_id)
    now = dt.datetime.now(dt.UTC)
    node = await db.scalar(select(Node).where(Node.server_id == server_id).with_for_update())
    if node is None:
        node = Node(id=uuid.uuid4(), server_id=server_id)
        db.add(node)
    node.cert_serial = node.next_serial = node.cert_until = node.next_until = None
    node.revoked_at = node.last_seen_at = node.offline_alerted_at = None
    await db.flush()
    await db.execute(delete(NodeEnrolment).where(NodeEnrolment.node_id == node.id))
    secret = pysecrets.token_urlsafe(32)
    enrolment = NodeEnrolment(
        id=uuid.uuid4(), node_id=node.id, expires_at=now + TOKEN_TTL,
        token_hash=hashlib.sha256(secret.encode()).hexdigest(),
    )  # fmt: skip
    db.add(enrolment)
    pin = pki.fingerprint(await authority(db, res.vault, now))
    audit(db, me.actor, "node.token_created", target=("server", server.id, server.alias))
    await db.commit()
    token = f"{enrolment.id.hex}.{secret}.{pin}"
    return {"command": install_command(s, token), "expires_at": enrolment.expires_at}


class RecordIn(BaseModel):
    names: Annotated[list[str], Field(min_length=1, max_length=500)]


@router.post("/servers/{server_id}/node/records")
async def record(server_id: uuid.UUID, body: RecordIn, me: Me, db: DB) -> dict[str, int]:
    """Take over what the server says: record a container nobody has recorded, or use the end and
    the days of the server's own guard for one that is on record. Nothing on the server changes."""
    server = await _server(db, server_id)
    node = await db.scalar(select(Node).where(Node.server_id == server_id))
    if node is None or node.observed is None:
        raise NotFound
    tz = (await prefs.load(db)).timezone
    mine = (await containers.by_server(db, [server_id], lock=True))[server_id]
    known = {c.name: c for c in mine}
    guard = reality.guard(node.observed)
    seen = {c["name"] for c in node.observed["containers"]}
    created = updated = 0
    for name in dict.fromkeys(body.names):
        dates = {k: guard[name][k] for k in DATES} if name in guard else {}
        c = known.get(name)
        if c is None and name in seen:
            source = {"expires_source": "purchase_record"} if dates else {}
            containers.add(db, server, ContainerIn(name=name, **dates, **source), me.actor, tz)
            created += 1
        elif c is not None and dates:
            new = {**containers.values_of(c), **dates}
            updated += containers.change(db, server, c, ContainerIn(**new), me.actor, tz)
    await db.commit()
    return {"created": created, "updated": updated}


async def observe(db: AsyncSession, now: dt.datetime) -> None:
    """Keep ``agrees_since`` true. An hour without a report breaks the count: nobody was looking."""
    view = await View.load(db)
    rows = (await db.scalars(select(Node).where(Node.observed.is_not(None)))).all()
    records = await containers.by_server(db, [n.server_id for n in rows], lock=True)
    for node in rows:
        fresh = node.last_seen_at is not None and now - node.last_seen_at < dt.timedelta(hours=1)
        looking = node.revoked_at is None and fresh
        mine = records[node.server_id]
        found = reality.compare([view.container(c) for c in mine], node.observed)
        differ = {r["name"] for r in found if set(r["differences"]) - reality.HARMLESS}
        for c in mine:
            if not looking or c.name in differ:
                c.agrees_since = None
            elif c.agrees_since is None:
                c.agrees_since = now
    await db.commit()


async def cut_off(db: AsyncSession, actor: Actor, server_id: uuid.UUID | None = None) -> int:
    """Refuse the certificates of one node or of all of them, from the next request on."""
    stmt = select(Node, Server.alias).join(Server, Server.id == Node.server_id)
    stmt = stmt.where(Node.revoked_at.is_(None))
    if server_id:
        stmt = stmt.where(Node.server_id == server_id)
    rows = (await db.execute(stmt.with_for_update(of=Node))).all()
    for node, alias in rows:
        node.revoked_at = dt.datetime.now(dt.UTC)
        await db.execute(delete(NodeEnrolment).where(NodeEnrolment.node_id == node.id))
        await db.execute(
            delete(CertificateRequest).where(
                CertificateRequest.node_id == node.id, CertificateRequest.certificate.is_(None)
            )
        )
        audit(db, actor, "node.cut_off", target=("server", node.server_id, alias))
    await db.commit()
    return len(rows)


@router.delete("/servers/{server_id}/node", status_code=204)
async def revoke(server_id: uuid.UUID, me: Me, db: DB) -> None:
    """No second factor: cutting an agent off is always the safe direction."""
    if not await cut_off(db, me.actor, server_id):
        raise NotFound
