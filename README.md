# Kesiv Fleet

A console for people who rent many small servers and run Incus or LXD containers on them: one list of servers, contracts, end dates and credentials, what really runs on each server, and signs of abuse.

**State:** early, for personal use. The console and the agent work. The agent reads; it changes only containers that you name on their server.

## What it does
- Servers, providers, contracts, costs, renewals and reminders by Telegram.
- Containers with an end time, days of grace and the difference between the record and the server.
- A vault for credentials: encrypted to the server's key and to a recovery key that only the owner has.
- An agent that reads Incus or LXD on each server: use of CPU, memory, disk and traffic, addresses, ports. It dials out over mutual TLS and opens no port.
- For containers on Incus that you allow: start, stop, restart, forward ports one by one or many at once, change CPU and memory, add an SSH key, delete after a day of waiting.
- Rules that turn connection counts into cases: port scans, mail, floods, use of CPU and traffic. It alerts; it does not act by itself.
- English and Chinese.

## Code
| Path | What |
|---|---|
| `backend/` | API, vault, rules and scheduled jobs (Python, FastAPI, PostgreSQL) |
| `frontend/admin/` | Console (Vue, Element Plus) |
| `agent/` | `kesiv-agent` (Go, standard library only) |
| `deploy/` | Release build, installer, systemd units, backup and restore |
| `fleet/fleet.example.yaml` | Format of a server list for the import |

Documents: [architecture](docs/03-architecture.md), [data model](docs/04-data-model.md), [operations](docs/08-operations.md), [abuse monitoring](docs/10-abuse-monitoring.md), [glossary](docs/glossary.md). Requirement and issue numbers in them point to the owner's internal tracker.

## Tests
They need a PostgreSQL login that may create databases (`TEST_DATABASE_URL`):

```
cd backend && pip install --require-hashes -r requirements-dev.lock && python -m pytest
cd frontend/admin && pnpm install --frozen-lockfile && pnpm lint && pnpm typecheck && pnpm test
cd agent && go vet ./... && go test ./...
```

**This repository is public.** No real server, address, customer or credential belongs in code, tests, issues or pull requests; use `203.0.113.0/24`, `198.51.100.0/24` and `example.com`.
