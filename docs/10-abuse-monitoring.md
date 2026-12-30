# 10 · Abuse and security monitoring

Similar projects had to close because of abuse. One bad container can cost the owner the whole server: the provider sees one address, not the container behind it.

This page adds to requirements that exist. It replaces none of them.

| Exists already | Where | What this page adds |
|---|---|---|
| SMTP block, connection rate, scan alert | PRT-05 | How it is detected, thresholds, what happens next |
| report → evidence → suspend → notify → resolve | ADM-04 | Cases, exceptions, appeals |
| CPU, memory, disk, bandwidth limits | CTN-04, CTN-05, #15 | Watching use against the limit |
| Traffic accounting and quotas | TRF-01 to TRF-03 | Unusual traffic, not billing |
| Alerts, audit log | NTF-01, AUD-01 | Alert rules without noise |
| Agent, whitelisted operations | #12, NOD-03 | Sensors as part of the same agent |

## 1. Rules that everything here follows
1. **Watch and report by default.** No sensor changes anything on a host: no firewall rule, no setting, no process in a container.
2. **Only the owner acts.** A measure (throttle, block, isolate, stop) is one click by the owner on one container, with the second factor, and it can be undone. Nothing in this module can delete a container.
3. **Measures need a `managed` container** (#14). For all others the console shows evidence and the commands, and does nothing.
4. **Look at the network from outside, not into the container.** Searching process names inside is defeated by a renamed program. The host sees every connection whatever the program is called.
5. **Connection data stays on the node.** The controller gets counts and a few examples, never the list of who visited what.
6. **An alert must be worth reading.** One message per container and rule, then silence until it gets worse or six hours pass.

## 2. What is watched
| Source on the host | Read-only because | Gives |
|---|---|---|
| Connection tracking events (netlink) | a subscription; no rule needed | new connections: container, destination, port, answered or not, the public port after NAT |
| cgroup v2 files of the container | files under `/sys/fs/cgroup` | CPU time, memory, out-of-memory kills, disk I/O, processes |
| Counters of the container's network card | files under `/sys/class/net` | bytes and packets in and out |
| Incus state (#12) | `GET` on the local socket | limits, disk use, addresses, port rules |

If connection events are off on a host (`nf_conntrack_events = 0`), the agent reports "no connection data" and the console says so. It does not switch them on.

## 3. Rules
A window is one minute unless stated. The thresholds are settings for the whole fleet; a container that differs gets an exception (section 4). They are starting points 💭 and are adjusted after two weeks of watching (#29). "Failed" means never answered or refused.

| Rule | Fires when | Level |
|---|---|---|
| `scan_hosts` | ≥ 60 destinations on one port, and at least half failed. For login ports (22, 23, 445, 1433, 3306, 3389, 5432, 5900, 6379) ≥ 20 destinations, failed or not | high |
| `scan_ports` | ≥ 40 ports on one destination, and at least half failed | high |
| `smtp` | ≥ 3 connections to port 25 in 10 minutes | high |
| `smtp_submission` | ≥ 30 connections to 465 or 587 in 10 minutes | medium |
| `flood` | ≥ 20 000 small packets (below 300 bytes on average) a second out for one minute, or ≥ 3 000 new connections to one destination | critical |
| `connections` | ≥ 3 000 new connections, whatever the destination | medium |
| `traffic` | more sent in 24 hours than 5 × the median of the last 7 days (at least 3 are needed), and ≥ 50 GB | medium |
| `cpu` | ≥ 90 % of its limit for 60 minutes | low |
| `memory` | ≥ 95 % of its limit for 15 minutes, or a process was killed for lack of memory | low |
| `disk` | ≥ 90 % of its limit | low |

**Why "failed" matters:** a proxy with many users also opens hundreds of connections to different addresses, nearly all on 443 and nearly all answered. A scanner mostly hits addresses where nobody answers. In the same way, a fast download through a proxy sends many packets, but big ones.

**Not used:** names of programs, contents of packets, lists of "bad" countries.

## 4. From a signal to a case
```
sensor on the node ─► counts per container and minute ─► rules (controller) ─► event
event ─► open case for this container and rule? ─yes─► add to it
                         └─no─► exception fits? ─yes─► record only
                                     └─no─► new case ─► Telegram at once (high, critical)
                                                     └► daily summary (medium, low)
```
| State of a case | Meaning |
|---|---|
| `open` | new, nobody looked yet |
| `watching` | the owner looked and waits |
| `confirmed` | it is abuse; measures are possible |
| `dismissed` | false alarm; one click makes an exception from it |
| `appealed` | the user of the container objects |
| `closed` | done; the reason is required |

- **Exception:** container, rule, optional port, reason and **an end date** (90 days at most). An expired exception stops working by itself and is listed.
- **Reports from outside** (a provider's mail, AbuseIPDB) open a case by hand, with address, port and time. The trace in section 5 finds the container.
- **Appeal:** text, date and answer are part of the case. Until customers have a login (P2) the owner enters it; the customer form is part of CUS-06. An appeal never lifts a measure by itself, and the case cannot be closed while it is unanswered.
- **After an answer** (false alarm, closed) the same signal is added quietly for six hours. If it comes back worse, or later, it is a new case.
- Every change of a case is in `abuse_case_events`, which the app can only add to, and in the audit log.

## 5. Which container was it? (NAT)
A provider writes: "your address, port 41822, 14:03 UTC". Two records answer that:
1. **Inbound:** `port_allocations` with `from` and `until`. A port is not reused for 24 hours (#15).
2. **Outbound:** a connection log **on the node**: time, protocol, container, port inside, public port, destination and port. Kept 14 days, at most 500 MB, readable by root only. The controller asks for one address, port and time (`trace.lookup`, ± 5 minutes, at most 50 lines). Every question is in the audit log.

## 6. Measures
Only for `managed` containers, by the owner, with the second factor, reversible.

| Step | Effect | How |
|---|---|---|
| Block mail | no new connections to port 25 | own nftables table `inet kesiv_abuse` on the host |
| Slow down | connection rate and Mbit/s | the same table; `limits.egress`, `limits.ingress` |
| Isolate | no new connections in or out; it keeps running, the evidence stays | the same table |
| Suspend | stopped, no autostart; end date and renewal are paused | #15 |

- The table is the agent's own. Removing it removes every measure. Other rules on the host are not touched.
- A measure has an end (24 hours by default, "until I lift it" possible), so nothing is forgotten.
- New containers made by the platform (#17) start with port 25 blocked.

## 7. Order of work
| Phase | Result | Needs |
|---|---|---|
| A1 (#25) | Rules, cases, exceptions, appeals, alerts and the console page, tested with recorded data | – |
| A2 (#26) | Sensors in the agent: real counts from a lab container, then a real server | #12 |
| A3 (#27) | Trace: connection log on the node, port history, lookup | A2 |
| A4 (#29) | Watching for two weeks on the owner's containers; thresholds adjusted | A2, an agent on real servers |
| A5 (#28) | Measures on lab containers, then on `managed` ones | #14, #15, #18 |

A1 to A4 change nothing on any server except the agent itself.

## 8. Tests that must exist
- A port scan from a lab container raises one alert within two minutes (PRT-05); a second scan within six hours raises none.
- 300 answered connections a minute to different addresses on 443 raise nothing.
- An exception stops the alert, and the alert returns after its end date.
- With the module on, `nft list ruleset` on the lab host is byte for byte the same as before.
- A `recorded` or `observed` container refuses every measure, in the agent as well.
- The app's database role cannot change or delete a case event.

## 9. Limits of this design
- Connections inside one container's own VPN or proxy are seen as that container's. That is intended: the provider sees the same.
- Slow scans (a few addresses a minute) stay below the thresholds. A provider's report plus the trace covers them.
- A host taken over by an attacker can lie. The agent's data is evidence about containers, not about its own host.
- Traffic between two containers on the same bridge is not tracked by the kernel, so a scan of a neighbour is not seen here. The bridge's port isolation is the answer to that, not this module.
- A container can claim a neighbour's address. The address then counts for the container that has it in its settings, otherwise for nobody, and the agent reports the conflict.
- Memory of the agent is bounded: 20,000 destinations per container and minute, 60,000 in all. Beyond that connections are counted, but their addresses are not kept.
- Loading the kernel's module for connection events is the one trace on a host: it appears in `lsmod` until the next restart. No setting changes.
- LXD hosts: the same sources exist, so watching works; measures do not (read only, D18).
