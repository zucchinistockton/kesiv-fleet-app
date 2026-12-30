"""Read side of the registry: one shape for a server, used by lists, details and the dashboard."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import plain
from app.core.dates import CYCLE_MONTHS, in_zone, next_period
from app.core.money import convert, from_minor
from app.models import (
    LIVE_STATUS,
    AbuseCase,
    Container,
    Contract,
    FxRate,
    Node,
    Provider,
    ProviderAccount,
    Secret,
    Server,
)
from app.modules import containers, prefs, reality, telegram
from app.modules.contracts import due_price, monthly_cost, renewal_expected

CENT = Decimal("0.01")


def money(minor: int | None, currency: str) -> str | None:
    if minor is None:
        return None
    value = from_minor(minor, currency)
    # USDT has 6 decimals on chain; "12.50" reads better than "12.500000".
    return str(value.quantize(CENT)) if value == value.quantize(CENT) else str(value.normalize())


async def latest_rates(db: AsyncSession) -> tuple[dt.date | None, dict[str, Decimal]]:
    day = await db.scalar(select(func.max(FxRate.rate_date)))
    if day is None:
        return None, {}
    rows = await db.execute(select(FxRate.currency, FxRate.per_eur).where(FxRate.rate_date == day))
    return day, {"EUR": Decimal(1), **{c: r for c, r in rows.all()}}


@dataclass
class View:
    """Lookups shared by all rows, loaded once so the list needs no query per server."""

    prefs: prefs.Prefs
    now: dt.datetime
    today: dt.date
    fx_date: dt.date | None
    rates: Mapping[str, Decimal]
    providers: dict[Any, Provider]
    accounts: dict[Any, ProviderAccount]
    secrets: dict[Any, int]
    boxes: dict[Any, int]

    @classmethod
    async def load(cls, db: AsyncSession, now: dt.datetime | None = None) -> View:
        p = await prefs.load(db)
        now = now or dt.datetime.now(dt.UTC)
        fx_date, rates = await latest_rates(db)
        counted = select(Secret.server_id, func.count()).group_by(Secret.server_id)
        boxes = select(Container.server_id, func.count()).group_by(Container.server_id)
        return cls(
            prefs=p,
            now=now,
            today=in_zone(now, p.timezone).date(),
            fx_date=fx_date,
            rates=rates,
            providers={x.id: x for x in await db.scalars(select(Provider))},
            accounts={x.id: x for x in await db.scalars(select(ProviderAccount))},
            secrets={k: n for k, n in (await db.execute(counted)).all()},
            boxes={k: n for k, n in (await db.execute(boxes)).all()},
        )

    def in_report_currency(self, amount: Decimal | None, currency: str) -> Decimal | None:
        if amount is None or amount == 0:
            return amount
        return convert(amount, currency, self.prefs.report_currency, self.rates)

    # ------------------------------------------------------------ rows
    def contract(self, c: Contract) -> dict[str, Any]:
        cost = self.in_report_currency(monthly_cost(c), c.currency)
        due = c.next_due_on
        return {
            "started_on": c.started_on,
            "cycle": c.cycle,
            "currency": c.currency,
            "price": money(c.price_minor, c.currency),
            "renewal_price": money(c.renewal_price_minor, c.currency),
            "due_price": money(due_price(c), c.currency),
            "next_due_on": due,
            "days_left": (due - self.today).days if due else None,
            "following_due_on": next_period(due, c.cycle, c.anchor_day) if due else None,
            "auto_renew": c.auto_renew,
            "cancel_at_period_end": c.cancel_at_period_end,
            "renewal_expected": renewal_expected(c, self.today),
            "promo_code": c.promo_code,
            "order_ref": c.order_ref,
            "invoice_urls": c.invoice_urls,
            "monthly_cost": None if cost is None else str(cost.quantize(CENT)),
        }

    def missing(self, s: Server) -> list[str]:
        """What the owner should still fill in; archived machines are left alone."""
        if s.status not in LIVE_STATUS:
            return []
        c, gaps = s.contract, []
        if s.provider_id is None:
            gaps.append("provider")
        if s.account_id is None:
            gaps.append("account")
        if not s.ips:
            gaps.append("ips")
        if not self.secrets.get(s.id) and not s.secret_ref:
            gaps.append("credential")
        if c is None:
            gaps.append("contract")
        elif c.cycle in CYCLE_MONTHS:
            if c.next_due_on is None:
                gaps.append("next_due")
            if due_price(c) is None:
                gaps.append("price")
            elif self.in_report_currency(monthly_cost(c), c.currency) is None:
                gaps.append("fx_rate")
        return gaps

    def server(self, s: Server) -> dict[str, Any]:
        provider = self.providers.get(s.provider_id)
        account = self.accounts.get(s.account_id)
        plain_columns = (
            "id", "alias", "hostname", "status", "virt_type", "country", "city", "datacenter",
            "vcpu", "ram_mb", "disk_gb", "bandwidth_mbps", "traffic_quota_gb", "os", "role_tags",
            "route_tags", "ssh_port", "ssh_user", "secret_ref", "notes", "updated_at",
        )  # fmt: skip
        return {
            **{k: getattr(s, k) for k in plain_columns},
            "provider": provider
            and {"id": provider.id, "name": provider.name, "panel_url": provider.panel_url},
            "account": account and {"id": account.id, "login": account.login},
            "ips": [
                {"ip": str(i.ip).split("/")[0], "is_nat": i.is_nat, "port_range": i.port_range}
                for i in s.ips
            ],
            "contract": self.contract(s.contract) if s.contract else None,
            "secrets_count": self.secrets.get(s.id, 0),
            "containers_count": self.boxes.get(s.id, 0),
            "missing": self.missing(s),
        }

    def container(self, c: Container) -> dict[str, Any]:
        return containers.out(c, self.now, self.prefs.timezone)


def with_children() -> Any:
    return select(Server).options(selectinload(Server.ips), selectinload(Server.contract))


async def open_cases(db: AsyncSession) -> dict[str, int]:
    """Cases nobody has looked at yet, by level."""
    stmt = select(AbuseCase.level, func.count()).where(AbuseCase.state.in_(("open", "appealed")))
    return {level: n for level, n in (await db.execute(stmt.group_by(AbuseCase.level))).all()}


async def nodes_that_differ(db: AsyncSession, view: View) -> list[dict[str, Any]]:
    """Servers whose agent sees something else than what is on record."""
    stmt = select(Node, Server.alias).join(Server, Server.id == Node.server_id)
    stmt = stmt.where(Node.revoked_at.is_(None), Node.observed.is_not(None)).order_by(Server.alias)
    rows = (await db.execute(stmt)).all()
    records = await containers.by_server(db, [n.server_id for n, _ in rows])
    out = []
    for node, alias in rows:
        seen = [view.container(c) for c in records[node.server_id]]
        names = [r["name"] for r in reality.compare(seen, node.observed) if r["differences"]]
        if names:
            out.append({"id": node.server_id, "alias": alias, "containers": names})
    return out


def at_risk(view: View, servers: list[Server], boxes: list[Container]) -> list[dict[str, Any]]:
    """Servers that end, or may already have ended, before the containers on them do.

    ``gone``: the server is no longer live. ``expiring``: it is set to expire. ``unconfirmed``: its
    automatic renewal was never confirmed. ``unpaid``: it is paid for a shorter time and does not
    renew by itself. A contract that renews itself is no risk before its due date.
    """
    held = defaultdict(list)
    for box in boxes:
        row = view.container(box)
        if row["state"] in ("active", "grace"):
            held[box.server_id].append(row)
    out = []
    for s in servers:
        c, rows = s.contract, held[s.id]
        paid_until = c.next_due_on if c else None
        if s.status not in LIVE_STATUS:
            reason = "gone"
        elif c is None or paid_until is None:
            continue  # listed under what is missing
        elif c.cancel_at_period_end:
            reason = "expiring"
        elif renewal_expected(c, view.today):
            reason = "unconfirmed"
        elif c.auto_renew:
            continue
        else:
            reason = "unpaid"
        if reason in ("expiring", "unpaid"):
            # A container without an end is meant to stay.
            rows = [
                r for r in rows if r["expires_at"] is None or r["expires_at"].date() > paid_until
            ]
        if rows:
            rows.sort(key=lambda r: r["name"])
            names = [{k: r[k] for k in ("id", "name", "expires_at")} for r in rows]
            out.append({"id": s.id, "alias": s.alias, "reason": reason, "paid_until": paid_until,
                        "containers": names})  # fmt: skip
    order = ("gone", "unconfirmed", "expiring", "unpaid")
    return sorted(out, key=lambda r: (order.index(r["reason"]), r["alias"].lower()))


# How old the last success may be before the dashboard says so.
STALE = {
    "jobs_ok": dt.timedelta(hours=3),
    "backup_ok": dt.timedelta(hours=36),
    "offsite_ok": dt.timedelta(hours=36),
}


async def problems(db: AsyncSession, p: prefs.Prefs) -> list[dict[str, Any]]:
    """What keeps reminders or backups from working. A stopped timer or a missing bot is silent,
    and silence looks exactly like "nothing is due"."""
    out: list[dict[str, Any]] = []
    if not p.telegram_chat_id or not await telegram.connected(db):
        out.append({"code": "reminders_off", "since": None})
    for key, limit in STALE.items():
        row = await prefs.read(db, key)
        since = dt.datetime.fromisoformat(str(row["at"])) if row else None
        if since is None and key == "offsite_ok":
            out.append({"code": "offsite_off", "since": None})
        elif since is None or dt.datetime.now(dt.UTC) - since > limit:
            out.append({"code": key.replace("_ok", "_stale"), "since": since})
    return out


async def dashboard(db: AsyncSession) -> dict[str, Any]:
    view = await View.load(db)
    servers = list(await db.scalars(with_children()))
    rows = [view.server(s) for s in servers]
    status: dict[str, int] = defaultdict(int)
    by_provider: dict[str, Decimal] = defaultdict(Decimal)
    by_role: dict[str, Decimal] = defaultdict(Decimal)
    by_currency: dict[str, Decimal] = defaultdict(Decimal)
    total, unpriced = Decimal(0), 0
    for r in rows:
        status[r["status"]] += 1
        c = r["contract"]
        if r["status"] not in LIVE_STATUS or c is None:
            continue
        if c["monthly_cost"] is None:
            unpriced += 1
            continue
        cost = Decimal(c["monthly_cost"])
        total += cost
        by_provider[r["provider"]["name"] if r["provider"] else ""] += cost
        by_currency[c["currency"]] += cost
        # A server with two roles is split between them, so the parts add up to the total.
        for role in r["role_tags"] or [""]:
            by_role[role] += cost / max(1, len(r["role_tags"]))

    def ranked(parts: dict[str, Decimal]) -> list[dict[str, str]]:
        ordered = sorted(parts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [{"name": k, "monthly": str(v.quantize(CENT))} for k, v in ordered if v]

    live = [r for r in rows if r["status"] in LIVE_STATUS]
    due = [r for r in live if r["contract"] and r["contract"]["days_left"] is not None]
    names = {r["id"]: r["alias"] for r in rows}
    records = list(await db.scalars(select(Container)))
    boxes = [view.container(c) for c in records]
    soon = [b for b in boxes if b["days_left"] is not None and b["days_left"] <= 30]
    return {
        "today": view.today,
        "problems": await problems(db, view.prefs),
        "currency": view.prefs.report_currency,
        "fx_date": view.fx_date,
        "servers_total": len(rows),
        "servers_live": len(live),
        "status": status,
        "monthly": str(total.quantize(CENT)),
        "yearly": str((total * 12).quantize(CENT)),
        "unpriced": unpriced,
        "by_provider": ranked(by_provider),
        "by_role": ranked(by_role),
        "by_currency": ranked(by_currency),
        "renewals": sorted(
            (r for r in due if r["contract"]["days_left"] <= 30),
            key=lambda r: (r["contract"]["days_left"], r["alias"]),
        ),
        "containers": sorted(
            ({**b, "server": names[b["server_id"]]} for b in soon), key=lambda b: b["expires_at"]
        ),
        "at_risk": at_risk(view, servers, records),
        "abuse_open": await open_cases(db),
        "differs": await nodes_that_differ(db, view),
        "missing": [
            {"id": r["id"], "alias": r["alias"], "gaps": r["missing"]}
            for r in sorted(live, key=lambda r: r["alias"].lower())
            if r["missing"]
        ],
    }


def event_out(e: Any) -> dict[str, Any]:
    amount = money(e.amount_minor, e.currency) if e.currency else None
    keys = ("id", "kind", "at", "due_before", "due_after", "currency", "note", "automatic")
    return {**{k: plain(getattr(e, k)) for k in keys}, "amount": amount}
