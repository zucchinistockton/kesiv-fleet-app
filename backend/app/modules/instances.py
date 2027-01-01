"""One container with everything that is known about it: record, reality, use, cases, history."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import func, select

from app.core.deps import DB, Me
from app.core.errors import NotFound
from app.models import AbuseCase, Container, ContainerEvent, Node, Server, UsageSample
from app.modules import nodes, orders, reality
from app.modules.fleet import View, with_children

router = APIRouter(tags=["instances"])


@router.get("/servers/{server_id}/instances/{name}")
async def detail(server_id: uuid.UUID, name: str, _: Me, db: DB) -> dict[str, Any]:
    server = await db.scalar(with_children().where(Server.id == server_id))
    if server is None:
        raise NotFound
    view = await View.load(db)
    c = await db.scalar(
        select(Container).where(Container.server_id == server_id, Container.name == name)
    )
    node = await db.scalar(select(Node).where(Node.server_id == server_id))
    record = view.container(c) if c else None
    both = {x["name"]: x for x in reality.compare([record] if record else [],
                                                  node.observed if node else None)}  # fmt: skip
    if name not in both:
        raise NotFound
    found = both[name]
    if node is None or node.observed is None:
        found["differences"] = []  # nobody looks, so nothing differs
    sums: dict[str, Any] | None = None
    cases: list[AbuseCase] = []
    events: list[ContainerEvent] = []
    if c:
        sums = {}
        for key, days in (("day", 1), ("week", 7)):
            stmt = select(func.sum(UsageSample.rx), func.sum(UsageSample.tx)).where(
                UsageSample.container_id == c.id,
                UsageSample.minute > view.now - dt.timedelta(days=days),
            )
            rx, tx = (await db.execute(stmt)).one()
            sums[key] = {"rx": int(rx or 0), "tx": int(tx or 0)}
        open_cases = select(AbuseCase).where(
            AbuseCase.container_id == c.id, AbuseCase.state.not_in(("dismissed", "closed"))
        )
        cases = list(await db.scalars(open_cases.order_by(AbuseCase.last_seen_at.desc())))
        history = select(ContainerEvent).where(ContainerEvent.container_id == c.id)
        events = list(await db.scalars(history.order_by(ContainerEvent.at.desc()).limit(50)))
    return {
        "server": {"id": server.id, "alias": server.alias, "ips": [i.ip for i in server.ips]},
        "node": node and {"state": nodes.state(node, view.now), "last_seen_at": node.last_seen_at},
        **{k: found[k] for k in ("name", "seen", "guard", "differences", "agrees_since")},
        "record": record,
        "usage": (node.usage or {}).get(name) if node else None,
        "traffic": sums,
        "cases": [
            {k: getattr(x, k) for k in ("id", "rule", "level", "state", "last_seen_at")}
            for x in cases
        ],
        "orders": await orders.recent(db, node, name),
        "delete_at": c and c.delete_at,
        "events": [
            {k: getattr(e, k) for k in ("id", "kind", "at", "before", "after", "actor")}
            for e in events
        ],
    }
