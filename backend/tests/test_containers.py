"""Containers end at an hour, not on a day; their states, history and reminders (issue #9)."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest

from app import jobs
from app.models import Container
from app.modules import containers, prefs, telegram
from tests.conftest import ADMIN, dsn
from tests.test_registry import get, make_server

END = dt.datetime.fromisoformat("2027-11-28T15:40:00+08:00")
HOUR, DAY = dt.timedelta(hours=1), dt.timedelta(days=1)


async def add(http, server: str, name="c1", **fields) -> str:
    r = await http.post(f"/servers/{server}/containers", json={"name": name, **fields})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def only(http, server: str) -> dict:
    return (await get(http, server))["containers"][0]


# ---------------------------------------------------------------- end times
@pytest.mark.parametrize(
    ("sent", "shown"),
    [
        ("2027-11-28T15:40:00+08:00", "2027-11-28T15:40:00+08:00"),
        ("2027-11-28T07:40:00Z", "2027-11-28T15:40:00+08:00"),  # shown in the owner's zone
        ("2027-11-28T15:40:00", "2027-11-28T15:40:00+08:00"),  # no zone: the owner's
        ("2027-11-28", "2027-11-28T23:59:59+08:00"),  # no hour: the whole day
    ],
)
async def test_an_end_time_keeps_its_hour(res, owner, sent, shown):
    sid = await make_server(owner)
    await add(owner, sid, expires_at=sent)
    assert (await only(owner, sid))["expires_at"] == shown


async def test_import_keeps_the_hour(res, owner):
    text = """servers:
      - alias: a
        containers:
          - {name: quoted, expires_at: "2027-11-28T15:40:00+08:00", cycle: annual}
          - {name: plain, expires_at: 2027-11-27T15:44:00+08:00, expires_source: owner_set}
          - {name: day, expires_at: 2027-12-01}
          - {name: open}"""
    r = await owner.post("/import", json={"text": text, "apply": True})
    assert {x["result"] for x in r.json()["lines"]} == {"create"}, r.text
    s = (await owner.get("/servers")).json()["items"][0]
    found = {c["name"]: c for c in (await get(owner, s["id"]))["containers"]}
    assert {k: c["expires_at"] for k, c in found.items()} == {
        "quoted": "2027-11-28T15:40:00+08:00",
        "plain": "2027-11-27T15:44:00+08:00",
        "day": "2027-12-01T23:59:59+08:00",
        "open": None,
    }
    assert found["quoted"]["cycle"] == "annual" and found["plain"]["expires_source"] == "owner_set"


def test_state_changes_at_the_hour():
    c = Container(expires_at=END, grace_days=3, freeze_days=7, auto_destroy=True)
    second = dt.timedelta(seconds=1)
    for moment, state in (
        (END - second, "active"),
        (END, "grace"),
        (END + 3 * DAY - second, "grace"),
        (END + 3 * DAY, "frozen"),
        (END + 10 * DAY - second, "frozen"),
        (END + 10 * DAY, "ended"),
    ):
        assert containers.state_at(c, moment) == state, moment
    c.auto_destroy = False  # stays frozen until the owner decides
    assert containers.state_at(c, END + 100 * DAY) == "frozen"
    c.grace_days = 0  # hosts without expiry_grace_days
    assert containers.state_at(c, END) == "frozen"


async def test_history_outlives_the_record(res, owner, root):
    sid = await make_server(owner)
    box = {"name": "c1", "expires_at": "2027-01-31T10:00:00+08:00", "cycle": "monthly"}
    cid = await add(owner, sid, **box)
    assert await root.fetchval("SELECT anchor_day FROM containers") == 31
    assert (await owner.post(f"/servers/{sid}/containers", json=box)).status_code == 409
    await owner.put(f"/containers/{cid}", json=box)  # nothing changed, nothing written
    await owner.put(f"/containers/{cid}", json={**box, "expires_at": "2027-02-28T10:00:00+08:00"})
    await owner.put(f"/containers/{cid}", json={**box, "expires_at": "2027-02-01T10:00:00+08:00"})
    assert (await owner.delete(f"/containers/{cid}")).status_code == 204
    events = (await owner.get(f"/containers/{cid}/events")).json()
    assert [e["kind"] for e in events] == ["deleted", "modified", "renewed", "created"]
    renewed = events[2]
    assert renewed["before"]["expires_at"] == "2027-01-31T02:00:00+00:00"
    assert renewed["after"]["expires_at"] == "2027-02-28T02:00:00+00:00"
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with root.transaction():
            await root.execute("SET LOCAL ROLE fleet_app")
            await root.execute("DELETE FROM container_events")


async def test_dashboard_lists_the_soonest_first(res, owner):
    sid = await make_server(owner)
    now = dt.datetime.now(dt.UTC)
    for name, hours in (("later", 30), ("sooner", 29), ("far", 24 * 60)):
        await add(owner, sid, name, expires_at=(now + hours * HOUR).isoformat())
    listed = (await owner.get("/dashboard")).json()["containers"]
    assert [(c["server"], c["name"]) for c in listed] == [("la-1", "sooner"), ("la-1", "later")]


# ---------------------------------------------------------------- reminders
async def connect_telegram(res, http, **fields) -> None:
    async with res.db() as db:
        await prefs.write(db, "prefs", {"timezone": "Asia/Shanghai", "reminder_hour": 9,
                                        "telegram_chat_id": "42", **fields})  # fmt: skip
        from app.modules import secrets

        await secrets.put_setting(db, res.vault, telegram.TOKEN_KEY, "123456:" + "x" * 35)
        await db.commit()


async def test_each_message_exactly_once(res, owner, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner, "tokyo<1>")
    await add(owner, sid, customer="A&B", expires_at=END.isoformat())
    await add(owner, sid, "open")  # no end, no message
    seen = {}
    moment = END - 9 * DAY
    while moment < END + 13 * DAY:
        remote.sent.clear()
        async with res.db() as db:
            await jobs.container_reminders(res, db, moment)
        if remote.sent:
            seen[moment] = remote.sent[0]["text"]
        moment += 2 * HOUR  # hits nine o'clock and the hour of the end
    nine = END.replace(hour=9, minute=0)
    # Days are announced at nine, a new phase at its hour, never at night.
    assert [t.astimezone(END.tzinfo).replace(minute=0) for t in seen] == [
        nine - 7 * DAY, nine - 3 * DAY, nine - DAY,
        END.replace(minute=0), END.replace(minute=0) + 3 * DAY, END.replace(minute=0) + 10 * DAY,
    ]  # fmt: skip
    texts = list(seen.values())
    assert "due in 7 days" in texts[0] and "due tomorrow" in texts[2]
    assert "running until 2027-12-01 15:40" in texts[3]
    assert "deletion from 2027-12-08 15:40" in texts[4] and "deletion is due" in texts[5]
    assert all("tokyo&lt;1&gt; / c1" in x and "A&amp;B" in x for x in texts)


async def test_a_renewed_container_is_reminded_again(res, owner, remote):
    await connect_telegram(res, owner, language="zh-CN")
    sid = await make_server(owner)
    cid = await add(owner, sid, expires_at=END.isoformat())

    async def run(moment: dt.datetime) -> int:
        remote.sent.clear()
        async with res.db() as db:
            await jobs.container_reminders(res, db, moment)
        return len(remote.sent)

    assert [await run(END - DAY), await run(END - DAY + HOUR)] == [1, 0]
    later = END + 30 * DAY
    await owner.put(f"/containers/{cid}", json={"name": "c1", "expires_at": later.isoformat()})
    assert [await run(END), await run(later - DAY), await run(later - DAY)] == [0, 1, 0]
    assert "明天到期" in remote.sent[0]["text"] if remote.sent else True


async def test_nothing_is_lost_when_telegram_is_down(res, owner, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner)
    await add(owner, sid, expires_at=END.isoformat())
    remote.telegram_down = True
    assert await jobs.run(res, END - DAY) is False
    assert (await owner.get("/dashboard")).json()["problems"][0]["code"] == "jobs_stale"
    remote.telegram_down = False
    remote.sent.clear()
    assert await jobs.run(res, END - DAY + HOUR) is True
    assert len(remote.sent) == 1


async def test_archived_servers_are_left_alone(res, owner, remote):
    await connect_telegram(res, owner)
    sid = await make_server(owner, status="lost")
    await add(owner, sid, expires_at=END.isoformat())
    async with res.db() as db:
        assert await jobs.container_reminders(res, db, END - DAY) == "nothing new"


@pytest.mark.parametrize("language", ["en", "zh-CN"])
def test_many_containers_fit_into_several_messages(language):
    row = {"server": "s", "name": "n" * 60, "customer": None, "state": "active", "days_left": 3,
           "expires_at": END, "frozen_from": END, "deleted_from": END}  # fmt: skip
    texts = telegram.container_messages([row] * 100, language)
    assert len(texts) > 1 and all(len(x) <= 4096 for x in texts)
    assert sum(x.count("n" * 60) for x in texts) == 100


# ---------------------------------------------------------------- migration
async def test_existing_days_become_the_end_of_that_day():
    admin = await asyncpg.connect(dsn("postgres"))
    name = f"fleet_migrate_{os.getpid()}"
    await admin.execute(f"CREATE DATABASE {name} OWNER fleet_owner")
    url = ADMIN.set(database=name).render_as_string(False)

    def alembic(*args: str) -> None:
        subprocess.run([sys.executable, "-m", "alembic", *args], check=True,  # noqa: S603
                       cwd=Path(__file__).parent.parent,
                       env={**os.environ, "FLEET_MIGRATE_DATABASE_URL": url})  # fmt: skip

    try:
        alembic("upgrade", "0001")
        db = await asyncpg.connect(dsn(name))
        await db.execute("""INSERT INTO settings VALUES ('prefs', '{"timezone": "Asia/Shanghai"}');
            INSERT INTO servers (id, alias) VALUES (gen_random_uuid(), 'a');
            INSERT INTO containers (id, server_id, name, expires_on)
              SELECT gen_random_uuid(), id, n, d::date FROM servers,
              (VALUES ('c1', '2027-12-01'), ('c2', NULL)) v(n, d)""")
        alembic("upgrade", "0002")
        rows = await db.fetch(
            "SELECT name, expires_at, cycle, auto_renew FROM containers ORDER BY 1"
        )
        assert rows[0]["expires_at"].isoformat() == "2027-12-01T15:59:59+00:00"
        assert rows[1]["expires_at"] is None and rows[1]["cycle"] == "none"
        assert rows[1]["auto_renew"] is False
        alembic("downgrade", "0001")
        assert str(await db.fetchval("SELECT max(expires_on) FROM containers")) == "2027-12-01"
        await db.close()
    finally:
        await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        await admin.close()
