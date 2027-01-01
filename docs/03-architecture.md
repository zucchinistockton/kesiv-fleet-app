# 03 · Architecture (proposed)

## 1. Components
```
                      ┌──────────────────────── Controller (not on any node; not in mainland China) ───────────────────────┐
 Owner/Staff (PC) ──► │ admin SPA (Vue3+Element Plus)                                                                      │
 Customer/Seller ───► │ app SPA (Vue3+Vant, mobile-first)  ──►  API (FastAPI modular monolith)                             │
  (via Cloudflare)    │                                          ├─ fleet      (providers, accounts, servers, contracts)   │
                      │                                          ├─ nodes      (enrolment, mTLS, heartbeats, job queue)    │
                      │                                          ├─ compute    (plans, containers, ports, templates)       │
                      │                                          ├─ lifecycle  (scheduler: grace/freeze/destroy)           │
                      │                                          ├─ traffic    (counters, quotas, actions)                 │
                      │                                          ├─ proxycfg   (inbounds, links, subscriptions)            │
                      │                                          ├─ cloudflare (DNS, Origin Rules)                         │
                      │                                          ├─ billing    (orders, invoices, BEpusdt, ledger)         │
                      │                                          ├─ market     (sellers, commission, escrow, payouts)      │
                      │                                          ├─ support    (tickets, abuse)                            │
                      │                                          └─ audit, notify (Telegram/email), secrets (vault client) │
                      │ PostgreSQL (RLS) · Redis (queues, rate limits) · Vault · BEpusdt (separate container) · Worker(s)  │
                      └───────────────▲────────────────────────────────────────────────────────────────────────────────────┘
                                      │ outbound HTTPS with mTLS (agent dials in; controller never dials nodes)
         ┌────────────────────────────┴───────────┐     ┌──────────────────────────────┐
         │ Node (VPS): kesiv-agent (Go) → Incus    │ ... │ Node of a seller (P3)         │
         │ unix socket; nftables; containers       │     │ same agent, seller-scoped cert│
         └─────────────────────────────────────────┘     └──────────────────────────────┘
```

## 2. Node agent protocol
- **Enrolment:**
  1. The admin (or seller) creates a node.
  2. The controller issues a one-time token (TTL 30 min).
  3. The console prints one command: fetch the agent from the listener, check its SHA-256, run `kesiv-agent install <address> <token>`. The token also carries the fingerprint of the controller's authority, so the agent talks to no other machine.
  4. The agent generates a key pair locally and sends a CSR.
  5. The controller signs a client cert (`CN=node:<uuid>`, 30-day validity, auto-renew over the same channel).
- **Channel:** HTTPS requests over TLS 1.3 to a separate listener that knows only `/agent/v1/*` (ADR-018, ADR-021). The certificate authenticates the node; everything a report says is stored under that node's server only.
- **Job model:**
  - The controller writes `jobs(node_id, op, args, state)`; the agent pulls or receives jobs.
  - Each op is idempotent (`create_container` with a known name + config hash is a no-op on retry).
  - Results go back with the Incus operation ID.
- **Whitelisted ops** (NOD-03): `host.facts`, `host.bootstrap`, `ct.create`, `ct.start|stop|restart|freeze|unfreeze|delete`, `ct.set_limits`, `ct.port_add|port_del`, `ct.snapshot|restore`, `ct.exec_template(step)` (named, versioned template steps only), `ct.reset_credentials`, `ct.console` (PTY stream, audited), `metrics.push`, `traffic.push`, `trace.lookup`, `ct.contain` (block mail, slow down, isolate; `10-abuse-monitoring.md`).
- **Offline safety:** the agent never destroys or freezes on its own. Lifecycle decisions come from the controller with a fresh timestamp (≤ 10 min old), so a cut-off agent keeps customers running.
- **Least privilege on the host:** the agent runs as root (it needs Incus), but it has no shell op. Its config is root-only and its binary is signature-checked on update.

## 3. Port allocation
- **Per host IP:**
  - **Reserved:** 1–1024 except CF ports in use, plus the host SSH port and agent-internal ports.
  - **SSH pool:** e.g. 20000–20999 (one per container, random within the pool, not sequential: predictable SSH ports were brute-forced in 2026-12).
  - **Block pool:** e.g. 30000–59999 in blocks of the plan size (e.g. 20). TCP and UDP share the same numbers for simplicity (REALITY on TCP N, HY2 on UDP N).
  - **CF ports:** 443, 2053, 2083, 2087, 2096 and 8443 each assignable to at most one container per IP.
- Allocation happens in one DB transaction (`SELECT … FOR UPDATE` on the host's pool row). On destroy, ports go to a 24 h quarantine before reuse, so stale customer clients don't hit a new tenant.
- **Implementation on the node:**
  - IPv4: one Incus `proxy` device per port or range with `nat=true` (a static `ipv4.address` on the NIC is required).
  - IPv6: proxy mode, or routed addresses where available.
  - With `nat=true`, kernel DNAT means no listener is visible (`ss` shows nothing). Debug with `incus config device show` / `nft list ruleset`.
- **Docker on the same host breaks Incus bridges:** Docker sets iptables FORWARD DROP. Host bootstrap must either not install Docker on Incus hosts, or add `DOCKER-USER` accepts for the Incus bridge.

## 4. Cloudflare integration
- Token scopes: DNS edit + Origin Rules edit on chosen zones only. Store the token in the vault.
- For a container that wants a CF hostname:
  1. Create a proxied A/AAAA record `<slug>.<zone>` pointing at the host IP.
  2. Create an Origin Rule `http.host eq "<slug>.<zone>" → destination port <container port>`. That makes the scarce CF ports unnecessary, but the free plan has a limited rule count (re-check current limits).
  3. The container serves a valid cert for the hostname (ACME DNS-01 through a scoped token, or a CF Origin CA cert issued by the platform).
- Delete records and rules on destroy (no orphaned records).

## 5. Traffic accounting
- **Source of truth:** nftables counters per container veth on the host (agent-managed table `inet kesiv_traffic`), sampled every 60 s, deltas pushed every 5 min. Fallback: Incus instance state counters.
- **Counter resets** (reboots, container restarts): the agent sends monotonic deltas plus a boot ID, and the controller sums the deltas.
- **Enforcement:**
  - throttle: Incus `limits.egress` / `limits.ingress` on the NIC;
  - suspend: stop the container;
  - all applied by controller jobs.

## 6. Lifecycle engine
- The scheduler runs every minute and selects containers whose next transition time ≤ now, then issues jobs.
- The state machine and defaults match `vps-lxc-skill` (grace 3 d, freeze 7 d, auto-destroy).
- An optional final snapshot is exported to object storage and kept N days before the delete.
- Every transition writes the audit row + notification in the same DB transaction as an outbox entry.

## 7. Payments and ledger
- **BEpusdt** runs as a separate container on the controller host.
  - The notify is a hint → re-query → lock order → state machine → `UNIQUE(chain, tx_hash)`.
  - Amounts: integer minor units of the token; quotes are fixed for 15 min.
- **Double-entry ledger accounts:**
  - `customer_balance:<id>`
  - `platform_revenue`
  - `platform_fees`
  - `seller_pending:<id>`
  - `seller_available:<id>`
  - `payouts_in_flight`
  - `refunds`
- **Example (seller plan $10, fee 15%):**
  - Customer pays $10, so `customer_balance` +10.
  - The order is fulfilled, so `customer_balance` −10, `platform_fees` +1.50 and `seller_pending` +8.50.
  - After the hold, `seller_pending` −8.50 and `seller_available` +8.50.
- **Payout:**
  - An admin approves it, and above a threshold a second person approves too.
  - The treasury wallet sends with whitelist + per-tx/daily limits.

## 8. Migration paths
- **Incus → Incus:** `incus export` / `incus import`, or `incus copy` between remotes over the agent tunnel. Re-allocate ports if the IP changes, update CF records and notify the customer.
- **LXD 5.21 → Incus**:
  1. `lxc export <c> --instance-only`.
  2. Read the config from `backup/index.yaml`.
  3. `incus create <c> --empty`.
  4. Apply config keys (drop `volatile.*` except `hwaddr`), the NIC `ipv4.address` and proxy devices (rewrite `listen` IPs).
  5. Untar `backup/container/rootfs` into the dir pool with `--numeric-owner`. The export is unshifted (`idmap: []`), and Incus shifts it on first start.
  6. Run scripts as files with `< /dev/null`: `incus create` reads YAML from stdin.
- **Host-level services** don't move with containers: lifecycle timers, honeypots, nft drop-sets and certificates. The platform owns these, so moving a host means re-enrolling.
- **Same-IP reinstall round trip**: move out → reinstall → re-enrol (NOD-09) → move back.
  - Every cutover is gated on the MIG-06 verification report.
  - Counters are merged by delta (MIG-05), and the rollback copy stays stopped for 7 days (MIG-07).
  - The agent never pipes into the `incus` CLI. It uses the REST API on the unix socket, because the CLI reads stdin.

## 9. Deployment
- Controller on one small VPS to start (2 vCPU / 4 GB), outside mainland China, behind Cloudflare. It doesn't run on a node that hosts customer containers.
- Docker Compose: `api`, `worker`, `scheduler`, `web`, `admin`, `postgres`, `redis`, `bepusdt`, `vault`.
- Nightly encrypted backups off-site (MIG-03). A warm standby is a later phase.

## 10. Decisions (ADR log)
| # | Decision | Status |
|---|---|---|
| ADR-001 | Incus as the only virtualization layer; LXD hosts migrate | proposed |
| ADR-002 | Outbound-only mTLS agent in Go; no Incus API exposure; whitelisted ops | proposed |
| ADR-003 | Controller stack: FastAPI/PG/Redis/Vue | proposed |
| ADR-004 | Secrets in a vault; DB holds references | proposed |
| ADR-005 | IPv4 port forwarding with Incus proxy `nat=true`; random SSH ports | proposed |
| ADR-006 | USDT through self-hosted BEpusdt; double-entry ledger; seller escrow | proposed |
| ADR-007 | Build own; OneClickVirt evaluated in a 2-day spike as a possible provisioning engine | proposed |
| ADR-008 | P0 without Redis: sessions, rate limits and reminder claims live in PostgreSQL. One owner on a 2 GB host does not need a second data store; revisit with the P1 worker | accepted for P0 |
| ADR-009 | P0 without row-level security: there is no tenant data yet. `servers.owner_scope` exists; RLS comes with the first customer data (P2) | accepted for P0 |
| ADR-010 | Two database roles: `fleet_owner` owns the schema and cannot log in; `fleet_app` runs the app, cannot alter tables, and can only add to `audit_log` and `contract_events`. Local socket and peer login, so no database password exists | accepted |
| ADR-011 | Vault = age in PostgreSQL (D5 ★). Every value is encrypted to the server key and to an offline recovery key that only the owner has, and names the row it belongs to. systemd hands the server key to the process (`LoadCredential`) | accepted |
| ADR-012 | P0 runs natively in one unprivileged LXD container instead of Docker Compose: about 150 MB instead of several images, and Docker on an LXD host blocks the bridge's forwarding | accepted for P0 |
| ADR-013 | The console listens on loopback only, reached through an SSH tunnel, until a domain, Cloudflare and an IP allow-list are in place | accepted for P0 |
| ADR-014 | The first controller shares a VPS with one container, against D4 ★. Moving is a restore with the recovery key (`08-operations.md`) | needs the owner's decision |
| ADR-015 | The controller runs in its own Incus container for development and personal use, against D4 ★. Own server before the first customer | accepted by the owner |
| ADR-016 | One runtime interface in the agent; Incus changes, LXD reads, Podman later | proposed |
| ADR-017 | Observe before managing; one authority per container | proposed |
| ADR-018 | The agent endpoint is a separate process and port with mTLS and an address list; the console stays on loopback | proposed |
| ADR-019 | Incudal and OneClickVirt are references only; no two-day trial for the MVP (changes ADR-007) | proposed |
| ADR-020 | Abuse is detected on the host from connection tracking events and cgroup files, without firewall rules and without looking into containers; the connection log stays on the node | proposed |
| ADR-021 | The agent sends plain HTTPS requests over mTLS (TLS 1.3) instead of holding a WebSocket: one report a minute, jobs later by long poll. Nothing to keep alive, every request is authorised against the database, so a revoked certificate fails at the next request. The listener has no vault key and few database rights; the console process signs certificates | accepted with #12 |
| ADR-022 | Until the owner has a name of their own, a Cloudflare quick tunnel can give the console a random https address (`fleetctl address open`). An exception to ADR-013 for trying out; off by default | accepted |
| ADR-023 | The console gets a name of its own through a Cloudflare tunnel with local configuration: no open port, and the Cloudflare account cannot point the tunnel elsewhere. Replaces ADR-013; no list of allowed addresses, because the owner's address changes: password, authenticator and the limit on attempts protect the sign-in | accepted |
| ADR-024 | Changing a container needs two consents: root on its server names it with `kesiv-agent manage`, and the console signs each order with the key of the agents' authority after a second factor. The agent accepts a fixed list of actions, each order once, for its own node, for at most an hour; there is no way to run a command. The listener only passes orders on: it can neither write nor change one. A deletion stops the container, waits 24 hours, can be undone, and is limited to three an hour on both sides | accepted |
