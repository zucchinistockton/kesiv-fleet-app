"""The listener for node agents: a separate process and port, only ``/agent/v1/*``.

A node is treated as hostile. It is known by its certificate alone, it can only write about its own
server, and this process holds no vault key and cannot sign: the console does that (``app.watch``).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import logging
import os
import ssl
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

import uvicorn
from cryptography import x509
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import AwareDatetime, Field, StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uvicorn.protocols.http.h11_impl import H11Protocol

from app.core import pki
from app.core.config import Settings
from app.core.dates import in_zone
from app.core.db import make_engine, make_sessionmaker
from app.core.errors import Forbidden, NotFound, Unauthorized, install_error_handlers
from app.models import (
    CertificateRequest,
    Container,
    ContainerOrder,
    Node,
    NodeEnrolment,
    ServerDay,
)
from app.modules import abuse, prefs
from app.modules.abuse_rules import Address, Count, Percent, Sample, Strict

log = logging.getLogger("app.agents")
MAX_BODY = 2 * 1024 * 1024
HOLD_S = 20  # the agent waits 30 seconds for an answer

Short = Annotated[str, StringConstraints(max_length=200)]
Csr = Annotated[str, StringConstraints(max_length=4000)]


# ---------------------------------------------------------------- what a node may say
class Runtime(Strict):
    kind: Literal["incus", "lxd"]
    version: Short = ""
    changes: bool = False  # can this driver change anything? (issue #13)


class Facts(Strict):
    hostname: Short = ""
    os: Short = ""
    kernel: Short = ""
    boot_id: Short = ""
    uptime_s: Count = 0
    cpus: Count = 0
    cpu_model: Short = ""
    cpu: Percent | None = None  # of all processors, in the last minute
    load1: Percent = 0
    memory: Count = 0  # bytes
    memory_free: Count = 0
    swap: Count = 0
    swap_free: Count = 0
    disk: Count = 0
    disk_free: Count = 0
    card: Short = ""  # the one with the default route
    addresses: Annotated[list[Address], Field(max_length=16, default_factory=list)]
    rx: Count = 0  # bytes of that card since the server started
    tx: Count = 0
    runtimes: Annotated[list[Runtime], Field(max_length=4, default_factory=list)]
    # Why something could not be read, for example "connection events are off on this host".
    gaps: Annotated[list[Short], Field(max_length=20, default_factory=list)]


class PortRule(Strict):
    protocol: Literal["tcp", "udp", "unix", ""] = ""
    listen: Short = ""
    connect: Short = ""
    nat: bool = False
    note: Short = ""


class SeenLimits(Strict):
    cpu: Short = ""
    memory: Short = ""
    disk: Short = ""
    processes: Short = ""
    ingress: Short = ""
    egress: Short = ""


class Seen(Strict):
    """One container as the runtime shows it. No ``user.*`` value is ever sent."""

    name: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    runtime: Literal["incus", "lxd"]
    state: Literal["running", "stopped", "frozen", "error"]
    vm: bool = False
    image: Short = ""
    created_at: AwareDatetime | None = None
    autostart: bool = False
    addresses: Annotated[list[Address], Field(max_length=16, default_factory=list)]
    limits: Annotated[SeenLimits, Field(default_factory=SeenLimits)]
    ports: Annotated[list[PortRule], Field(max_length=300, default_factory=list)]
    # Names of settings that look like a password in plain text; never their values.
    secrets: Annotated[list[Short], Field(max_length=20, default_factory=list)]
    # Root on the server allows the console to change it.
    managed: bool = False


class Use(Strict):
    """What a running container takes right now. Only shown; the rules look at samples."""

    started_at: AwareDatetime | None = None
    cpu: Percent | None = None
    cores: Percent = 0
    memory: Count = 0  # bytes
    memory_limit: Count = 0
    disk: Count = 0
    disk_limit: Count = 0
    processes: Count = 0
    rx: Count = 0
    tx: Count = 0
    connections: Count = 0


class Guard(Strict):
    """An entry of the host's own lifecycle.json, dates and days only."""

    expires_at: Short | None = None
    grace_days: Count | None = None
    expiry_grace_days: Count | None = None
    freeze_grace_days: Count | None = None
    auto_destroy: bool = True
    state: Short | None = None


class ReportIn(Strict):
    version: Short
    facts: Facts
    containers: Annotated[list[Seen], Field(max_length=500)]
    missed: bool = False  # the runtime did not answer, so the list says nothing
    guard: Annotated[dict[Short, Guard], Field(max_length=500, default_factory=dict)]
    samples: Annotated[dict[Short, Annotated[list[Sample], Field(max_length=60)]],
                       Field(max_length=500, default_factory=dict)]  # fmt: skip
    usage: Annotated[dict[Short, Use], Field(max_length=500, default_factory=dict)]


class Result(Strict):
    id: uuid.UUID
    ok: bool
    error: Short = ""


class OrdersIn(Strict):
    results: Annotated[list[Result], Field(max_length=50)]


class EnrolIn(Strict):
    id: uuid.UUID
    secret: Annotated[str, StringConstraints(max_length=100)]
    csr: Csr


class RenewIn(Strict):
    csr: Csr


# ---------------------------------------------------------------- who is calling
class PeerCertProtocol(H11Protocol):
    """Hands the verified client certificate of the connection to the app."""

    def connection_made(self, transport: Any) -> None:
        super().connection_made(transport)
        link = transport.get_extra_info("ssl_object")
        der = link.getpeercert(binary_form=True) if link else None
        inner = self.app

        async def app(scope: Any, receive: Any, send: Any) -> None:
            await inner({**scope, "peer_certificate": der}, receive, send)

        self.app = app


async def session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db() as db:
        yield db


DB = Annotated[AsyncSession, Depends(session)]


async def caller(request: Request, db: DB) -> Node:
    """TLS has checked the chain and the dates; the database knows whether it still counts."""
    der = request.scope.get("peer_certificate")
    if not der:
        raise Unauthorized("No certificate")
    serial = f"{x509.load_der_x509_certificate(der).serial_number:x}"
    stmt = select(Node).where(or_(Node.cert_serial == serial, Node.next_serial == serial))
    node = await db.scalar(stmt.with_for_update())
    if node is None or node.revoked_at is not None:
        log.warning("refused a certificate that no longer counts: %s", serial)
        raise Unauthorized("This certificate no longer counts")
    if node.next_serial == serial:  # the renewed one is in use: the old one ends here
        node.cert_serial, node.cert_until = node.next_serial, node.next_until
        node.next_serial = node.next_until = None
        await db.flush()
    return node


Caller = Annotated[Node, Depends(caller)]


async def _certificate(
    db: AsyncSession, node_id: uuid.UUID, csr: str, enrolment: uuid.UUID | None
) -> JSONResponse:
    """The signed certificate once the console has made it; the agent asks again until then."""
    stmt = select(CertificateRequest).where(
        CertificateRequest.node_id == node_id, CertificateRequest.csr == csr
    )
    row = await db.scalar(stmt)
    if row is None:
        db.add(
            CertificateRequest(id=uuid.uuid4(), node_id=node_id, enrolment_id=enrolment, csr=csr)
        )
        await db.commit()
        return JSONResponse({"wait": True}, 202)
    if row.refused:
        raise Forbidden("This request was refused")
    if row.certificate is None:
        return JSONResponse({"wait": True}, 202)
    return JSONResponse({"certificate": row.certificate, "node": str(node_id)})


async def count_traffic(db: AsyncSession, node: Node, new: Facts, now: dt.datetime) -> None:
    """Add what went through the server's card since the last report to the day of the owner."""
    old = node.facts or {}
    if not new.card or old.get("card") != new.card:
        return  # the first measurement: nothing to compare with
    same = old.get("boot_id") == new.boot_id
    rx, tx = (
        v - w if same and v >= w else v for v, w in ((new.rx, old["rx"]), (new.tx, old["tx"]))
    )
    day = in_zone(now, (await prefs.load(db)).timezone).date()
    stmt = insert(ServerDay).values(server_id=node.server_id, day=day, rx=rx, tx=tx)
    add = {"rx": ServerDay.rx + stmt.excluded.rx, "tx": ServerDay.tx + stmt.excluded.tx}
    await db.execute(stmt.on_conflict_do_update(index_elements=["server_id", "day"], set_=add))


def create_listener(
    db: async_sessionmaker[AsyncSession], program: Path | None = None, close: Any = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if close:
            await close()

    app = FastAPI(title="Kesiv Fleet agents", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)  # fmt: skip
    app.state.db = db
    install_error_handlers(app)

    @app.middleware("http")
    async def limit_body(request: Request, call_next: Any) -> Any:
        length = request.headers.get("content-length", "")
        fetching = request.method == "GET" and request.url.path == "/agent/v1/program"
        if length.isdigit() and int(length) > MAX_BODY:
            return JSONResponse({"error": {"code": "too_large", "message": "Too large"}}, 413)
        if not fetching and (request.method != "POST" or not length.isdigit()):
            return JSONResponse({"error": {"code": "refused", "message": "Refused"}}, 400)
        return await call_next(request)

    @app.get("/agent/v1/program")
    async def download() -> FileResponse:
        """The agent itself. Not secret; the install command checks its checksum."""
        if program is None:
            raise NotFound
        return FileResponse(program, media_type="application/octet-stream")

    @app.post("/agent/v1/enrol")
    async def enrol(body: EnrolIn, db: DB) -> JSONResponse:
        """Token and key request against a certificate. One token, one key."""
        now = dt.datetime.now(dt.UTC)
        e = await db.get(NodeEnrolment, body.id, with_for_update=True)
        given = hashlib.sha256(body.secret.encode()).hexdigest()
        if e is None or not hmac.compare_digest(e.token_hash, given) or e.expires_at < now:
            raise Unauthorized("This token is wrong, used or too old")
        if e.used_at is None:
            e.used_at = now
        else:
            stmt = select(CertificateRequest.id).where(
                CertificateRequest.enrolment_id == e.id, CertificateRequest.csr == body.csr
            )
            if await db.scalar(stmt) is None:
                raise Unauthorized("This token is wrong, used or too old")
        return await _certificate(db, e.node_id, body.csr, e.id)

    @app.post("/agent/v1/renew")
    async def renew(body: RenewIn, node: Caller, db: DB) -> JSONResponse:
        answer = await _certificate(db, node.id, body.csr, None)
        await db.commit()
        return answer

    @app.post("/agent/v1/report")
    async def report(body: ReportIn, node: Caller, db: DB) -> dict[str, Any]:
        """Only about the node's own server: containers of others cannot even be named."""
        now = dt.datetime.now(dt.UTC)
        node.last_seen_at, node.agent_version = now, body.version
        node.offline_alerted_at = None
        await count_traffic(db, node, body.facts, now)
        node.facts = body.facts.model_dump(mode="json")
        if not body.missed:
            node.usage = {k: u.model_dump(mode="json") for k, u in body.usage.items()}
        seen = body.model_dump(mode="json", include={"containers", "guard"})
        # Without an answer of the runtime the last known containers stay; the gap says why.
        if not body.missed and node.observed != seen:
            node.observed = seen
        stmt = select(Container.id, Container.server_id, Container.name)
        boxes = (await db.execute(stmt.where(Container.server_id == node.server_id))).all()
        for box in boxes:
            if samples := body.samples.get(box.name):
                await abuse.ingest(db, box, samples, now)
        await db.commit()
        unknown = sorted(body.samples.keys() - {b.name for b in boxes})
        return {"time": now.isoformat(), "unknown": unknown}

    @app.post("/agent/v1/orders")
    async def orders(body: OrdersIn, node: Caller, db: DB) -> dict[str, Any]:
        """Take the results, then hold the line until there is an order for this server."""
        mine, known = ContainerOrder, {r.id: r for r in body.results}
        stmt = select(mine).where(
            mine.id.in_(known), mine.node_id == node.id, mine.state.in_(("sent", "unknown"))
        )
        for o in await db.scalars(stmt.with_for_update()):
            r = known[o.id]
            o.state, o.error = ("done", None) if r.ok else ("failed", r.error or "failed")
            o.finished_at = dt.datetime.now(dt.UTC)
        ident = node.id
        await db.commit()
        for _ in range(HOLD_S):
            now = dt.datetime.now(dt.UTC)
            stmt = (
                select(mine)
                .join(Node, Node.id == mine.node_id)
                .where(mine.node_id == ident, mine.state == "waiting", mine.until > now)
                .where(Node.revoked_at.is_(None))
                .order_by(mine.created_at)
                .limit(5)
            )
            # Each order is handed out once. If it gets lost, the owner is asked, not the server.
            found = (await db.scalars(stmt.with_for_update(of=mine, skip_locked=True))).all()
            for o in found:
                o.state, o.sent_at = "sent", now
            answer = [{"order": o.text, "signature": o.signature} for o in found]
            await db.commit()
            if answer:
                return {"orders": answer}
            await asyncio.sleep(1)
        return {"orders": []}

    return app


# ---------------------------------------------------------------- the listener's own certificate
async def own_certificate(db: async_sessionmaker[AsyncSession], folder: Path) -> None:
    """Key and certificate of this process. The key never leaves the folder; the console signs."""
    chain, key_file = folder / "listener.pem", folder / "listener.key"
    if chain.exists():
        cert = x509.load_pem_x509_certificate(chain.read_bytes())
        if cert.not_valid_after_utc > dt.datetime.now(dt.UTC) + dt.timedelta(days=60):
            return
    key, pem = pki.new_key()
    csr = pki.new_request(key, pki.LISTENER)
    ident = uuid.uuid4()
    async with db() as s:
        s.add(CertificateRequest(id=ident, node_id=None, csr=csr))
        await s.commit()
        while True:
            stmt = select(CertificateRequest.certificate).where(CertificateRequest.id == ident)
            if signed := await s.scalar(stmt):
                break
            await s.rollback()
            await asyncio.sleep(1)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pem)
    chain.write_text(signed)  # with the authority's certificate behind it


def authority_in(chain: Path) -> str:
    return "-----BEGIN CERTIFICATE-----" + chain.read_text().split("-----BEGIN CERTIFICATE-----")[2]


def listener(
    s: Settings, db: async_sessionmaker[AsyncSession], close: Any = None
) -> uvicorn.Config:
    """TLS 1.3 only. A client certificate is optional here, because enrolment has none yet; every
    other route asks for it in ``caller``."""
    folder = s.agent_state_dir
    authority = folder / "authority.pem"
    authority.write_text(authority_in(folder / "listener.pem"))
    config = uvicorn.Config(
        create_listener(db, s.agent_binary, close),
        host=s.agent_host,
        port=s.agent_port,
        log_config=None,
        server_header=False,
        proxy_headers=False,
        access_log=False,
        http=PeerCertProtocol,
        ws="none",
        limit_concurrency=100,
        timeout_keep_alive=75,
        ssl_certfile=str(folder / "listener.pem"),
        ssl_keyfile=str(folder / "listener.key"),
        ssl_ca_certs=str(authority),
        ssl_cert_reqs=ssl.CERT_OPTIONAL,
    )
    config.load()
    assert config.ssl is not None
    config.ssl.minimum_version = ssl.TLSVersion.TLSv1_3
    return config


async def serve(s: Settings) -> None:
    engine = make_engine(s.agent_database_url)
    db = make_sessionmaker(engine)
    await own_certificate(db, s.agent_state_dir)
    server = uvicorn.Server(listener(s, db, engine.dispose))

    async def stop_in_time() -> None:
        """systemd starts it again, and it then asks for a new certificate."""
        await asyncio.sleep(30 * 86400)
        server.should_exit = True

    timer = asyncio.create_task(stop_in_time())
    try:
        await server.serve()
    finally:
        timer.cancel()
