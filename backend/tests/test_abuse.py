"""Signs of abuse become cases and messages; busy but normal containers stay quiet (issue #25)."""

from __future__ import annotations

import datetime as dt

import asyncpg
import pytest

from app import jobs
from app.models import Container
from app.modules import abuse, telegram
from app.modules.abuse_rules import (
    LEVELS,
    RULES,
    Limits,
    PortUse,
    Sample,
    TargetUse,
    evaluate,
    unusual_traffic,
)
from tests.conftest import dsn
from tests.test_containers import add, connect_telegram
from tests.test_registry import make_server

MINUTE, HOUR, DAY = dt.timedelta(minutes=1), dt.timedelta(hours=1), dt.timedelta(days=1)
NOW = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)
GB = 10**9


def scan(port=8080, hosts=120, failed=110) -> dict:
    return {"ports": [PortUse(port=port, hosts=hosts, failed=failed, examples=["203.0.113.9"])],
            "connections": hosts}  # fmt: skip


def names(*samples: Sample, limits: Limits | None = None) -> list[str]:
    return [s.rule for s in evaluate(samples, limits or Limits())]


# ---------------------------------------------------------------- rules
@pytest.mark.parametrize(
    ("measured", "expected"),
    [
        (scan(), ["scan_hosts"]),
        # A busy proxy: many addresses, nearly all answer.
        (scan(443, 300, 12), []),
        (scan(443, 2900, 400), []),
        # Guessing passwords: the hosts do answer, but 25 a minute is not normal use.
        (scan(22, 25, 0), ["scan_hosts"]),
        (scan(22, 5, 5), []),  # an administrator with some dead servers
        ({"targets": [TargetUse(host="203.0.113.9", connections=90, ports=80, failed=75)]},
         ["scan_ports"]),
        ({"targets": [TargetUse(host="203.0.113.9", connections=900, ports=80, failed=2)]}, []),
        ({"smtp": 3}, ["smtp"]),
        ({"smtp": 2}, []),
        ({"submission": 30}, ["smtp_submission"]),
        ({"targets": [TargetUse(host="203.0.113.9", connections=3000, ports=1, failed=0)],
          "connections": 3000}, ["flood"]),
        ({"tx_packets": 60 * 25_000, "tx": 60 * 25_000 * 60}, ["flood"]),
        # 350 Mbit/s of big packets is a download through the proxy.
        ({"tx_packets": 60 * 30_000, "tx": 60 * 30_000 * 1400}, []),
        ({"connections": 3000}, ["connections"]),
        ({"disk": 93.0}, ["disk"]),
        ({"memory": 40.0, "oom_kills": 1}, ["memory"]),
        ({"cpu": 100.0, "memory": 100.0}, []),  # one busy minute
        ({}, []),
    ],
)  # fmt: skip
def test_one_minute(measured, expected):
    assert names(Sample(minute=NOW, **measured)) == expected


def test_load_must_last():
    def busy(n, **change):
        return [Sample(minute=NOW - i * MINUTE, cpu=95, memory=97, **change) for i in range(n)][
            ::-1
        ]

    assert names(*busy(10)) == []
    assert names(*busy(15)) == ["memory"]
    assert names(*busy(60)) == ["cpu", "memory"]
    gap = busy(60)
    del gap[20:23]  # the node was away for three minutes
    assert "cpu" in names(*gap)
    gap[30] = Sample(minute=gap[30].minute, cpu=12, memory=97)
    assert "cpu" not in names(*gap)


def test_mail_is_counted_over_ten_minutes():
    one = [Sample(minute=NOW + i * MINUTE, smtp=1) for i in range(3)]
    assert names(*one[:2]) == [] and names(*one) == ["smtp"]
    assert names(*one, Sample(minute=NOW + 4 * MINUTE)) == []  # an old burst does not fire again
    assert names(one[0], one[1], Sample(minute=NOW + 12 * MINUTE, smtp=1)) == []


def test_unusual_traffic_needs_a_past():
    k = Limits()
    assert unusual_traffic(200 * GB, [10 * GB] * 2, k) is None  # two days say nothing yet
    assert unusual_traffic(40 * GB, [GB] * 7, k) is None  # little in absolute terms
    assert unusual_traffic(200 * GB, [100 * GB] * 7, k) is None  # a busy container is used to it
    found = unusual_traffic(200 * GB, [10 * GB] * 6 + [500 * GB], k)
    assert found and found.facts == {"gb": 200, "usual_gb": 10}


def test_every_rule_has_a_message_in_both_languages():
    facts = {"port": 1, "hosts": 1, "failed": 1, "ports": 1, "connections": 1, "minutes": 1,
             "packets": 1, "gb": 1, "usual_gb": 1, "percent": 1, "killed": 0}  # fmt: skip
    for language in telegram.TEXTS:
        for rule in RULES:
            row = {"server": "a<1>", "name": "c1", "rule": rule, "level": LEVELS[0], "at": NOW,
                   "evidence": {**facts, "examples": ["203.0.113.9"]}}  # fmt: skip
            (text,) = telegram.abuse_messages([row], language, "Asia/Shanghai")
            assert "a&lt;1&gt; / c1" in text and "{" not in text
            assert "203.0.113.9" not in text  # contacted addresses stay in the console


# ---------------------------------------------------------------- cases
@pytest.fixture
async def feed(res, owner):
    """A container, and a way to hand in its measurements as the agent will."""
    box = await add(owner, await make_server(owner, "la-1"), "c1")

    async def give(*samples: Sample, now: dt.datetime | None = None) -> None:
        async with res.db() as db:
            c = await db.get(Container, box)
            now = now or samples[-1].minute
            await abuse.ingest(db, c, samples, now)
            await db.commit()
            await abuse.alert(res, db, now, summary=False)

    give.box = box
    return give


async def cases(owner, **query) -> list[dict]:
    return (await owner.get("/abuse/cases", params=query)).json()


async def test_ten_minutes_of_scanning_give_one_case_and_one_message(res, owner, remote, feed):
    await connect_telegram(res, owner)
    for i in range(10):
        s = Sample(minute=NOW + i * MINUTE, **scan(hosts=100 + i, failed=95))
        await feed(s)
        await feed(s)  # delivered twice
    (c,) = await cases(owner)
    assert (c["rule"], c["level"], c["state"], c["signals"]) == ("scan_hosts", "high", "open", 10)
    assert c["evidence"]["hosts"] == 109 and c["evidence"]["examples"] == ["203.0.113.9"]
    assert len(remote.sent) == 1 and "port scan" in str(remote.sent[0]["text"])
    detail = (await owner.get(f"/abuse/cases/{c['id']}")).json()
    assert [e["kind"] for e in detail["events"]] == ["signal"]  # not one line a minute

    later = NOW + 7 * HOUR
    await feed(Sample(minute=later, **scan()))
    assert len(remote.sent) == 2  # still going on after six hours


async def test_a_busy_proxy_raises_nothing(res, owner, remote, feed):
    await connect_telegram(res, owner)
    normal = {**scan(443, 300, 9), "cpu": 55, "memory": 70, "tx": 2 * GB, "tx_packets": 1_600_000}
    await feed(*(Sample(minute=NOW - i * MINUTE, **normal) for i in range(90)), now=NOW)
    assert await cases(owner) == [] and remote.sent == []


async def test_a_failed_message_is_sent_later(res, owner, remote, feed):
    await connect_telegram(res, owner)
    remote.telegram_down = True
    with pytest.raises(Exception, match="Telegram"):
        await feed(Sample(minute=NOW, **scan()))
    (c,) = await cases(owner)
    assert c["alerted_at"] is None  # the case is kept all the same
    remote.telegram_down = False
    assert await jobs.run(res, NOW + HOUR)
    assert len([m for m in remote.sent if "port scan" in str(m["text"])]) == 1


async def test_small_things_come_once_a_day(res, owner, remote, feed):
    await connect_telegram(res, owner)
    noon = NOW.replace(hour=4, minute=0)
    await feed(Sample(minute=noon, disk=95.0), now=noon)
    assert remote.sent == []
    for hour in range(3):
        await jobs.run(res, noon + hour * HOUR)
    assert len(remote.sent) == 1 and "disk at 95 %" in str(remote.sent[0]["text"])


async def test_an_exception_is_quiet_until_its_end(res, owner, feed):
    now = dt.datetime.now(dt.UTC)
    body = {"container_id": feed.box, "rule": "scan_hosts", "port": 8080, "reason": "own scanner"}
    for until, status in ((now - HOUR, 422), (now + 120 * DAY, 422), (now + 2 * DAY, 201)):
        r = await owner.post("/abuse/exceptions", json={**body, "until": until.isoformat()})
        assert r.status_code == status, r.text
    await feed(Sample(minute=NOW, **scan()))
    assert await cases(owner) == []
    await feed(Sample(minute=NOW + MINUTE, **scan(port=9000)))  # another port is not covered
    assert [c["port"] for c in await cases(owner)] == [9000]
    c = (await cases(owner))[0]
    await owner.post(f"/abuse/cases/{c['id']}/state", json={"state": "closed", "reason": "done"})
    await feed(Sample(minute=NOW + 3 * DAY, **scan()))  # the exception is over
    assert [c["port"] for c in await cases(owner)] == [8080]
    assert "abuse.exception_added" in str((await owner.get("/audit")).json())


async def test_a_dismissed_case_is_not_asked_again_at_once(res, owner, remote, feed):
    await connect_telegram(res, owner)
    now = dt.datetime.now(dt.UTC)
    await feed(Sample(minute=NOW, connections=3500), now=now)  # medium
    (c,) = await cases(owner)
    url = f"/abuse/cases/{c['id']}"
    assert (await owner.post(f"{url}/state", json={"state": "dismissed"})).status_code == 422
    r = await owner.post(f"{url}/state", json={"state": "dismissed", "reason": "load test"})
    assert r.status_code == 204
    await feed(Sample(minute=NOW + MINUTE, connections=3500), now=now + MINUTE)
    assert await cases(owner) == [] and (await cases(owner, done=True))[0]["signals"] == 2
    await feed(Sample(minute=NOW + 8 * HOUR, connections=3500), now=now + 8 * HOUR)
    assert len(await cases(owner)) == 1  # hours later it is a new case


async def test_an_appeal_must_be_answered(res, owner, feed):
    await feed(Sample(minute=NOW, smtp=9))
    (c,) = await cases(owner)
    url = f"/abuse/cases/{c['id']}"

    async def say(path, **body):
        r = await owner.post(f"{url}/{path}", json=body)
        return r.json()["error"]["code"] if r.content else r.status_code

    assert await say("words", kind="answer", text="?") == "case_state"
    assert await say("state", state="confirmed") == 204
    assert await say("words", kind="appeal", text="It was our newsletter") == 204
    assert await say("state", state="closed", reason="x") == "appeal_open"
    assert await say("words", kind="answer", text="Use a mail service instead") == 204
    assert await say("state", state="closed", reason="solved") == 204
    detail = (await owner.get(url)).json()
    assert detail["state"] == "closed"
    assert [e["kind"] for e in detail["events"]] == ["state", "answer", "appeal", "state", "signal"]


async def test_a_report_from_a_provider_opens_a_case(res, owner, feed, root):
    sid = str(await root.fetchval("SELECT server_id FROM containers"))
    body = {"server_id": sid, "text": "Your address attacked us", "address": "198.51.100.7",
            "port": 41822, "at": "2026-12-30T14:03:00Z"}  # fmt: skip
    r = await owner.post("/abuse/cases", json=body)
    assert r.status_code == 201, r.text
    (c,) = await cases(owner)
    assert (c["rule"], c["container_id"], c["port"]) == ("report", None, 41822)
    other = await make_server(owner, "other")
    wrong = {**body, "server_id": other, "container_id": str(feed.box)}
    assert (await owner.post("/abuse/cases", json=wrong)).status_code == 404


async def test_the_clock_of_a_node_is_not_trusted(res, owner, feed, root):
    for off in (-2 * DAY, HOUR):
        await feed(Sample(minute=NOW + off, **scan()), now=NOW)
    assert await cases(owner) == [] and not await root.fetchval(
        "SELECT count(*) FROM usage_samples"
    )


async def test_old_measurements_are_dropped(res, owner, feed, root):
    for age in (9, 1):
        await feed(Sample(minute=NOW - age * DAY, tx=5), now=NOW - age * DAY)
    await jobs.run(res, NOW)
    assert await root.fetchval("SELECT count(*) FROM usage_samples") == 1


async def test_limits_can_be_changed(res, owner, feed):
    now = (await owner.get("/abuse/limits")).json()
    assert now["now"] == now["default"]
    r = await owner.put("/abuse/limits", json={**now["now"], "scan_hosts": 500})
    assert r.status_code == 204
    await feed(Sample(minute=NOW, **scan()))
    assert await cases(owner) == []
    assert (await owner.put("/abuse/limits", json={"scan_hosts": 0})).status_code == 422


async def test_the_app_cannot_rewrite_a_case_history(res, owner, feed, database):
    await feed(Sample(minute=NOW, **scan()))
    app = await asyncpg.connect(dsn(database).replace("postgres:", "fleet_app:", 1))
    try:
        for sql in ("UPDATE abuse_case_events SET text='x'", "DELETE FROM abuse_case_events",
                    "DELETE FROM abuse_cases", "UPDATE usage_samples SET tx=0"):  # fmt: skip
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await app.execute(sql)
    finally:
        await app.close()
