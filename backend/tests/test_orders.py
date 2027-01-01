"""Orders for containers, from the click to the answer of the agent (#15)."""

from __future__ import annotations

import base64
import datetime as dt
import json

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app import agents, watch
from app.modules import nodes
from tests.test_containers import add, connect_telegram
from tests.test_nodes import door, report, seen  # noqa: F401
from tests.test_registry import make_server

PORTS = {"action": "ports", "add": [{"protocol": "tcp", "external": "20080", "internal": "80",
                                     "note": "web"}]}  # fmt: skip


@pytest.fixture
async def box(res, owner, door, monkeypatch):  # noqa: F811
    """A connected server with a managed container, and the agent on it."""
    monkeypatch.setattr(agents, "HOLD_S", 1)
    sid = await make_server(owner, "la-1")
    await add(owner, sid, "c1")
    a = await door(sid)
    await a.enrol(res)
    await a.send(report(seen("c1", managed=True), seen("c2")))
    return f"/servers/{sid}/instances/c1", a


async def take(a, *results) -> list[dict]:
    r = await a.send({"results": list(results)}, "orders")
    assert r.status_code == 200, r.text
    return r.json()["orders"]


async def later(res, root, *, hours=0) -> None:
    await root.execute("UPDATE containers SET delete_at = delete_at - $1::interval",
                       dt.timedelta(hours=hours))  # fmt: skip
    await watch.once(res, dt.datetime.now(dt.UTC), slow=True)


async def test_an_order_is_signed_and_handed_out_once(res, owner, box):
    url, a = box
    r = await owner.post(f"{url}/orders", json=PORTS)
    assert r.status_code == 202, r.text
    assert (await owner.post(f"{url}/orders", json=PORTS)).json()["error"]["code"] == "order_busy"
    (signed,) = await take(a)
    assert await take(a) == []
    order = json.loads(signed["order"])
    assert (order["container"], order["action"]) == ("c1", "ports")
    assert order["args"]["add"][0]["external"] == "20080"
    async with res.db() as db:
        authority = await nodes.authority(db, res.vault, dt.datetime.now(dt.UTC))
    key = x509.load_pem_x509_certificate(authority.encode()).public_key()
    data = b"kesiv-order-v1\n" + signed["order"].encode()
    key.verify(base64.b64decode(signed["signature"]), data, ec.ECDSA(hashes.SHA256()))

    assert (await owner.get(url)).json()["orders"][0]["state"] == "sent"
    await take(a, {"id": order["id"], "ok": False, "error": "tcp 20080 is used by c2"})
    (o,) = (await owner.get(url)).json()["orders"]
    assert (o["state"], o["error"]) == ("failed", "tcp 20080 is used by c2")
    await take(a, {"id": order["id"], "ok": True})  # the first answer counts
    assert (await owner.get(url)).json()["orders"][0]["state"] == "failed"
    assert "instance.ports" in str((await owner.get("/audit")).json())


async def test_who_may_not_be_changed(owner, box, root):
    url, _ = box
    other = url.replace("c1", "c2")
    r = await owner.post(f"{other}/orders", json={"action": "stop"})
    assert r.json()["error"]["code"] == "not_managed"
    assert (await owner.post(f"{other}x/orders", json={"action": "stop"})).status_code == 404
    zero = {"protocol": "tcp", "external": "0", "internal": "1"}
    for bad in ({"action": "ports"}, {"action": "limits"}, {"action": "delete"},
                {"action": "limits", "memory": 1}, {"action": "key", "key": "hello"},
                {**PORTS, "add": [zero]}):  # fmt: skip
        assert (await owner.post(f"{url}/orders", json=bad)).status_code == 422, bad
    await root.execute("UPDATE nodes SET last_seen_at = now() - interval '1 hour'")
    r = await owner.post(f"{url}/orders", json={"action": "stop"})
    assert r.json()["error"]["code"] == "node_offline"
    await root.execute("UPDATE sessions SET stepup_until = now() - interval '1 second'")
    for path in ("orders", "deletion"):
        r = await owner.post(f"{url}/{path}", json={"action": "stop"} if path == "orders" else
                             {"name": "c1"})  # fmt: skip
        assert r.json()["error"]["code"] == "step_up_required"


async def test_an_order_does_not_wait_forever(res, owner, box, root):
    url, a = box
    await owner.post(f"{url}/orders", json={"action": "stop"})
    await root.execute("UPDATE container_orders SET until = now() - interval '5 minutes'")
    assert await take(a) == []
    await watch.once(res, dt.datetime.now(dt.UTC), slow=True)
    assert (await owner.get(url)).json()["orders"][0]["state"] == "expired"
    await owner.post(f"{url}/orders", json={"action": "restart"})
    (signed,) = await take(a)
    await root.execute("UPDATE container_orders SET until = now() - interval '5 minutes'")
    await watch.once(res, dt.datetime.now(dt.UTC), slow=True)
    assert (await owner.get(url)).json()["orders"][0]["state"] == "unknown"
    await take(
        a, {"id": json.loads(signed["order"])["id"], "ok": True}
    )  # late, but it is the truth
    assert (await owner.get(url)).json()["orders"][0]["state"] == "done"


async def test_a_deletion_waits_a_day_and_can_be_undone(res, owner, box, root, remote):
    await connect_telegram(res, owner)
    url, a = box
    r = await owner.post(f"{url}/deletion", json={"name": "c"})
    assert r.json()["error"]["code"] == "name_differs"
    assert (await owner.post(f"{url}/deletion", json={"name": "c1"})).status_code == 202
    (stop,) = await take(a)
    stop = json.loads(stop["order"])
    assert stop["action"] == "stop"
    await take(a, {"id": stop["id"], "ok": True})
    await a.send(report(seen("c1", "stopped", managed=True)))
    await later(res, root, hours=23)
    assert await take(a) == []
    assert (await owner.delete(f"{url}/deletion")).status_code == 204
    await later(res, root, hours=48)
    assert await take(a) == [] and (await owner.get(url)).json()["delete_at"] is None

    await owner.post(f"{url}/deletion", json={"name": "c1"})
    await later(res, root, hours=25)
    (order,) = await take(a)
    order = json.loads(order["order"])
    assert order["action"] == "delete"
    assert (await owner.delete(f"{url}/deletion")).json()["error"]["code"] == "order_busy"
    await take(a, {"id": order["id"], "ok": True})
    await a.send(report())
    await later(res, root)
    assert (await owner.get(url)).status_code == 404
    texts = [str(m["text"]) for m in remote.sent]
    assert len([t for t in texts if "will be deleted" in t]) == 2
    assert len([t for t in texts if "has been deleted" in t]) == 1


async def test_a_failed_deletion_ends_the_plan(res, owner, box, root):
    url, a = box
    await owner.post(f"{url}/deletion", json={"name": "c1"})
    await take(a)
    await root.execute("UPDATE container_orders SET state = 'done'")
    await later(res, root, hours=25)
    (order,) = await take(a)
    await take(a, {"id": json.loads(order["order"])["id"], "ok": False, "error": "still runs"})
    await later(res, root)
    await later(res, root)
    page = (await owner.get(url)).json()
    assert (
        page["delete_at"] is None and page["record"] and page["orders"][0]["error"] == "still runs"
    )
    assert await take(a) == []
