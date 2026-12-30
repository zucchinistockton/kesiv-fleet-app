"""A renewal only counts when somebody checked it, and nothing is left on a dying server (#11)."""

from __future__ import annotations

import datetime as dt

import pytest

from app import jobs
from app.modules import prefs
from tests.test_containers import add, connect_telegram
from tests.test_registry import contract, get, make_server

DAY = dt.timedelta(days=1)
DUE = dt.date(2027, 3, 10)
NOON = dt.datetime(2027, 3, 10, 4, tzinfo=dt.UTC)  # noon in Shanghai on the due date


async def run_on(res, remote, day: int) -> list[str]:
    """The hourly jobs, twice, ``day`` days after the due date; the messages they sent."""
    remote.sent.clear()
    for hour in range(2):
        assert await jobs.run(res, NOON + day * DAY + dt.timedelta(hours=hour))
    return [str(m["text"]) for m in remote.sent]


async def test_an_unchecked_charge_stays_visible(res, owner, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner, "auto", contract=contract(DUE, auto_renew=True))
    assert await run_on(res, remote, 0) != []  # due today: the usual reminder
    for day in (1, 2, 3):  # then one message a day, until the owner has looked
        (text,) = await run_on(res, remote, day)
        assert "Check with the provider" in text, day
    s = await get(owner, sid)
    assert s["contract"]["next_due_on"] == str(DUE) and s["history"] == []

    click = {"expected_due_on": str(DUE)}
    assert (await owner.post(f"/servers/{sid}/contract/renew", json=click)).status_code == 204
    assert await run_on(res, remote, 4) == []
    s = await get(owner, sid)
    assert s["contract"]["next_due_on"] == "2027-04-10"
    assert [(e["kind"], e["automatic"], e["amount"]) for e in s["history"]] == [
        ("renewed", False, "5.00")
    ]


async def test_the_question_ignores_the_overdue_preference(res, owner, remote):
    await connect_telegram(res, owner, overdue_daily=False)
    await make_server(owner, "auto", contract=contract(DUE, auto_renew=True))
    await make_server(owner, "manual", contract=contract(DUE))
    (text,) = await run_on(res, remote, 2)
    assert "auto" in text and "manual" not in text


async def test_letting_a_server_go_names_what_is_still_on_it(res, owner, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner, "drop", status="cancelling", contract=contract(DUE))
    await add(owner, sid, "paid", expires_at="2027-11-28T15:40:00+08:00")
    await add(owner, sid, "own")
    await add(owner, sid, "over", expires_at="2026-01-01")
    seen = {}
    for day in range(-15, 3):
        # The ended container has a message of its own; this is about the server.
        if texts := [x for x in await run_on(res, remote, day) if "Server renewals" in x]:
            (seen[day],) = texts
    assert sorted(seen) == [-14, -7, -3, -1]
    for text in seen.values():
        assert "own (no end), paid (until 2027-11-28)" in text
        assert "over" not in text.split("move first")[1]
    s = await get(owner, sid)
    assert s["status"] == "expired"


@pytest.fixture
async def today(res) -> dt.date:
    async with res.db() as db:
        return (await prefs.load(db)).today()


async def test_dashboard_warns_when_a_container_outlives_its_server(res, owner, today):
    soon, late = today + 10 * DAY, today + 200 * DAY
    cases = {
        "gone": {"status": "cancelled", "contract": contract(soon)},
        "expiring": {"status": "cancelling", "contract": contract(soon)},
        "unconfirmed": {"contract": contract(today - DAY, auto_renew=True)},
        "unpaid": {"contract": contract(soon)},
        "renews": {"contract": contract(soon, auto_renew=True)},
        "paid": {"contract": contract(late + DAY)},
        "unknown": {},
    }
    for alias, fields in cases.items():
        sid = await make_server(owner, alias, **fields)
        await add(owner, sid, "long", expires_at=str(late))
        await add(owner, sid, "short", expires_at=str(soon - DAY))
        await add(owner, sid, "done", expires_at=str(today - 100 * DAY))
    found = (await owner.get("/dashboard")).json()["at_risk"]
    assert {r["alias"]: (r["reason"], [c["name"] for c in r["containers"]]) for r in found} == {
        "gone": ("gone", ["long", "short"]),
        "unconfirmed": ("unconfirmed", ["long", "short"]),
        "expiring": ("expiring", ["long"]),
        "unpaid": ("unpaid", ["long"]),
    }
    assert [r["alias"] for r in found] == ["gone", "unconfirmed", "expiring", "unpaid"]
