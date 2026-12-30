"""Write side of the registry: providers, accounts, servers and what hangs off a server."""

# No ``from __future__ import annotations`` here: FastAPI must see the real body class in the
# routes that ``children`` builds.

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit, changed, snapshot
from app.core.db import commit
from app.core.deps import DB, Me, MeStepUp
from app.core.errors import Conflict, Invalid, NotFound
from app.models import (
    LIVE_STATUS,
    AuditLog,
    Base,
    Container,
    ContractEvent,
    Evaluation,
    Provider,
    ProviderAccount,
    Secret,
    Server,
    ServerIP,
    Source,
)
from app.modules import contracts, secrets
from app.modules.fleet import View, dashboard, event_out, with_children
from app.schemas import AccountIn, EvaluationIn, ProviderIn, ServerIn, SourceIn

router = APIRouter(tags=["registry"])


async def fetch[T: Base](db: AsyncSession, model: type[T], ident: uuid.UUID) -> T:
    row = await db.get(model, ident, with_for_update=True)
    if row is None:
        raise NotFound
    return row


def assign(row: Base, values: dict[str, Any]) -> None:
    for key, value in values.items():
        setattr(row, key, value)


# ---------------------------------------------------------------- dashboard
@router.get("/dashboard")
async def get_dashboard(_: Me, db: DB) -> dict[str, Any]:
    return await dashboard(db)


# ---------------------------------------------------------------- providers and accounts
def account_out(a: ProviderAccount, servers: int, held: list[dict[str, Any]]) -> dict[str, Any]:
    return {**snapshot(a), "id": a.id, "servers": servers, "secrets": held}


@router.get("/providers")
async def list_providers(_: Me, db: DB) -> list[dict[str, Any]]:
    """Providers with their accounts nested: one call fills the whole page."""
    count = func.count()
    per_provider = {
        k: n for k, n in await db.execute(
            select(Server.provider_id, count).group_by(Server.provider_id))
    }  # fmt: skip
    per_account = {
        k: n for k, n in await db.execute(
            select(Server.account_id, count).group_by(Server.account_id))
    }  # fmt: skip
    held: dict[Any, list[dict[str, Any]]] = {}
    for s, v in (await db.execute(secrets.active(Secret.account_id.is_not(None)))).all():
        held.setdefault(s.account_id, []).append(secrets.summary(s, v))
    accounts: dict[Any, list[dict[str, Any]]] = {}
    for a in await db.scalars(select(ProviderAccount).order_by(ProviderAccount.login)):
        row = account_out(a, per_account.get(a.id, 0), held.get(a.id, []))
        accounts.setdefault(a.provider_id, []).append(row)
    providers = await db.scalars(select(Provider).order_by(func.lower(Provider.name)))
    return [
        {
            **snapshot(p),
            "id": p.id,
            "servers": per_provider.get(p.id, 0),
            "accounts": accounts.get(p.id, []),
        }
        for p in providers
    ]


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderIn, me: Me, db: DB) -> dict[str, Any]:
    p = Provider(id=uuid.uuid4(), **body.model_dump())
    db.add(p)
    audit(db, me.actor, "provider.created", target=("provider", p.id, p.name))
    await commit(db, "A provider with this name already exists")
    return {"id": p.id}


@router.put("/providers/{provider_id}", status_code=204)
async def update_provider(provider_id: uuid.UUID, body: ProviderIn, me: Me, db: DB) -> None:
    p = await fetch(db, Provider, provider_id)
    before = snapshot(p)
    assign(p, body.model_dump())
    b, a = changed(before, snapshot(p))
    if a:
        target = ("provider", p.id, p.name)
        audit(db, me.actor, "provider.updated", target=target, before=b, after=a)
    await commit(db, "A provider with this name already exists")


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: uuid.UUID, me: Me, db: DB) -> None:
    p = await fetch(db, Provider, provider_id)
    for model in (Server, ProviderAccount):
        if await db.scalar(select(model.id).where(model.provider_id == p.id).limit(1)):
            raise Conflict("This provider still has servers or accounts", code="in_use")
    audit(
        db,
        me.actor,
        "provider.deleted",
        target=("provider", p.id, p.name),
        before=snapshot(p),
    )
    await db.delete(p)
    await db.commit()


@router.post("/accounts", status_code=201)
async def create_account(body: AccountIn, me: Me, db: DB) -> dict[str, Any]:
    if await db.get(Provider, body.provider_id) is None:
        raise Invalid("Unknown provider", field="provider_id")
    a = ProviderAccount(id=uuid.uuid4(), **body.model_dump())
    db.add(a)
    audit(db, me.actor, "account.created", target=("account", a.id, a.login))
    await commit(db, "This provider already has an account with this login")
    return {"id": a.id}


@router.put("/accounts/{account_id}", status_code=204)
async def update_account(account_id: uuid.UUID, body: AccountIn, me: Me, db: DB) -> None:
    a = await fetch(db, ProviderAccount, account_id)
    if body.provider_id != a.provider_id:
        raise Invalid("An account cannot move to another provider", field="provider_id")
    before = snapshot(a)
    assign(a, body.model_dump())
    b, c = changed(before, snapshot(a))
    if c:
        target = ("account", a.id, a.login)
        audit(db, me.actor, "account.updated", target=target, before=b, after=c)
    await commit(db, "This provider already has an account with this login")


@router.delete("/accounts/{account_id}", status_code=204)
async def delete_account(account_id: uuid.UUID, me: MeStepUp, db: DB) -> None:
    a = await fetch(db, ProviderAccount, account_id)
    if await db.scalar(select(Server.id).where(Server.account_id == a.id).limit(1)):
        raise Conflict("Servers still use this account", code="in_use")
    target = ("account", a.id, a.login)
    audit(db, me.actor, "account.deleted", target=target, before=snapshot(a))
    await db.delete(a)  # its vault entries go with it
    await db.commit()


# ---------------------------------------------------------------- servers
def server_state(s: Server) -> dict[str, Any]:
    ips = [{"ip": str(i.ip), "is_nat": i.is_nat, "port_range": i.port_range} for i in s.ips]
    contract = snapshot(s.contract) if s.contract else {}
    contract.pop("server_id", None)
    return {**snapshot(s), "ips": ips, **{f"contract.{k}": v for k, v in contract.items()}}


async def save_server(db: AsyncSession, s: Server, body: ServerIn, today: dt.date) -> None:
    if body.account_id:
        account = await db.get(ProviderAccount, body.account_id)
        if account is None or account.provider_id != body.provider_id:
            raise Invalid("This account belongs to another provider", field="account_id")
    elif body.provider_id and await db.get(Provider, body.provider_id) is None:
        raise Invalid("Unknown provider", field="provider_id")
    assign(s, body.model_dump(exclude={"ips", "contract"}))
    s.ips = [
        ServerIP(ip=i.ip, is_nat=i.is_nat, port_range=i.port_range, position=n)
        for n, i in enumerate(body.ips)
    ]
    if body.contract:
        contracts.apply(db, s, body.contract, today)
    elif s.contract:
        s.contract.cancel_at_period_end = s.status == "cancelling"


@router.get("/servers")
async def list_servers(_: Me, db: DB) -> dict[str, Any]:
    view = await View.load(db)
    rows = await db.scalars(with_children().order_by(func.lower(Server.alias)))
    return {"currency": view.prefs.report_currency, "items": [view.server(s) for s in rows]}


@router.get("/servers/{server_id}")
async def get_server(server_id: uuid.UUID, _: Me, db: DB) -> dict[str, Any]:
    s = await db.scalar(with_children().where(Server.id == server_id))
    if s is None:
        raise NotFound
    view = await View.load(db)

    async def rows(model: Any, order: Any) -> Any:
        return await db.scalars(select(model).where(model.server_id == s.id).order_by(order))

    history = []
    if s.contract:
        stmt = select(ContractEvent).where(ContractEvent.contract_id == s.contract.id)
        history = [event_out(e) for e in await db.scalars(stmt.order_by(ContractEvent.at.desc()))]
    trail = select(AuditLog).where(
        AuditLog.target_type == "server", AuditLog.target_id == str(s.id)
    )
    return {
        **view.server(s),
        "currency": view.prefs.report_currency,
        "history": history,
        "secrets": await secrets.listing(db, Secret.server_id == s.id),
        "sources": [{**snapshot(x), "id": x.id} for x in await rows(Source, Source.created_at)],
        "evaluations": [
            {**snapshot(x), "id": x.id}
            for x in await rows(Evaluation, Evaluation.created_at.desc())
        ],
        "containers": [view.container(x) for x in await rows(Container, Container.name)],
        "audit": [
            audit_out(x) for x in await db.scalars(trail.order_by(AuditLog.id.desc()).limit(20))
        ],
    }


@router.post("/servers", status_code=201)
async def create_server(body: ServerIn, me: Me, db: DB) -> dict[str, Any]:
    view = await View.load(db)
    s = Server(id=uuid.uuid4(), ips=[], contract=None)
    await save_server(db, s, body, view.today)
    db.add(s)
    audit(db, me.actor, "server.created", target=("server", s.id, s.alias))
    await commit(db, "A server with this alias already exists")
    return {"id": s.id}


@router.put("/servers/{server_id}", status_code=204)
async def update_server(server_id: uuid.UUID, body: ServerIn, me: Me, db: DB) -> None:
    view = await View.load(db)
    s = await db.scalar(with_children().where(Server.id == server_id).with_for_update(of=Server))
    if s is None:
        raise NotFound
    before = server_state(s)
    await save_server(db, s, body, view.today)
    b, a = changed(before, server_state(s))
    if a:
        target = ("server", s.id, s.alias)
        audit(db, me.actor, "server.updated", target=target, before=b, after=a)
    await commit(db, "A server with this alias already exists")


@router.delete("/servers/{server_id}", status_code=204)
async def delete_server(server_id: uuid.UUID, me: MeStepUp, db: DB) -> None:
    """Only archived servers can be deleted, so one wrong click cannot erase a live one."""
    s = await db.scalar(with_children().where(Server.id == server_id).with_for_update(of=Server))
    if s is None:
        raise NotFound
    if s.status in LIVE_STATUS:
        raise Conflict("Set the status to cancelled, expired or lost first", code="still_live")
    target = ("server", s.id, s.alias)
    audit(db, me.actor, "server.deleted", target=target, before=server_state(s))
    await db.delete(s)
    await db.commit()


# ---------------------------------------------------------------- sources and evaluations
def children(path: str, model: Any, schema: Any, noun: str) -> None:
    async def label(db: AsyncSession, server_id: uuid.UUID) -> tuple[str, uuid.UUID, str]:
        server = await db.get(Server, server_id)
        if server is None:
            raise NotFound
        return "server", server.id, server.alias

    @router.post(f"/servers/{{server_id}}/{path}", status_code=201, name=f"create_{noun}")
    async def create(server_id: uuid.UUID, body: schema, me: Me, db: DB) -> dict[str, Any]:
        target = await label(db, server_id)
        row = model(id=uuid.uuid4(), server_id=server_id, **body.model_dump())
        db.add(row)
        audit(db, me.actor, f"{noun}.created", target=target, after=trimmed(snapshot(row)))
        await commit(db, "This name is already used on this server")
        return {"id": row.id}

    @router.put(f"/{path}/{{item_id}}", status_code=204, name=f"update_{noun}")
    async def update(item_id: uuid.UUID, body: schema, me: Me, db: DB) -> None:
        row = await fetch(db, model, item_id)
        before = snapshot(row)
        assign(row, body.model_dump())
        b, a = changed(before, snapshot(row))
        if a:
            target = await label(db, row.server_id)
            changes = {"before": trimmed(b), "after": trimmed(a)}
            audit(db, me.actor, f"{noun}.updated", target=target, **changes)
        await commit(db, "This name is already used on this server")

    @router.delete(f"/{path}/{{item_id}}", status_code=204, name=f"delete_{noun}")
    async def delete(item_id: uuid.UUID, me: Me, db: DB) -> None:
        row = await fetch(db, model, item_id)
        target = await label(db, row.server_id)
        audit(db, me.actor, f"{noun}.deleted", target=target, before=trimmed(snapshot(row)))
        await db.delete(row)
        await db.commit()


def trimmed(values: dict[str, Any]) -> dict[str, Any]:
    """Benchmark output can be long; the audit row keeps the start of it."""
    return {k: v[:500] + "…" if isinstance(v, str) and len(v) > 500 else v
            for k, v in values.items()}  # fmt: skip


children("sources", Source, SourceIn, "source")
children("evaluations", Evaluation, EvaluationIn, "evaluation")


# ---------------------------------------------------------------- audit log
def audit_out(x: AuditLog) -> dict[str, Any]:
    keys = ("id", "at", "actor", "action", "target_type", "target_id", "target_label", "before",
            "after", "ip", "user_agent")  # fmt: skip
    return {k: getattr(x, k) for k in keys}


@router.get("/audit")
async def list_audit(
    _: Me,
    db: DB,
    q: Annotated[str, Query(max_length=100)] = "",
    before_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[dict[str, Any]]:
    """Newest first; ``before_id`` pages backwards without skipping rows."""
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if before_id:
        stmt = stmt.where(AuditLog.id < before_id)
    if term := q.strip():
        columns = (AuditLog.action, AuditLog.target_label, AuditLog.actor, AuditLog.ip)
        found = columns[0].icontains(term, autoescape=True)
        for column in columns[1:]:
            found = found | column.icontains(term, autoescape=True)
        stmt = stmt.where(found)
    return [audit_out(x) for x in await db.scalars(stmt)]
