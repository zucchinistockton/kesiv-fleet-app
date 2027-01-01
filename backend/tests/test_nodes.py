"""Node agents over real TLS: who gets in, what a node can do, and what the owner sees (#12)."""

from __future__ import annotations

import asyncio
import datetime as dt
import socket
import ssl
import uuid
from contextlib import asynccontextmanager

import asyncpg
import httpx
import pytest
import uvicorn

from app import agents, watch
from app.core import pki
from app.core.db import make_engine, make_sessionmaker
from app.modules import nodes, reality
from tests.conftest import dsn
from tests.test_containers import add, connect_telegram
from tests.test_registry import make_server

NOW = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)
FACTS = {"hostname": "la-1", "runtimes": [{"kind": "incus", "version": "6.0.4"}]}


def seen(name="c1", state="running", **more) -> dict:
    return {"name": name, "runtime": "incus", "state": state, **more}


def report(*containers: dict, **more) -> dict:
    return {"version": "1", "facts": FACTS, "containers": list(containers), **more}


class Agent:
    """What the Go program does, in a few lines."""

    def __init__(self, port: int, folder, command: str):
        self.url = f"https://127.0.0.1:{port}/agent/v1"
        self.folder = folder / uuid.uuid4().hex
        self.folder.mkdir()
        self.id, self.secret, self.pin = command.split()[-1].split(".")
        self.key, pem = pki.new_key()
        (self.folder / "key").write_text(pem)
        self.csr = pki.new_request(self.key, "whatever a node claims")

    def client(self, *, certificate=True) -> httpx.AsyncClient:
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        if certificate:
            context.load_cert_chain(self.folder / "cert", self.folder / "key")
        return httpx.AsyncClient(verify=context, timeout=10)

    async def enrol(self, res, **change) -> httpx.Response:
        body = {"id": str(uuid.UUID(self.id)), "secret": self.secret, "csr": self.csr, **change}
        async with self.client(certificate=False) as http:
            r = await http.post(f"{self.url}/enrol", json=body)
            if r.status_code != 202:
                return r
            await watch.once(res, dt.datetime.now(dt.UTC), slow=False)
            r = await http.post(f"{self.url}/enrol", json=body)
        if r.status_code == 200:
            (self.folder / "cert").write_text(r.json()["certificate"])
        return r

    async def send(self, body: dict, path="report") -> httpx.Response:
        async with self.client() as http:
            return await http.post(f"{self.url}/{path}", json=body)


@pytest.fixture
async def door(res, owner, tmp_path):
    """The listener as it runs in production: own database role, own certificate, real TLS."""
    s = res.settings.model_copy(update={"agent_state_dir": tmp_path, "agent_host": "127.0.0.1",
                                        "agent_port": 0})  # fmt: skip
    engine = make_engine(s.agent_database_url)
    maker = make_sessionmaker(engine)
    asking = asyncio.create_task(agents.own_certificate(maker, tmp_path))
    while not asking.done():
        await watch.once(res, dt.datetime.now(dt.UTC), slow=False)
        await asyncio.sleep(0.05)
    await asking
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(agents.listener(s, maker))
    running = asyncio.create_task(server.serve([sock]))
    while not server.started:
        await asyncio.sleep(0.02)

    async def new_agent(server_id: str) -> Agent:
        r = await owner.post(f"/servers/{server_id}/node")
        assert r.status_code == 201, r.text
        return Agent(sock.getsockname()[1], tmp_path, r.json()["command"])

    yield new_agent
    server.should_exit = True
    await running
    await engine.dispose()


async def look(owner, sid: str) -> dict:
    return (await owner.get(f"/servers/{sid}/node")).json()["node"]


async def test_a_server_connects_and_shows_what_runs(res, owner, door):
    sid = await make_server(owner, "la-1")
    await add(owner, sid, "c1")
    a = await door(sid)
    assert (await look(owner, sid))["state"] == "waiting"
    assert (await a.enrol(res)).status_code == 200
    r = await a.send(report(seen("c1"), seen("extra", secrets=["user.vps-lxc.password"])))
    assert r.status_code == 200, r.text
    node = await look(owner, sid)
    assert node["state"] == "online" and node["facts"]["hostname"] == "la-1"
    assert [(c["name"], c["differences"]) for c in node["containers"]] == [
        ("c1", []),
        ("extra", ["not_recorded", "plain_password"]),
    ]
    assert [n["server"] for n in (await owner.get("/nodes")).json()] == ["la-1"]
    assert "node.enrolled" in str((await owner.get("/audit")).json())


async def test_a_token_works_once_and_not_forever(res, owner, door, root):
    a = await door(await make_server(owner))
    assert (await a.enrol(res, secret="x" * 43)).status_code == 401
    assert (await a.enrol(res)).status_code == 200
    thief = pki.new_request(pki.new_key()[0], "x")
    assert (await a.enrol(res, csr=thief)).status_code == 401  # the same token, another key
    assert (await a.enrol(res)).status_code == 200  # a lost answer may be asked for again
    late = await door(await make_server(owner, "other"))
    await root.execute("UPDATE node_enrolments SET expires_at = now() - interval '1 minute'")
    assert (await late.enrol(res)).status_code == 401


async def test_a_bad_request_for_a_certificate_is_refused(res, owner, door):
    from cryptography.hazmat.primitives.asymmetric import ec

    a = await door(await make_server(owner))
    weak = pki.new_request(ec.generate_private_key(ec.SECP384R1()), "x")
    assert (await a.enrol(res, csr=weak)).status_code == 403
    b = await door(await make_server(owner, "other"))
    assert (await b.enrol(res, csr="nonsense")).status_code == 403


async def test_a_node_can_only_speak_about_its_own_server(res, owner, door, root):
    one, two = await make_server(owner, "one"), await make_server(owner, "two")
    await add(owner, two, "c1")
    await add(owner, two, "c2")
    a = await door(one)
    await a.enrol(res)
    scan = {"minute": NOW.isoformat(), "connections": 200,
            "ports": [{"port": 8080, "hosts": 200, "failed": 200}]}  # fmt: skip
    r = await a.send(report(seen("c1"), samples={"c1": [scan], "c2": [scan]}))
    assert r.json()["unknown"] == ["c1", "c2"]
    assert await root.fetchval("SELECT count(*) FROM usage_samples") == 0
    assert (await owner.get("/abuse/cases")).json() == []
    assert await look(owner, two) is None


async def test_a_scan_becomes_a_case(res, owner, door, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner)
    await add(owner, sid, "c1")
    a = await door(sid)
    await a.enrol(res)
    port = {"port": 8080, "hosts": 200, "failed": 190, "examples": ["203.0.113.9"]}
    scan = {"minute": NOW.isoformat(), "connections": 200, "ports": [port]}
    for _ in range(2):  # a repeated delivery
        assert (await a.send(report(seen("c1"), samples={"c1": [scan]}))).status_code == 200
    (c,) = (await owner.get("/abuse/cases")).json()
    assert (c["name"], c["rule"], c["signals"]) == ("c1", "scan_hosts", 1)
    for _ in range(3):
        await watch.once(res, dt.datetime.now(dt.UTC), slow=True)
    assert len([m for m in remote.sent if "port scan" in str(m["text"])]) == 1


async def test_cutting_off_counts_at_once(res, owner, door, capsys):
    ids = [await make_server(owner, x) for x in ("one", "two", "three")]
    found = [await door(i) for i in ids]
    for a in found:
        await a.enrol(res)
        assert (await a.send(report())).status_code == 200
    assert (await owner.delete(f"/servers/{ids[0]}/node")).status_code == 204
    assert [(await a.send(report())).status_code for a in found] == [401, 200, 200]
    async with res.db() as db:  # fleetctl cut-off
        from app.core.audit import SYSTEM

        assert await nodes.cut_off(db, SYSTEM) == 2
    assert [(await a.send(report())).status_code for a in found] == [401, 401, 401]
    again = await door(ids[0])  # connecting again gives a new identity; the old one stays out
    assert (await again.enrol(res)).status_code == 200
    assert (await again.send(report())).status_code == 200
    assert (await found[0].send(report())).status_code == 401


async def test_a_renewed_certificate_replaces_the_old_one(res, owner, door):
    a = await door(await make_server(owner))
    await a.enrol(res)
    b = Agent.__new__(Agent)
    b.__dict__ = {**a.__dict__, "folder": a.folder / "new"}
    b.folder.mkdir()
    key, pem = pki.new_key()
    (b.folder / "key").write_text(pem)
    ask = {"csr": pki.new_request(key, "x")}
    assert (await a.send(ask, "renew")).status_code == 202
    await watch.once(res, dt.datetime.now(dt.UTC), slow=False)
    (b.folder / "cert").write_text((await a.send(ask, "renew")).json()["certificate"])
    assert (await a.send(report())).status_code == 200  # until the new one was used
    assert (await b.send(report())).status_code == 200
    assert (await a.send(report())).status_code == 401


async def test_without_a_certificate_there_is_nothing_to_see(res, owner, door):
    a = await door(await make_server(owner))
    async with a.client(certificate=False) as http:
        for path in ("report", "renew"):
            assert (await http.post(f"{a.url}/{path}", json=report())).status_code == 401
        for path in ("health", "../../api/v1/servers", "docs"):
            assert (await http.get(f"{a.url}/{path}")).status_code in (400, 404)
        assert (await http.get(f"{a.url}/program")).content == b"the program"


@asynccontextmanager
async def as_listener(database):
    c = await asyncpg.connect(dsn(database).replace("postgres:", "fleet_agent:", 1))
    try:
        yield c
    finally:
        await c.close()


async def test_the_listener_has_few_rights_in_the_database(res, owner, database):
    async with as_listener(database) as c:
        for sql in ("SELECT ciphertext FROM secret_versions", "SELECT * FROM users",
                    "SELECT * FROM sessions", "SELECT * FROM contracts",
                    "SELECT ip FROM server_ips",
                    "SELECT customer FROM containers", "UPDATE containers SET name = 'x'",
                    "UPDATE nodes SET revoked_at = NULL", "UPDATE nodes SET server_id = id",
                    "UPDATE certificate_requests SET certificate = 'x'",
                    "INSERT INTO nodes (id) VALUES (gen_random_uuid())",
                    "DELETE FROM abuse_cases", "UPDATE settings SET value = '{}'",
                    "SELECT * FROM audit_log", "UPDATE container_orders SET text = 'x'",
                    "DELETE FROM container_orders",
                    "INSERT INTO container_orders (id) VALUES (gen_random_uuid())"):  # fmt: skip
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await c.execute(sql)


async def test_a_silent_node_is_reported_once(res, owner, door, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner, "la-1")
    a = await door(sid)
    await a.enrol(res)
    await a.send(report())
    now = dt.datetime.now(dt.UTC)
    for minutes in (2, 4, 5, 60):
        await watch.once(res, now + dt.timedelta(minutes=minutes), slow=True)
    assert len(remote.sent) == 1 and "la-1" in str(remote.sent[0]["text"])
    await a.send(report())
    await watch.once(res, dt.datetime.now(dt.UTC) + dt.timedelta(minutes=9), slow=True)
    assert len(remote.sent) == 2  # it came back and went away again


async def test_records_are_taken_over_from_the_server(res, owner, door, root):
    sid = await make_server(owner, "la-1")
    await add(owner, sid, "empty")  # recorded once without an end
    await add(owner, sid, "own", expires_at="2027-05-01T10:00:00+08:00", customer="Kai")
    a = await door(sid)
    await a.enrol(res)
    entry = {"expires_at": "2027-06-30T15:40:00+08:00", "expiry_grace_days": 2, "grace_days": 9}
    boxes = [seen(n) for n in ("empty", "own", "new", "plain")]
    guard = {n: entry for n in ("empty", "own", "new")}
    await a.send(report(*boxes, guard=guard))
    differs = (await owner.get("/dashboard")).json()["differs"]
    assert [(d["alias"], d["containers"]) for d in differs] == [
        ("la-1", ["empty", "new", "own", "plain"])
    ]
    path = f"/servers/{sid}/node/records"
    r = await owner.post(path, json={"names": ["empty", "new", "plain", "not there"]})
    assert r.json() == {"created": 2, "updated": 1}
    found = {c["name"]: c for c in (await owner.get(f"/servers/{sid}")).json()["containers"]}
    for name in ("empty", "new"):
        c = found[name]
        assert c["expires_at"].startswith("2027-06-30T"), c
        assert (c["grace_days"], c["freeze_days"], c["auto_destroy"]) == (2, 9, True)
    assert found["plain"]["expires_at"] is None
    assert found["own"]["expires_at"].startswith("2027-05-01")  # not asked for, not touched
    assert found["own"]["customer"] == "Kai"
    (left,) = (await owner.get("/dashboard")).json()["differs"]
    assert left["containers"] == ["own"]
    assert (await owner.post(path, json={"names": ["own"]})).json()["updated"] == 1
    assert (await owner.get("/dashboard")).json()["differs"] == []
    kept = {c["name"]: c for c in (await owner.get(f"/servers/{sid}")).json()["containers"]}
    assert kept["own"]["customer"] == "Kai"  # only the dates come from the server


async def test_the_days_of_agreement_are_counted(res, owner, door, root):
    sid = await make_server(owner)
    await add(owner, sid, "c1")
    a = await door(sid)
    await a.enrol(res)
    now = dt.datetime.now(dt.UTC)

    async def since(minutes: int) -> dt.datetime | None:
        async with res.db() as db:
            await nodes.observe(db, now + dt.timedelta(minutes=minutes))
        return await root.fetchval("SELECT agrees_since FROM containers")

    await a.send(report(seen("c1", secrets=["user.password"])))
    first = await since(0)
    assert first == now and await since(30) == first
    await a.send(report(seen("c1", state="stopped")))
    assert await since(31) is None  # it should run
    await a.send(report(seen("c1")))
    assert await since(32) == now + dt.timedelta(minutes=32)
    assert await since(200) is None  # nobody has looked for hours
    assert "agrees_since" not in str((await owner.get("/audit")).json())


async def test_no_token_while_the_port_is_closed(res, owner, monkeypatch):
    monkeypatch.setattr(res.settings, "agent_address", "")
    sid = await make_server(owner)
    assert not (await owner.get(f"/servers/{sid}/node")).json()["port_open"]
    r = await owner.post(f"/servers/{sid}/node")
    assert r.json()["error"]["code"] == "agent_port_closed"


def test_a_day_in_the_hosts_file_means_the_same_as_in_the_import():
    ours = dt.datetime.fromisoformat("2027-01-01T23:59:59+08:00")
    assert reality._same_minute(ours, "2027-01-01")
    assert not reality._same_minute(ours, "2027-01-01T00:00:00")
    assert reality._same_minute(ours, "2027-01-01T15:59:00Z")
    assert not reality._same_minute(ours, "soon") and not reality._same_minute(None, "2027-01-01")


def test_records_are_compared_with_reality():
    end = dt.datetime.fromisoformat("2027-11-28T15:40:00+08:00")

    def record(name, state="active", ends=end, grace=3, freeze=9):
        return {"id": name, "name": name, "state": state, "expires_at": ends,
                "grace_days": grace, "freeze_days": freeze, "agrees_since": None}  # fmt: skip

    guard = {"expires_at": "2027-11-28T07:40:00+00:00", "expiry_grace_days": 3, "grace_days": 9,
             "freeze_grace_days": None, "auto_destroy": True}  # fmt: skip
    base = {**seen(), "secrets": []}
    observed = {
        "containers": [{**base, "name": n, "state": s} for n, s in (
            ("fine", "running"), ("late", "running"), ("off", "stopped"), ("date", "running"),
            ("days", "running"), ("new", "running"))],
        "guard": {"fine": guard, "date": {**guard, "expires_at": "2027-12-01T00:00:00+08:00"},
                  "days": {**guard, "expiry_grace_days": 0}},
    }  # fmt: skip
    records = [record("fine"), record("late", "frozen"), record("off"), record("date"),
               record("days"), record("gone")]  # fmt: skip
    found = {r["name"]: r["differences"] for r in reality.compare(records, observed)}
    assert found == {
        "fine": [], "late": ["runs_after_end"], "off": ["stopped"], "date": ["other_end"],
        "days": ["other_days"], "gone": ["not_there"], "new": ["not_recorded"],
    }  # fmt: skip


async def test_a_runtime_that_does_not_answer_hides_nothing(res, owner, door):
    sid = await make_server(owner, "la-1")
    await add(owner, sid, "c1")
    a = await door(sid)
    await a.enrol(res)
    await a.send(report(seen("c1")))
    gap = {**FACTS, "gaps": ["container runtime: timeout"]}
    r = await a.send({**report(), "facts": gap, "missed": True})
    assert r.status_code == 200, r.text
    node = await look(owner, sid)
    assert [(c["name"], c["differences"]) for c in node["containers"]] == [("c1", [])]
    assert node["facts"]["gaps"] == gap["gaps"]
    await a.send(report())  # an honest empty list still counts
    (c1,) = (await look(owner, sid))["containers"]
    assert c1["differences"] == ["not_there"]


async def test_use_and_traffic_are_shown(res, owner, door, root):
    sid = await make_server(owner, "la-1", ips=[{"ip": "198.51.100.10"}])
    await add(owner, sid, "c1")
    a = await door(sid)
    await a.enrol(res)
    use = {"cpu": 12.5, "cores": 2, "memory": 300, "memory_limit": 1000, "disk": 7, "disk_limit": 9}

    def at(rx, tx, boot="one", **more):
        facts = {**FACTS, "card": "eth0", "addresses": ["198.51.100.10"], "cpu": 3,
                 "boot_id": boot, "rx": rx, "tx": tx}  # fmt: skip
        return report(seen("c1", limits={"cpu": "2"}), seen("new"), usage={"c1": use},
                      samples={"c1": [{"minute": NOW.isoformat(), "rx": 5, "tx": 6}]},
                      **more) | {"facts": facts}  # fmt: skip

    for body in (at(10**9, 10**9), at(10**9 + 70, 10**9 + 7), at(30, 3, "two"), at(31, 4, "two")):
        assert (await a.send(body)).status_code == 200
    node = await look(owner, sid)
    day = {"rx": 70 + 30 + 1, "tx": 7 + 3 + 1}  # the first report only says where to begin
    assert node["traffic"]["today"] == node["traffic"]["month"] == day
    assert node["usage"]["c1"]["memory"] == 300
    assert (await owner.get("/nodes")).json()[0]["load"]["cpu"] == 3

    c = (await owner.get(f"/servers/{sid}/instances/c1")).json()
    assert c["server"]["ips"] == ["198.51.100.10"] and c["node"]["state"] == "online"
    assert c["usage"]["cpu"] == 12.5 and c["record"]["name"] == c["seen"]["name"] == "c1"
    assert c["traffic"]["day"] == c["traffic"]["week"] == {"rx": 5, "tx": 6}
    assert [e["kind"] for e in c["events"]] == ["created"]
    c = (await owner.get(f"/servers/{sid}/instances/new")).json()
    assert c["record"] is c["usage"] is c["traffic"] is None and c["seen"]
    assert (await owner.get(f"/servers/{sid}/instances/nobody")).status_code == 404
    # The runtime does not answer: the last numbers stay, like the containers.
    await a.send(at(31, 4, "two", missed=True) | {"usage": {}, "containers": []})
    assert (await look(owner, sid))["usage"]["c1"]["memory"] == 300


async def test_a_container_that_nobody_watches_has_a_page_too(owner):
    sid = await make_server(owner)
    await add(owner, sid, "c1")
    c = (await owner.get(f"/servers/{sid}/instances/c1")).json()
    assert c["node"] is None and c["seen"] is None and c["differences"] == []
