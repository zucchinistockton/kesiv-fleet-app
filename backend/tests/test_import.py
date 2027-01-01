"""Import of a fleet file, an inventory list and a host's lifecycle.json (issue #10)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.modules import lifecycle
from app.schemas import IPIn
from tests.test_registry import get, make_server


async def send(http, text: str, *, apply: bool = True, **more) -> list[dict]:
    r = await http.post("/import", json={"text": text, "apply": apply, **more})
    assert r.status_code == 200, r.text
    return r.json()["lines"]


def short(lines: list[dict]) -> list[tuple[str, str, str]]:
    return [(x["kind"], x["name"], x["result"]) for x in lines]


async def server_named(http, alias: str) -> dict:
    items = (await http.get("/servers")).json()["items"]
    return await get(http, next(s["id"] for s in items if s["alias"] == alias))


async def test_import_example_file_twice(res, owner, example_yaml):
    preview = (await owner.post("/import", json={"text": example_yaml})).json()
    assert {x["result"] for x in preview["lines"]} == {"create"}
    assert (await owner.get("/servers")).json()["items"] == []
    await owner.post("/import", json={"text": example_yaml, "apply": True})
    again = (await owner.post("/import", json={"text": example_yaml, "apply": True})).json()
    assert {x["result"] for x in again["lines"]} == {"exists"}
    items = (await owner.get("/servers")).json()["items"]
    s = await get(owner, items[0]["id"])
    assert s["provider"]["name"] == "RackNerd" and s["account"]["login"] == "someone@example.com"
    assert s["contract"]["due_price"] == "18.66" and s["contract"]["next_due_on"] == "2027-11-27"
    assert (len(s["sources"]), len(s["evaluations"]), len(s["containers"])) == (2, 1, 1)
    box = s["containers"][0]  # grace runs after the end date, then it is frozen (issue #5)
    assert box["expires_at"] == "2027-11-30T12:00:00+08:00"
    assert (box["grace_days"], box["freeze_days"], box["cycle"]) == (3, 7, "annual")
    assert [a["action"] for a in s["audit"]] == ["server.imported"]  # once, not twice


async def test_import_inventory_json(res, owner, root):
    text = """[{"name": "tokyo", "host": "203.0.113.7", "port": 2222, "password": "s3cret-Pa55",
                "note": "IIJ line", "color": "red"},
               {"name": "bad", "host": "not-an-ip", "password": "0ther-Pa55"}]"""
    r = await owner.post("/import", json={"text": text, "apply": True})
    assert "Pa55" not in r.text
    good, bad = r.json()["lines"]
    assert good["password"] is True and good["unused"] == ["color"]
    assert bad["result"] == "error" and "ips.0.ip" in bad["error"]
    items = (await owner.get("/servers")).json()["items"]
    assert [(s["alias"], s["ssh_port"], s["secrets_count"]) for s in items] == [("tokyo", 2222, 1)]


@pytest.mark.parametrize("text", ["password: [Pa55", '{"password": "Pa55",', "- Pa55: {"])
async def test_unreadable_import_does_not_quote_the_file(res, owner, text):
    r = await owner.post("/import", json={"text": text})
    assert r.status_code == 422 and "Pa55" not in r.text
    assert r.json()["error"]["code"] == "import_unreadable"


# ---------------------------------------------------------------- NAT addresses
NAT = """servers:
  - alias: nat-1
    specs: {virt: nat}
    ips:
      - {ip: 203.0.113.7, is_nat: true, port_range: "20000-20099, 10022"}
      - {ip: 203.0.113.8, port_range: [30000-30009, 30020]}
      - 2001:db8::7
      - {ip: 198.51.100.4}"""


async def test_shared_addresses_keep_their_port_ranges(res, owner):
    await send(owner, NAT)
    assert (await server_named(owner, "nat-1"))["ips"] == [
        {"ip": "203.0.113.7", "is_nat": True, "port_range": "10022,20000-20099"},
        {"ip": "203.0.113.8", "is_nat": True, "port_range": "30000-30009,30020"},
        {"ip": "2001:db8::7", "is_nat": False, "port_range": None},
        {"ip": "198.51.100.4", "is_nat": False, "port_range": None},
    ]


@pytest.mark.parametrize("ports", ["20099-20000", "0-10", "1-65536", "a-b", "1-", "5,1-9", "1;2"])
async def test_wrong_port_ranges_are_refused(res, owner, ports):
    text = json.dumps(
        {"servers": [{"alias": "x", "ips": [{"ip": "1.1.1.1", "port_range": ports}]}]}
    )
    (line,) = await send(owner, text)
    assert line["result"] == "error" and "ips.0.port_range" in line["error"]
    with pytest.raises(ValidationError):
        IPIn(ip="1.1.1.1", port_range=ports)


# ---------------------------------------------------------------- servers that are known already
FIRST = """servers:
  - alias: a
    notes: first
    containers:
      - {name: c1, expires_at: 2027-11-28, expires_at_exact: "2027-11-28T15:40:00+08:00"}
    sources: [{kind: review, url: https://example.com/a}]"""
LATER = """servers:
  - alias: A
    notes: changed in the file
    containers:
      - {name: c1, expires_at: 2028-01-01}
      - {name: c2, expires_at: "2027-11-30T12:00:00+08:00", grace_days: 0}
    sources:
      - {kind: review, url: https://example.com/a}
      - {kind: forum_post, title: Black Friday}
    evaluations: [{tool: yabs, date: 2026-11-28, summary: fast}]"""


async def test_a_known_server_gets_only_what_it_lacks(res, owner):
    assert short(await send(owner, FIRST)) == [
        ("server", "a", "create"),
        ("container", "a / c1", "create"),
        ("source", "a / https://example.com/a", "create"),
    ]
    expected = [
        ("server", "A", "exists"),
        ("container", "A / c1", "exists"),
        ("container", "A / c2", "create"),
        ("source", "A / https://example.com/a", "exists"),
        ("source", "A / Black Friday", "create"),
        ("evaluation", "A / yabs 2026-11-28", "create"),
    ]
    assert short(await send(owner, LATER, apply=False)) == expected
    assert len((await server_named(owner, "a"))["containers"]) == 1  # a preview adds nothing
    lines = await send(owner, LATER)
    assert short(lines) == expected
    assert lines[1]["differs"] == ["expires_at"]  # reported, not changed
    s = await server_named(owner, "a")
    assert s["notes"] == "first"
    assert [c["expires_at"] for c in s["containers"]] == [
        "2027-11-28T15:40:00+08:00",
        "2027-11-30T12:00:00+08:00",
    ]
    assert (len(s["sources"]), len(s["evaluations"])) == (2, 1)
    done = [a["action"] for a in s["audit"]]
    assert done.count("container.imported") == 1 and done.count("server.imported") == 1
    assert {x["result"] for x in await send(owner, LATER)} == {"exists"}


async def test_a_container_twice_in_the_file_is_an_error(res, owner):
    text = "servers: [{alias: a, containers: [{name: c1}, {name: c1}]}]"
    (line,) = await send(owner, text)
    assert line["result"] == "error" and "c1" in line["error"]
    assert (await owner.get("/servers")).json()["items"] == []


# ---------------------------------------------------------------- lifecycle.json of a host
def windows(entries: dict[str, dict]) -> dict[str, tuple[int, int, str]]:
    base = {"expires_at": "2027-11-30T12:00:00+08:00"}
    data = {"containers": {k: base | v for k, v in entries.items()}}
    assert lifecycle.is_lifecycle(data)
    return {
        x["name"]: (x["grace_days"], x["freeze_days"], x["form"])
        for x in lifecycle.containers(data)
    }


def test_grace_days_mean_different_things():
    # Both older forms in one file, as found on a real host.
    assert windows({"c1": {"expiry_grace_days": 3, "grace_days": 7}, "c2": {"grace_days": 7}}) == {
        "c1": (3, 7, "expiry_grace"),
        "c2": (0, 7, "no_grace"),
    }
    # Another version of the program: missing means 3 there, for every entry of the file.
    assert windows({"c1": {"freeze_grace_days": 5, "grace_days": 9}, "c2": {}}) == {
        "c1": (3, 5, "freeze_grace"),
        "c2": (3, 7, "freeze_grace"),
    }
    assert windows({"c1": {"expiry_grace_days": 0, "grace_days": 0}}) == {
        "c1": (0, 0, "expiry_grace")
    }


async def test_lifecycle_file_of_a_host(res, owner):
    sid = await make_server(owner, "host-1")
    text = json.dumps(
        {
            "containers": {
                "c1": {"expires_at": "2027-11-30T12:00:00+08:00", "expiry_grace_days": 3,
                       "grace_days": 7, "auto_destroy": True, "state": "active", "note": "yearly"},
                "c4": {"expires_at": "2026-12-28T23:40:00+08:00", "grace_days": 7,
                       "auto_destroy": False, "cleanup_paths": []},
            }
        }
    )  # fmt: skip
    r = await owner.post("/import", json={"text": text})
    assert r.status_code == 422 and r.json()["error"]["code"] == "import_needs_server"
    preview = await send(owner, text, apply=False, server_id=sid)
    assert short(preview) == [
        ("container", "host-1 / c1", "create"),
        ("container", "host-1 / c4", "create"),
    ]
    first, second = (x["container"] for x in preview)
    assert (first["expires_at"], first["grace_days"], first["freeze_days"]) == (
        "2027-11-30T12:00:00+08:00", 3, 7)  # fmt: skip
    assert (second["grace_days"], second["auto_destroy"]) == (0, False)
    await send(owner, text, server_id=sid)
    assert {x["result"] for x in await send(owner, text, server_id=sid)} == {"exists"}
    boxes = (await get(owner, sid))["containers"]
    assert [(b["name"], b["grace_days"], b["freeze_days"]) for b in boxes] == [
        ("c1", 3, 7),
        ("c4", 0, 7),
    ]


async def test_a_completed_file_fills_only_what_was_empty(owner):
    """The owner imports a bare list first and the same list with contracts later."""
    bare = """
servers:
  - alias: la-1
    ips: [{ip: 198.51.100.10}]
    ssh: {port: 22022, user: root}
    containers: [{name: c1, customer: Kai}, {name: c2, expires_at: "2027-05-01T10:00:00+08:00"}]
"""
    full = """
providers: [{id: rn, name: RackNerd}]
accounts: [{id: rn-main, provider: rn, login: me@example.com}]
servers:
  - alias: LA-1
    provider: rn
    account: rn-main
    location: {country: US, city: Los Angeles}
    ips: [{ip: 198.51.100.10, port_range: "20000-20019"}]
    ssh: {port: 1, user: other}
    contract: {price: 18.66, currency: USD, cycle: annual, next_due: 2027-11-27}
    containers:
      - {name: c1, customer: Somebody, expires_at: "2027-06-30T15:40:00+08:00", grace_days: 2}
      - {name: c2, expires_at: "2028-01-01T10:00:00+08:00"}
"""
    await send(owner, bare)
    preview = await send(owner, full, apply=False)
    found = {line["name"]: line for line in preview}
    assert found["LA-1"]["result"] == "update"
    assert {"provider_id", "account_id", "city", "contract", "port_range"} <= set(
        found["LA-1"]["filled"]
    )
    assert found["LA-1 / c1"]["filled"] == ["expires_at"]
    assert found["LA-1 / c2"]["differs"] == ["expires_at"]  # shown, not replaced
    (s,) = (await owner.get("/servers")).json()["items"]
    assert s["contract"] is None, "a preview changes nothing"

    await send(owner, full)
    (s,) = (await owner.get("/servers")).json()["items"]
    detail = (await owner.get(f"/servers/{s['id']}")).json()
    assert detail["contract"]["next_due_on"] == "2027-11-27" and detail["city"] == "Los Angeles"
    assert detail["ips"][0]["port_range"] == "20000-20019" and detail["ips"][0]["is_nat"]
    assert (detail["ssh_port"], detail["ssh_user"], detail["alias"]) == (22022, "root", "la-1")
    c1, c2 = detail["containers"]
    assert (c1["customer"], c1["grace_days"]) == ("Kai", 2)
    assert c1["expires_at"].startswith("2027-06-30T") and c2["expires_at"].startswith("2027-05-01T")
    again = await send(owner, full)
    assert {line["result"] for line in again} == {"exists"}


async def test_setup_keeps_what_was_prepared(res, http, account, root):
    from app.modules import prefs
    from tests.conftest import run_setup

    async with res.db() as db:
        p = (await prefs.load(db)).model_copy(update={"telegram_chat_id": "-100123"})
        await prefs.write(db, "prefs", p.model_dump())
        await db.commit()
    await root.execute("DELETE FROM users")
    await run_setup(res, http)
    kept = (await http.get("/settings")).json()
    assert "-100123" in str(kept) and "Asia/Shanghai" in str(kept)
