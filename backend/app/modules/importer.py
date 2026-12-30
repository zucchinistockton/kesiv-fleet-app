"""Import ``fleet.yaml`` (Phase 0a) or an inventory JSON (a list of hosts with ports and notes).

Preview and apply run the same code; preview rolls back. Existing records are never overwritten,
so importing a file twice changes nothing. A server that is known already gets what it does not have
yet: empty fields, its contract, containers, their end, links and benchmarks. A password in the file
goes straight into the vault and is never echoed: messages name the field, not its value.

The third kind of file is a host's own ``lifecycle.json``; the server it belongs to must be named.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import yaml
from fastapi import APIRouter
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import Actor, audit, plain
from app.core.deps import DB, MeStepUp, Res
from app.core.errors import ApiError, Invalid
from app.core.vault import Vault
from app.models import Container, Evaluation, Provider, ProviderAccount, Server, Source
from app.modules import containers, contracts, lifecycle, prefs, secrets
from app.modules.registry import save_server
from app.schemas import (
    AccountIn,
    Body,
    ContainerIn,
    EvaluationIn,
    ProviderIn,
    ServerIn,
    SourceIn,
)

router = APIRouter(prefix="/import", tags=["import"])
MAX_SERVERS = 1000

# Names used by inventory files for the same thing.
ALIASES = {
    "alias": ("alias", "name", "label", "id"),
    "ip": ("ip", "host", "address", "ipv4", "public_ip"),
    "port": ("port", "ssh_port"),
    "user": ("user", "username", "ssh_user"),
    "secret_ref": ("secret_ref", "password_file", "pw_file", "passwordFile", "key_file", "key"),
    "password": ("password", "pass", "root_password"),
    "notes": ("notes", "note", "description", "comment", "remark"),
    "provider": ("provider", "vendor"),
}


class ImportIn(Body):
    text: str = Field(min_length=1, max_length=900_000)
    apply: bool = False
    server_id: uuid.UUID | None = None  # whose lifecycle.json this is


class Line(BaseModel):
    kind: str
    name: str
    result: str  # create | update | exists | error
    error: str = ""
    password: bool = False  # the file had one; it goes into the vault
    unused: list[str] = []  # keys of the file that have no place here
    filled: list[str] = []  # empty before, now taken from the file
    differs: list[str] = []  # an existing record that says something else; it stays as it is
    container: dict[str, Any] | None = None  # when it ends and what happens then
    form: str = ""  # how a lifecycle.json entry was read
    # Who the audit entry is about; empty for parts of a server that is new itself.
    target: tuple[str, uuid.UUID, str] | None = Field(default=None, exclude=True)


def parse(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text) if text.lstrip()[:1] in "[{" else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as exc:
        # The parser quotes the offending line, which may hold a password: report where, not what.
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark else getattr(exc, "lineno", 0)
        raise Invalid(f"Cannot read the file (line {line})", code="import_unreadable") from None
    if isinstance(data, dict) and isinstance(data.get("servers"), list):
        return data
    if lifecycle.is_lifecycle(data):
        return {"servers": [], "lifecycle": lifecycle.containers(data)}
    return {"servers": list(_inventory(data))}


def _inventory(data: Any) -> Iterator[dict[str, Any]]:
    if isinstance(data, dict):
        inner = next((data[k] for k in ("hosts", "vps", "inventory") if k in data), data)
        if isinstance(inner, dict):
            inner = [{"alias": k, **v} for k, v in inner.items() if isinstance(v, dict)]
        data = inner
    rows = [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    if not rows:
        raise Invalid("No servers found in this file", code="import_empty")
    for row in rows:
        pick = {
            k: next((row[n] for n in names if row.get(n)), None) for k, names in ALIASES.items()
        }
        known = {n for names in ALIASES.values() for n in names}
        yield {
            "alias": pick["alias"] or pick["ip"],
            "provider": pick["provider"],
            "ips": [pick["ip"]] if pick["ip"] else [],
            "ssh": {k: pick[k] for k in ("port", "user", "secret_ref", "password")},
            "notes": pick["notes"],
            "unused": sorted(set(row) - known),
        }


def explain(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False)
    )[:300]


def drop_none(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def address(value: Any) -> dict[str, Any]:
    """``203.0.113.7``, or ``{ip, is_nat, port_range}`` for a server behind a shared address."""
    if not isinstance(value, dict):
        return {"ip": str(value)}
    ports = value.get("port_range")
    if isinstance(ports, list):
        ports = ",".join(str(p) for p in ports)
    # Only a shared address comes with a range, so the range alone says enough.
    out = {"is_nat": ports is not None, **value, "port_range": text_or_none(ports)}
    return {**drop_none(out), "ip": str(value.get("ip"))}


def server_body(r: dict[str, Any], provider: uuid.UUID | None, account: uuid.UUID | None) -> Any:
    loc, spec, ssh = (r.get(k) or {} for k in ("location", "specs", "ssh"))
    c = r.get("contract")
    contract = c and drop_none(
        {
            "started_on": c.get("started"),
            "cycle": c.get("cycle"),
            "currency": c.get("currency"),
            # str() keeps 18.66 exact: YAML hands out floats
            "price": text_or_none(c.get("price")),
            "renewal_price": text_or_none(c.get("renewal_price")),
            "next_due_on": c.get("next_due"),
            "auto_renew": c.get("auto_renew"),
            "promo_code": text_or_none(c.get("promo_code")),
            "order_ref": text_or_none(c.get("order_ref")),
            "invoice_urls": c.get("invoice_urls"),
        }
    )
    status = r.get("status") or "active"
    if c and c.get("cancel_at_period_end") and status == "active":
        status = "cancelling"
    return ServerIn.model_validate(
        drop_none(
            {
                "alias": text_or_none(r.get("alias")),
                "provider_id": provider,
                "account_id": account,
                "status": status,
                "hostname": r.get("hostname"),
                "country": loc.get("country"),
                "city": loc.get("city"),
                "datacenter": loc.get("datacenter"),
                "vcpu": spec.get("vcpu"),
                "ram_mb": spec.get("ram_mb"),
                "disk_gb": spec.get("disk_gb"),
                "bandwidth_mbps": spec.get("bandwidth_mbps"),
                "traffic_quota_gb": spec.get("traffic_gb"),
                "virt_type": spec.get("virt"),
                "os": r.get("os"),
                "ips": [address(ip) for ip in r.get("ips") or []],
                "route_tags": r.get("route_tags"),
                "role_tags": r.get("role_tags"),
                "ssh_port": ssh.get("port"),
                "ssh_user": ssh.get("user"),
                "secret_ref": text_or_none(ssh.get("secret_ref")),
                "notes": text_or_none(r.get("notes") or r.get("note")),
                "contract": contract,
            }
        )
    )


async def load(db: AsyncSession, vault: Vault, data: dict[str, Any], actor: Actor) -> list[Line]:
    out: list[Line] = []
    p = await prefs.load(db)
    providers = {
        p.name.lower(): p.id for p in await db.scalars(select(Provider).order_by(Provider.name))
    }
    accounts = {(a.provider_id, a.login): a.id for a in await db.scalars(select(ProviderAccount))}
    aliases: dict[str, uuid.UUID] = {
        a.lower(): i for a, i in (await db.execute(select(Server.alias, Server.id))).all()
    }
    # ids used inside the file ("racknerd", "rn-main") -> database ids
    provider_ids: dict[str, uuid.UUID] = {}
    account_ids: dict[str, uuid.UUID] = {}

    async def add_provider(key: str, fields: dict[str, Any]) -> None:
        body = ProviderIn.model_validate(drop_none(fields))
        known = providers.get(body.name.lower())
        if known is None:
            row = Provider(id=uuid.uuid4(), **body.model_dump())
            db.add(row)
            await db.flush()
            known = providers[body.name.lower()] = row.id
            target = ("provider", known, body.name)
            out.append(Line(kind="provider", name=body.name, result="create", target=target))
        else:
            out.append(Line(kind="provider", name=body.name, result="exists"))
        provider_ids[key] = known

    keep = ("website", "panel_url", "affiliate_url", "support_contact", "rating",
            "tos_allows_resale", "tos_allows_proxy", "notes")  # fmt: skip
    for r in data.get("providers") or []:
        name = str(r.get("name") or r.get("id") or "?")
        try:
            await add_provider(
                str(r.get("id") or name), {"name": name, **{k: r.get(k) for k in keep}}
            )
        except ValidationError as exc:
            out.append(Line(kind="provider", name=name, result="error", error=explain(exc)))

    for r in data.get("accounts") or []:
        login = str(r.get("login") or "?")
        provider = provider_ids.get(str(r.get("provider")))
        try:
            body = AccountIn.model_validate(
                drop_none(
                    {
                        "provider_id": provider,
                        "login": login,
                        "secret_ref": text_or_none(r.get("secret_ref")),
                        "twofa_method": r.get("twofa"),
                        "payment_method": r.get("payment_method"),
                        "notes": r.get("notes"),
                    }
                )
            )
        except ValidationError as exc:
            out.append(Line(kind="account", name=login, result="error", error=explain(exc)))
            continue
        known = accounts.get((body.provider_id, body.login))
        if known is None:
            row = ProviderAccount(id=uuid.uuid4(), **body.model_dump())
            db.add(row)
            await db.flush()
            known = accounts[(body.provider_id, body.login)] = row.id
        else:
            out.append(Line(kind="account", name=login, result="exists"))
            account_ids[str(r.get("id") or login)] = known
            continue
        account_ids[str(r.get("id") or login)] = known
        target = ("account", known, login)
        out.append(Line(kind="account", name=login, result="create", target=target))

    for r in data["servers"][:MAX_SERVERS]:
        if not isinstance(r, dict):
            continue
        name = str(r.get("alias") or "?")
        try:
            if known := aliases.get(name.lower()):
                provider_key = text_or_none(r.get("provider"))
                if provider_key and provider_key not in provider_ids:
                    await add_provider(provider_key, {"name": provider_key})
                account = account_ids.get(str(r.get("account")))
                out.append(
                    await _fill(db, known, r, provider_ids.get(provider_key or ""), account, p)
                )
                out += await _additions(db, known, name, kids_of(r, known, p.timezone), p, actor)
                continue
            provider_key = text_or_none(r.get("provider"))
            if provider_key and provider_key not in provider_ids:
                await add_provider(provider_key, {"name": provider_key})
            owner = (provider_ids.get(provider_key or ""), account_ids.get(str(r.get("account"))))
            lines, aliases[name.lower()] = await _server(db, vault, r, *owner, p, actor)
            out += lines
        except ValidationError as exc:
            out.append(Line(kind="server", name=name, result="error", error=explain(exc)))
        except ApiError as exc:
            out.append(Line(kind="server", name=name, result="error", error=exc.message))
    return out


# ---------------------------------------------------------------- what hangs off a server
@dataclass
class Kid:
    """A container, link or benchmark from the file."""

    kind: str
    name: str
    row: Container | Source | Evaluation
    key: tuple[Any, ...]  # what makes two of them the same
    form: str = ""


def key_of(row: Container | Source | Evaluation) -> tuple[Any, ...]:
    if isinstance(row, Container):
        return ("container", row.name)
    if isinstance(row, Source):
        return ("source", row.url) if row.url else ("source", None, row.kind, row.title, row.note)
    return ("evaluation", row.tool.lower(), row.run_on, row.summary)


def kid(kind: str, name: str, row: Any, form: str = "") -> Kid:
    return Kid(kind, name, row, key_of(row), form)


def box(x: dict[str, Any], server_id: uuid.UUID, tz: str) -> Kid:
    names = ("name", "role", "customer", "expires_source", "cycle", "auto_renew", "grace_days",
             "freeze_days", "auto_destroy")  # fmt: skip
    # Files written for Phase 0 carry the day and, next to it, the exact time.
    ends = x.get("expires_at_exact") or x.get("expires_at")
    fields = {k: x.get(k) for k in names} | {"expires_at": ends, "notes": x.get("note")}
    b = ContainerIn.model_validate(drop_none(fields))
    return kid("container", b.name, containers.new(server_id, b, tz), x.get("form", ""))


def kids_of(r: dict[str, Any], server_id: uuid.UUID, tz: str) -> list[Kid]:
    """Everything is validated before anything is added, so a bad entry leaves no half server."""
    kids = [box(x, server_id, tz) for x in r.get("containers") or []]
    for x in r.get("sources") or []:
        fields = {k: x.get(k) for k in ("kind", "url", "title")} | {"note": x.get("excerpt")}
        v = SourceIn.model_validate(drop_none(fields))
        row = Source(id=uuid.uuid4(), server_id=server_id, **v.model_dump())
        kids.append(kid("source", v.title or v.url or v.kind, row))
    for x in r.get("evaluations") or []:
        fields = {"tool": x.get("tool"), "run_on": x.get("date"), "summary": x.get("summary"),
                  "score": x.get("score")}  # fmt: skip
        e = EvaluationIn.model_validate(drop_none(fields))
        done = Evaluation(id=uuid.uuid4(), server_id=server_id, **e.model_dump())
        kids.append(kid("evaluation", f"{e.tool} {e.run_on or ''}".strip(), done))
    twice = [k.name for n, k in enumerate(kids) if k.key in {x.key for x in kids[:n]}]
    if twice:
        raise Invalid(f"Twice in the file: {', '.join(twice)[:200]}", code="import_twice")
    return kids


def end_of(c: Container, p: prefs.Prefs) -> dict[str, Any]:
    shown = containers.out(c, dt.datetime.now(dt.UTC), p.timezone)
    keys = ("expires_at", "grace_days", "freeze_days", "auto_destroy", "state")
    return {k: plain(shown[k]) for k in keys}


def differing(old: Container, new: Container) -> list[str]:
    """What the file says otherwise about when a container ends, so the owner can decide."""
    names = ("expires_at", "grace_days", "freeze_days", "auto_destroy")
    return [n for n in names if getattr(old, n) != getattr(new, n)]


def add(db: AsyncSession, alias: str, k: Kid, p: prefs.Prefs, actor: Actor) -> Line:
    db.add(k.row)
    line = Line(kind=k.kind, name=f"{alias} / {k.name}"[:200], result="create", form=k.form)
    if isinstance(k.row, Container):
        containers.event(db, k.row, "created", actor, after=containers.state_of(k.row))
        line.container = end_of(k.row, p)
    return line


async def _additions(
    db: AsyncSession,
    server_id: uuid.UUID,
    alias: str,
    kids: list[Kid],
    p: prefs.Prefs,
    actor: Actor,
) -> list[Line]:
    """The parts a known server does not have yet. What it has stays as it is."""
    have: dict[tuple[Any, ...], Any] = {}
    for model in (Container, Source, Evaluation):
        for row in await db.scalars(select(model).where(model.server_id == server_id)):
            have[key_of(row)] = row
    out = []
    for k in kids:
        old = have.get(k.key)
        if old is None:
            line = add(db, alias, k, p, actor)
            line.target = ("server", server_id, alias)
        else:
            line = Line(kind=k.kind, name=f"{alias} / {k.name}"[:200], result="exists", form=k.form)
            if isinstance(old, Container) and isinstance(k.row, Container):
                if old.expires_at is None and k.row.expires_at is not None:
                    await _set_end(db, server_id, old, k.row, p, actor)
                    line.result, line.filled = "update", ["expires_at"]
                line.differs = differing(old, k.row)
                line.container = end_of(k.row, p)
        out.append(line)
    await db.flush()
    return out


async def _set_end(
    db: AsyncSession,
    server_id: uuid.UUID,
    old: Container,
    new: Container,
    p: prefs.Prefs,
    actor: Actor,
) -> None:
    """The end and what belongs to it; who uses the container and the notes stay."""
    names = ("expires_at", "expires_source", "cycle", "auto_renew", "grace_days", "freeze_days",
             "auto_destroy")  # fmt: skip
    values = containers.values_of(old) | {n: getattr(new, n) for n in names}
    server = await db.get_one(Server, server_id)
    containers.change(db, server, old, ContainerIn(**values), actor, p.timezone)


async def _fill(
    db: AsyncSession,
    server_id: uuid.UUID,
    r: dict[str, Any],
    provider: uuid.UUID | None,
    account: uuid.UUID | None,
    p: prefs.Prefs,
) -> Line:
    """Complete a known server from the file. Only what is empty; nothing is replaced."""
    stmt = select(Server).where(Server.id == server_id)
    children = (selectinload(Server.ips), selectinload(Server.contract))
    s = (await db.scalars(stmt.options(*children))).one()
    body = server_body(r, provider, account)
    line = Line(kind="server", name=body.alias, result="exists")
    line.target = ("server", s.id, s.alias)
    if s.provider_id and provider and s.provider_id != provider:
        account = None  # an account of another provider than the one on record
    given = body.model_dump(exclude={"alias", "status", "ips", "contract", "account_id"})
    given["account_id"] = account
    for key, value in given.items():
        if value not in (None, "", []) and getattr(s, key) in (None, "", []):
            setattr(s, key, value)
            line.filled.append(key)
    if "account_id" in line.filled:
        owner = await db.get_one(ProviderAccount, s.account_id)
        if owner.provider_id != s.provider_id:
            raise Invalid("This account belongs to another provider", field="account_id")
    ranges = {i.ip: i for i in body.ips if i.port_range}
    for i in s.ips:
        if i.port_range is None and (found := ranges.get(str(i.ip))):
            i.is_nat, i.port_range = True, found.port_range
            line.filled.append("port_range")
    if s.contract is None and body.contract:
        contracts.apply(db, s, body.contract, p.today())
        line.filled.append("contract")
    if line.filled:
        line.result = "update"
        await db.flush()
    return line


async def _server(
    db: AsyncSession,
    vault: Vault,
    r: dict[str, Any],
    provider: uuid.UUID | None,
    account: uuid.UUID | None,
    p: prefs.Prefs,
    actor: Actor,
) -> tuple[list[Line], uuid.UUID]:
    """Add one server with everything below it."""
    body, server_id = server_body(r, provider, account), uuid.uuid4()
    kids = kids_of(r, server_id, p.timezone)
    s = Server(id=server_id, ips=[], contract=None)
    await save_server(db, s, body, p.today())
    db.add(s)
    await db.flush()
    line = Line(kind="server", name=body.alias, result="create", unused=r.get("unused") or [])
    line.target = ("server", server_id, body.alias)
    if password := (r.get("ssh") or {}).get("password"):
        _, version = secrets.create(
            db, vault, str(password), server_id=server_id, label="root password", kind="password"
        )
        await db.flush()
        db.add(version)
        line.password = True
    lines = [line, *(add(db, body.alias, k, p, actor) for k in kids)]
    await db.flush()
    return lines, server_id


async def _lifecycle(
    db: AsyncSession, entries: list[dict[str, Any]], server_id: uuid.UUID | None, actor: Actor
) -> list[Line]:
    server = await db.get(Server, server_id) if server_id else None
    if server is None:
        raise Invalid("Choose the server this file comes from", code="import_needs_server")
    p = await prefs.load(db)
    out = []
    for x in entries:
        try:
            kids = [box(x, server.id, p.timezone)]
        except ValidationError as exc:
            name = f"{server.alias} / {x['name']}"[:200]
            out.append(Line(kind="container", name=name, result="error", error=explain(exc)))
            continue
        out += await _additions(db, server.id, server.alias, kids, p, actor)
    return out


@router.post("")
async def run(body: ImportIn, me: MeStepUp, db: DB, res: Res) -> dict[str, Any]:
    data = parse(body.text)
    if entries := data.get("lifecycle"):
        lines = await _lifecycle(db, entries, body.server_id, me.actor)
    else:
        lines = await load(db, res.vault, data, me.actor)
    created = [line for line in lines if line.result in ("create", "update")]
    if body.apply and created:
        for line in created:
            if line.target:
                more = {} if line.target[0] == line.kind else {"name": line.name}
                if line.filled:
                    more["filled"] = line.filled
                audit(db, me.actor, f"{line.kind}.imported", target=line.target, after=more or None)
        await db.commit()
    else:
        await db.rollback()
    return {"applied": body.apply, "lines": [x.model_dump() for x in lines]}
