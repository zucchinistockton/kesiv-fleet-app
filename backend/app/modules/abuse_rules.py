"""What counts as a sign of abuse (docs/10-abuse-monitoring.md, section 3).

Pure functions: measurements in, signals out. They see what the host sees from outside, never what
runs in a container. "Failed" means that nobody answered or that the connection was refused: a busy
proxy talks to hundreds of addresses that answer, a scanner mostly to some that do not.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

LEVELS = ("low", "medium", "high", "critical")
RULES = ("scan_hosts", "scan_ports", "smtp", "smtp_submission", "flood", "connections",
         "traffic", "cpu", "memory", "disk")  # fmt: skip
# Ports where people guess passwords. A few dozen different hosts a minute is never normal use.
LOGIN_PORTS = frozenset({22, 23, 445, 1433, 3306, 3389, 5432, 5900, 6379})
SMALL_PACKET = 300  # bytes; a download through a proxy has far bigger ones
MINUTE = dt.timedelta(minutes=1)

Count = Annotated[int, Field(ge=0, le=2**53)]
Port = Annotated[int, Field(ge=0, le=65535)]
Percent = Annotated[float, Field(ge=0, le=100_000)]
Address = Annotated[str, Field(max_length=45, pattern=r"^[0-9a-fA-F.:]+$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PortUse(Strict):
    """New connections of one minute to one destination port."""

    port: Port
    hosts: Count
    failed: Count  # hosts that never answered or refused
    examples: Annotated[list[Address], Field(max_length=5)] = []


class TargetUse(Strict):
    """New connections of one minute to one destination address."""

    host: Address
    connections: Count
    ports: Count
    failed: Count  # ports that never answered or refused


class Sample(Strict):
    """One container, one minute. ``None`` means that the node could not measure it."""

    minute: dt.datetime
    cpu: Percent | None = None  # percent of the container's limit
    memory: Percent | None = None
    disk: Percent | None = None
    oom_kills: Count = 0
    rx: Count = 0  # bytes
    tx: Count = 0
    tx_packets: Count = 0
    connections: Count = 0
    smtp: Count = 0
    submission: Count = 0
    ports: Annotated[list[PortUse], Field(max_length=10)] = []
    targets: Annotated[list[TargetUse], Field(max_length=10)] = []


class Limits(Strict):
    """Starting points; issue #29 replaces them with values from two weeks of watching."""

    scan_hosts: Annotated[int, Field(ge=5, le=100_000)] = 60
    login_hosts: Annotated[int, Field(ge=5, le=100_000)] = 20
    scan_ports: Annotated[int, Field(ge=5, le=65535)] = 40
    smtp: Annotated[int, Field(ge=1, le=100_000)] = 3
    submission: Annotated[int, Field(ge=1, le=100_000)] = 30
    flood_packets: Annotated[int, Field(ge=1000, le=10_000_000)] = 20_000  # a second
    flood_connections: Annotated[int, Field(ge=100, le=1_000_000)] = 3000
    connections: Annotated[int, Field(ge=100, le=1_000_000)] = 3000
    traffic_factor: Annotated[int, Field(ge=2, le=1000)] = 5
    traffic_gb: Annotated[int, Field(ge=1, le=1_000_000)] = 50
    cpu: Annotated[int, Field(ge=10, le=100)] = 90
    memory: Annotated[int, Field(ge=10, le=100)] = 95
    disk: Annotated[int, Field(ge=10, le=100)] = 90


@dataclass(frozen=True)
class Signal:
    rule: str
    level: str
    port: int | None = None
    facts: dict[str, int] = field(default_factory=dict)
    examples: list[str] = field(default_factory=list)


def _scans(s: Sample, k: Limits) -> list[Signal]:
    out = []
    for p in sorted(s.ports, key=lambda p: -p.hosts):
        enough = k.login_hosts if p.port in LOGIN_PORTS else k.scan_hosts
        silent = p.failed * 2 >= p.hosts
        if p.hosts >= enough and (silent or p.port in LOGIN_PORTS):
            facts = {"port": p.port, "hosts": p.hosts, "failed": p.failed}
            out.append(Signal("scan_hosts", "high", p.port, facts, p.examples))
            break  # the busiest port says enough
    for t in sorted(s.targets, key=lambda t: -t.ports):
        if t.ports >= k.scan_ports and t.failed * 2 >= t.ports:
            facts = {"ports": t.ports, "failed": t.failed}
            out.append(Signal("scan_ports", "high", None, facts, [t.host]))
            break
    return out


def _load(window: Sequence[Sample], k: Limits) -> list[Signal]:
    """``window``: the last hour, oldest first. A gap of a few minutes does not reset a rule."""
    now, out = window[-1], []

    def always(key: str, minutes: int, limit: int) -> bool:
        since = now.minute - minutes * MINUTE
        values = [getattr(s, key) for s in window if s.minute > since]
        known = [v for v in values if v is not None]
        return len(known) >= minutes * 0.9 and min(known) >= limit

    if always("cpu", 60, k.cpu):
        out.append(Signal("cpu", "low", facts={"percent": round(now.cpu or 0), "minutes": 60}))
    if now.oom_kills or always("memory", 15, k.memory):
        facts = {"percent": round(now.memory or 0), "killed": now.oom_kills}
        out.append(Signal("memory", "low", facts=facts))
    if now.disk is not None and now.disk >= k.disk:
        out.append(Signal("disk", "low", facts={"percent": round(now.disk)}))
    return out


def _mail(window: Sequence[Sample], k: Limits) -> list[Signal]:
    now = window[-1]
    recent = [s for s in window if s.minute > now.minute - 10 * MINUTE]
    out = []
    # Only when the newest minute has some, so an old burst does not fire ten times.
    if now.smtp and (n := sum(s.smtp for s in recent)) >= k.smtp:
        out.append(Signal("smtp", "high", 25, {"connections": n, "minutes": 10}))
    if now.submission and (n := sum(s.submission for s in recent)) >= k.submission:
        out.append(Signal("smtp_submission", "medium", 587, {"connections": n, "minutes": 10}))
    return out


def _floods(s: Sample, k: Limits) -> list[Signal]:
    out = []
    rate, size = s.tx_packets // 60, s.tx // max(1, s.tx_packets)
    busiest = max(s.targets, key=lambda t: t.connections, default=None)
    if busiest and busiest.connections >= k.flood_connections:
        facts = {"connections": busiest.connections, "packets": rate}
        out.append(Signal("flood", "critical", None, facts, [busiest.host]))
    elif rate >= k.flood_packets and size < SMALL_PACKET:
        examples = [busiest.host] if busiest else []
        facts = {"connections": s.connections, "packets": rate}
        out.append(Signal("flood", "critical", None, facts, examples))
    elif s.connections >= k.connections:
        out.append(Signal("connections", "medium", facts={"connections": s.connections}))
    return out


def evaluate(window: Sequence[Sample], limits: Limits) -> list[Signal]:
    """Signals of the newest minute in ``window`` (one container, oldest first, up to an hour)."""
    if not window:
        return []
    now = window[-1]
    return [
        *_scans(now, limits),
        *_mail(window, limits),
        *_floods(now, limits),
        *_load(window, limits),
    ]


def unusual_traffic(today: int, days: Sequence[int], limits: Limits) -> Signal | None:
    """``today``: bytes sent in the last 24 hours; ``days``: in each full day before that."""
    if len(days) < 3 or today < limits.traffic_gb * 10**9:
        return None
    usual = median(days)
    if today < usual * limits.traffic_factor:
        return None
    facts = {"gb": today // 10**9, "usual_gb": int(usual) // 10**9}
    return Signal("traffic", "medium", facts=facts)
