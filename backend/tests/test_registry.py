"""Providers, servers, contracts, dashboard and import, through the HTTP API."""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from app import jobs
from app.modules import contracts, prefs


async def today(res) -> dt.date:
    async with res.db() as db:
        return (await prefs.load(db)).today()


async def make_server(http, alias="la-1", **fields) -> str:
    r = await http.post("/servers", json={"alias": alias, **fields})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def get(http, server_id: str) -> dict:
    return (await http.get(f"/servers/{server_id}")).json()


def contract(due: dt.date | None, **fields) -> dict:
    base = {"cycle": "monthly", "currency": "USD", "price": "5"}
    return {**base, "next_due_on": due and due.isoformat(), **fields}


# ---------------------------------------------------------------- providers and accounts
async def test_provider_in_use_cannot_be_deleted(res, owner):
    p = (await owner.post("/providers", json={"name": "RackNerd"})).json()["id"]
    assert (await owner.post("/providers", json={"name": "racknerd"})).status_code == 409
    a = (await owner.post("/accounts", json={"provider_id": p, "login": "me@x.io"})).json()["id"]
    s = await make_server(owner, provider_id=p, account_id=a)
    assert (await owner.delete(f"/providers/{p}")).json()["error"]["code"] == "in_use"
    assert (await owner.delete(f"/accounts/{a}")).json()["error"]["code"] == "in_use"
    await owner.put(f"/servers/{s}", json={"alias": "la-1", "status": "lost"})
    assert (await owner.delete(f"/accounts/{a}")).status_code == 204
    assert (await owner.delete(f"/providers/{p}")).status_code == 204


async def test_account_must_belong_to_the_provider(res, owner):
    ids = [(await owner.post("/providers", json={"name": n})).json()["id"] for n in ("A", "B")]
    account = {"provider_id": ids[0], "login": "me"}
    a = (await owner.post("/accounts", json=account)).json()["id"]
    r = await owner.post("/servers", json={"alias": "x", "provider_id": ids[1], "account_id": a})
    assert r.status_code == 422 and r.json()["error"]["field"] == "account_id"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "//evil.example"])
async def test_links_must_be_web_addresses(res, owner, url):
    r = await owner.post("/providers", json={"name": "x", "panel_url": url})
    assert r.status_code == 422


# ---------------------------------------------------------------- servers
async def test_server_round_trip_and_audit(res, owner):
    body = {
        "alias": "la-1",
        "country": "us",
        "ram_mb": 2048,
        "route_tags": ["CN2GIA", "cn2gia", " 9929 "],
        "ssh_port": 22022,
        "ssh_user": "root",
        "ips": [{"ip": "198.51.100.10"}, {"ip": "2001:DB8::1"}],
        "contract": contract(None, started_on="2026-11-30", price="18.66", cycle="annual"),
    }
    sid = await make_server(owner, **body)
    s = await get(owner, sid)
    assert s["country"] == "US" and s["route_tags"] == ["cn2gia", "9929"]
    assert [i["ip"] for i in s["ips"]] == ["198.51.100.10", "2001:db8::1"]
    assert s["contract"]["next_due_on"] == "2027-11-30"
    assert s["contract"]["monthly_cost"] == "1.56"
    body["contract"]["renewal_price"], body["city"] = "25", "Los Angeles"
    assert (await owner.put(f"/servers/{sid}", json=body)).status_code == 204
    s = await get(owner, sid)
    assert s["history"][0]["kind"] == "price_changed" and s["history"][0]["amount"] == "25.00"
    change = s["audit"][0]
    assert change["action"] == "server.updated"
    assert change["before"] == {"city": None, "contract.renewal_price_minor": None}
    assert change["after"] == {"city": "Los Angeles", "contract.renewal_price_minor": 2500}


async def test_alias_is_unique_and_live_servers_are_not_deleted(res, owner):
    sid = await make_server(owner)
    assert (await owner.post("/servers", json={"alias": "LA-1"})).status_code == 409
    assert (await owner.delete(f"/servers/{sid}")).json()["error"]["code"] == "still_live"
    await owner.put(f"/servers/{sid}", json={"alias": "la-1", "status": "cancelled"})
    assert (await owner.delete(f"/servers/{sid}")).status_code == 204
    assert (await owner.get(f"/servers/{sid}")).status_code == 404


async def test_saving_without_a_contract_keeps_the_existing_one(res, owner):
    sid = await make_server(owner, contract=contract(dt.date(2027, 1, 31)))
    await owner.put(f"/servers/{sid}", json={"alias": "la-1"})
    assert (await get(owner, sid))["contract"]["next_due_on"] == "2027-01-31"


async def test_children(res, owner):
    sid = await make_server(owner)
    link = {"kind": "forum_post", "url": "https://www.nodeseek.com/post-1-1"}
    assert (await owner.post(f"/servers/{sid}/sources", json=link)).status_code == 201
    assert (await owner.post(f"/servers/{sid}/sources", json={"kind": "review"})).status_code == 422
    run = {"tool": "yabs", "score": 8, "raw_output": "x" * 5000}
    assert (await owner.post(f"/servers/{sid}/evaluations", json=run)).status_code == 201
    s = await get(owner, sid)
    assert len(s["evaluations"][0]["raw_output"]) == 5000


# ---------------------------------------------------------------- renewals
async def test_renew_moves_the_date_once(res, owner):
    due = dt.date(2027, 1, 31)
    sid = await make_server(owner, contract=contract(due))
    click = {"expected_due_on": str(due)}
    assert (await owner.post(f"/servers/{sid}/contract/renew", json=click)).status_code == 204
    again = await owner.post(f"/servers/{sid}/contract/renew", json=click)
    assert again.json()["error"]["code"] == "already_changed"
    s = await get(owner, sid)
    assert s["contract"]["next_due_on"] == "2027-02-28"
    assert s["contract"]["following_due_on"] == "2027-03-31"
    assert s["history"][0]["amount"] == "5.00"


async def test_renew_with_other_date_and_price(res, owner):
    sid = await make_server(owner, contract=contract(None, cycle="one_time"))
    url = f"/servers/{sid}/contract/renew"
    assert (await owner.post(url, json={"expected_due_on": None})).json()["error"][
        "code"
    ] == "due_date_needed"
    body = {"expected_due_on": None, "next_due_on": "2027-06-15", "amount": "7.5", "note": "promo"}
    assert (await owner.post(url, json=body)).status_code == 204
    back = {"expected_due_on": "2027-06-15", "next_due_on": "2027-06-01"}
    assert (await owner.post(url, json=back)).json()["error"]["code"] == "due_date_not_later"
    event = (await get(owner, sid))["history"][0]
    assert (event["amount"], event["note"], event["due_after"]) == ("7.50", "promo", "2027-06-15")


async def test_let_expire_and_change_of_mind(res, owner):
    sid = await make_server(owner, contract=contract(dt.date(2027, 1, 31)))
    assert (await owner.post(f"/servers/{sid}/contract/let-expire")).status_code == 204
    s = await get(owner, sid)
    assert s["status"] == "cancelling" and s["contract"]["cancel_at_period_end"]
    await owner.post(f"/servers/{sid}/contract/keep")
    s = await get(owner, sid)
    assert s["status"] == "active" and not s["contract"]["cancel_at_period_end"]
    assert [e["kind"] for e in s["history"]] == ["kept", "cancelled"]


async def test_only_a_cancelled_server_moves_on_by_itself(res, owner):
    auto = await make_server(
        owner, "auto", contract=contract(dt.date(2026, 10, 31), auto_renew=True)
    )
    drop = await make_server(
        owner, "drop", status="cancelling", contract=contract(dt.date(2026, 12, 1))
    )
    wait = await make_server(owner, "wait", contract=contract(dt.date(2026, 12, 1)))
    for expected in (1, 0):  # the second run finds nothing left to do
        async with res.db() as db:
            assert await contracts.pass_due_dates(db, dt.date(2026, 12, 24)) == expected
    s = await get(owner, auto)
    assert s["contract"]["next_due_on"] == "2026-10-31" and s["history"] == []
    assert (await get(owner, drop))["status"] == "expired"
    s = await get(owner, wait)
    assert s["status"] == "active" and s["contract"]["next_due_on"] == "2026-12-01"


# ---------------------------------------------------------------- dashboard
async def test_dashboard_totals_and_gaps(res, owner, remote):
    await jobs.run(res)  # loads exchange rates
    now = await today(res)
    soon, later = now + dt.timedelta(days=5), now + dt.timedelta(days=90)
    await make_server(owner, "usd", role_tags=["proxy", "dev"], contract=contract(soon, price="12"))
    yen = contract(later, price="1620", currency="JPY")
    await make_server(owner, "jpy", role_tags=["proxy"], contract=yen)
    await make_server(owner, "odd", contract=contract(later, price="9", currency="THB"))
    await make_server(owner, "gone", status="cancelled", contract=contract(soon, price="99"))
    await make_server(owner, "late", contract=contract(now - dt.timedelta(days=1), price="0"))
    d = (await owner.get("/dashboard")).json()
    # 1620 JPY / 162 * 1.08 = 10.80 USD
    assert (d["monthly"], d["yearly"], d["unpriced"]) == ("22.80", "273.60", 1)
    assert d["by_role"] == [
        {"name": "proxy", "monthly": "16.80"},
        {"name": "dev", "monthly": "6.00"},
    ]
    assert [r["alias"] for r in d["renewals"]] == ["late", "usd"]
    gaps = {m["alias"]: m["gaps"] for m in d["missing"]}
    assert "gone" not in gaps and "fx_rate" in gaps["odd"] and "ips" in gaps["usd"]


async def test_dashboard_agrees_with_the_phase_0a_script(res, owner, remote, example_yaml):
    await jobs.run(res)
    r = await owner.post("/import", json={"text": example_yaml, "apply": True})
    assert r.status_code == 200, r.text
    root = Path(__file__).parents[2]
    script = [
        sys.executable,
        str(root / "tools/fleet_due.py"),
        str(root / "fleet/fleet.example.yaml"),
    ]
    done = subprocess.run(script, capture_output=True, text=True, check=True)  # noqa: ASYNC221, S603
    out = done.stdout
    monthly = out.split("Monthly cost ≈ ")[1].split()[0]
    assert Decimal((await owner.get("/dashboard")).json()["monthly"]) == Decimal(monthly)


async def test_dashboard_is_fast_with_200_servers(res, owner):
    rows = [
        {"alias": f"s{n}", "ips": [f"198.51.100.{n % 250}"], "provider": f"p{n % 15}",
         "contract": {"cycle": "annual", "price": 20, "next_due": "2027-01-05"}}
        for n in range(200)
    ]  # fmt: skip
    import json

    text = json.dumps({"servers": rows})
    assert (await owner.post("/import", json={"text": text, "apply": True})).status_code == 200
    for path in ("/dashboard", "/servers"):
        started = time.perf_counter()
        assert (await owner.get(path)).status_code == 200
        assert time.perf_counter() - started < 1, path
