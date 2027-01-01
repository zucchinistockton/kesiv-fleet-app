"""What cannot wait for the hourly jobs, done by the console process every few seconds: sign the
certificates of nodes, send urgent alerts, and say when a node went silent."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import pki
from app.core.audit import SYSTEM, audit
from app.core.deps import Resources
from app.core.errors import Upstream
from app.models import CertificateRequest, Node, Server
from app.modules import abuse, nodes, orders, prefs, secrets, telegram

log = logging.getLogger("app.watch")
EVERY_S = 3
SLOW_S = 15  # alerts and silent nodes
SILENT = dt.timedelta(minutes=3)


async def sign(res: Resources, db: AsyncSession, now: dt.datetime) -> int:
    stmt = (
        select(CertificateRequest)
        .where(CertificateRequest.certificate.is_(None), CertificateRequest.refused.is_(None))
        .limit(20)
        .with_for_update(skip_locked=True)
    )
    waiting = (await db.scalars(stmt)).all()
    if not waiting:
        return 0
    authority = await nodes.authority(db, res.vault, now)
    for r in waiting:
        node = await db.get(Node, r.node_id, with_for_update=True) if r.node_id else None
        if r.node_id and (node is None or node.revoked_at is not None):
            r.refused = "revoked"
            continue
        try:
            signed = pki.sign(authority, r.csr, r.node_id, now)
        except pki.BadRequest as exc:
            r.refused = str(exc)[:200]
            log.warning("refused a certificate request: %s", r.refused)
            continue
        if node is None:
            r.certificate = signed.pem + pki.certificate_of(authority)
            continue
        r.certificate = signed.pem
        if r.enrolment_id:
            node.cert_serial, node.cert_until = signed.serial, signed.until
            node.next_serial = node.next_until = None
            server = await db.get(Server, node.server_id)
            target = ("server", node.server_id, server.alias if server else None)
            audit(db, SYSTEM, "node.enrolled", target=target)
        else:
            node.next_serial, node.next_until = signed.serial, signed.until
    await db.commit()
    return len(waiting)


async def silent(res: Resources, db: AsyncSession, now: dt.datetime) -> int:
    """One message when a node has said nothing for three minutes, not one a minute."""
    stmt = (
        select(Node, Server.alias)
        .join(Server, Server.id == Node.server_id)
        .where(
            Node.revoked_at.is_(None),
            Node.last_seen_at < now - SILENT,
            Node.offline_alerted_at.is_(None),
        )
        .with_for_update(of=Node, skip_locked=True)
    )
    gone = (await db.execute(stmt)).all()
    if not gone:
        return 0
    p = await prefs.load(db)
    token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
    if token and p.telegram_chat_id:
        rows = [{"server": alias, "at": n.last_seen_at} for n, alias in gone]
        text = telegram.silent_message(rows, p.language, p.timezone)
        await telegram.send(res.http, token, p.telegram_chat_id, text)
    for node, _ in gone:
        node.offline_alerted_at = now
    await db.commit()
    return len(gone)


async def once(res: Resources, now: dt.datetime, *, slow: bool) -> None:
    steps = [sign]
    if slow:
        steps += [silent, urgent, observe, orders.follow]
    for step in steps:
        try:
            async with res.db() as db:
                await step(res, db, now)
        except Exception as exc:
            # Class name only, as in app.jobs: a message can carry the bot token.
            reason = exc.message if isinstance(exc, Upstream) else type(exc).__name__
            log.error("%s failed: %s", step.__name__, reason)


async def urgent(res: Resources, db: AsyncSession, now: dt.datetime) -> int:
    await abuse.alert(res, db, now, summary=False)
    return 0


async def observe(_: Resources, db: AsyncSession, now: dt.datetime) -> int:
    await nodes.observe(db, now)
    return 0


async def loop(res: Resources) -> None:
    turn = 0
    while True:
        await once(res, dt.datetime.now(dt.UTC), slow=turn % (SLOW_S // EVERY_S) == 0)
        turn += 1
        await asyncio.sleep(EVERY_S)
