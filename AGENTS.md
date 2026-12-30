# AGENTS.md: rules for anyone (human or AI) working on kesiv-fleet

Read `README.md`, then `docs/`. Questions of product and policy are decided by the owner; do not guess them in code.

**This repository is public.** No real server name, address, port, customer, e-mail or credential in code, tests, commits, issues or pull requests.

## Security invariants (reject any change that breaks one)
1. **No plaintext secrets anywhere:** not in git, logs, chat transcripts, the Incus config (`user.*` keys), the database, or generated reports. Store secrets in the vault and pass them by reference. UIs show masked values; revealing one is an audited action.
2. **Nodes are hostile territory.** Assume any host can be compromised. A node agent holds only its own short-lived credentials, opens an **outbound** mTLS connection to the controller and never exposes the Incus API. One compromised node must not be able to act on another node or tenant.
3. **Tenant isolation:** every query on customer or seller data filters by tenant/seller ID in the repository layer, plus PostgreSQL RLS. Tests include a cross-tenant attempt.
4. **Money:** `Decimal` / integer minor units, with the currency stored next to the amount. Payment notifies are hints: verify on-chain or by gateway re-query, then row lock, state machine and outbox. Prices come from the server only.
5. **Audit everything that changes state:** container lifecycle, ports, plans, payments, payouts, credential reveals. Record who, what, before, after, when and IP.
6. **No unpinned remote code:** no `curl | bash` from moving branches on hosts or in containers. Vendor scripts or pin them to a commit SHA with a checksum. Pin every GitHub Action to a full SHA.
7. **No mainland-China hosting** of the controller, data or keys. No runtime third-party CDN assets in the UI.
8. **No anti-detection features.** The platform doesn't build fingerprint spoofing or "risk-control bypass" for third-party services (including Claude/Anthropic sign-in). Customers must follow upstream terms.

## Stack
- Controller: Python 3.12 FastAPI modular monolith, PostgreSQL 16+ (RLS), Redis; Alembic migrations.
- Node agent: **Go**, one static binary, ≤ 20 MB RSS, talks to the local Incus unix socket.
- Frontends: Vue 3 + Vite. Customer/seller app is mobile-first (Vant 4, 375 px first, touch targets ≥ 44 px). Admin is desktop (Element Plus). English is the source locale and zh-CN ships in the same PR.
- Virtualization: **Incus 7.0 LTS** (Zabbly packages) or the distribution's security-maintained Incus; system containers by default.

## Workflow
- Branches `feat/…`, `fix/…`, `sec/…`, `docs/…`; conventional commits; a PR with green CI for every change. Add decisions to `docs/03-architecture.md` §Decisions.
- Low-resource dev boxes (2 vCPU / 2 GB): the full test suite runs in CI; locally, run only what you touched.
- Commit no real fleet data. `fleet/fleet.yaml` is git-ignored; use `fleet/fleet.example.yaml` for tests.
