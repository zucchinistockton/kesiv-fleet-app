"""Runs against a real PostgreSQL. The app connects as ``fleet_app``, so grants are tested too.

TEST_DATABASE_URL is a superuser login (CI service container or a local throwaway cluster).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from argon2 import PasswordHasher
from pyrage import x25519
from sqlalchemy.engine import make_url

from app.core import security, totp
from app.core.config import Settings
from app.core.deps import Resources
from app.main import create_api, open_resources, wrap

ADMIN = make_url(
    os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://postgres:test@127.0.0.1/postgres")
)
DB = f"fleet_test_{os.getpid()}"
EMAIL, PASSWORD = "owner@example.com", "correct horse battery"


def dsn(database: str) -> str:
    return ADMIN.set(drivername="postgresql", database=database).render_as_string(False)


@pytest.fixture(scope="session", autouse=True)
def quick_hashes() -> None:
    """Same algorithm with a low cost factor: every test signs in, none tests hashing speed."""
    security._hasher = PasswordHasher(time_cost=1, memory_cost=64, parallelism=1)


@pytest.fixture(scope="session")
async def database() -> AsyncIterator[str]:
    admin = await asyncpg.connect(dsn("postgres"))
    # Several test processes may start at once; the lock keeps role creation from colliding.
    await admin.execute("SELECT pg_advisory_lock(4242)")
    roles = (("fleet_owner", "NOLOGIN"), ("fleet_app", "LOGIN"), ("fleet_agent", "LOGIN"))
    for role, options in roles:
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
            await admin.execute(f"CREATE ROLE {role} {options}")
    for role in ("fleet_app", "fleet_agent"):
        await admin.execute(f"ALTER ROLE {role} PASSWORD 'test'")
    await admin.execute("SELECT pg_advisory_unlock(4242)")
    await admin.execute(f"CREATE DATABASE {DB} OWNER fleet_owner")
    url = ADMIN.set(database=DB).render_as_string(False)
    subprocess.run(  # noqa: ASYNC221 - one-off setup before any test runs
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        cwd=Path(__file__).parent.parent,
        env={**os.environ, "FLEET_MIGRATE_DATABASE_URL": url},
    )
    yield DB
    await admin.execute(f"DROP DATABASE {DB} WITH (FORCE)")
    await admin.close()


@pytest.fixture(scope="session")
async def root(database: str) -> AsyncIterator[asyncpg.Connection]:
    """Superuser connection, to look behind the app's back."""
    conn = await asyncpg.connect(dsn(database))
    yield conn
    await conn.close()


@pytest.fixture(scope="session")
def settings(database: str, tmp_path_factory: pytest.TempPathFactory) -> Settings:
    folder = tmp_path_factory.mktemp("app")
    (folder / "vault_identity").write_text(str(x25519.Identity.generate()) + "\n")
    (folder / "dist/assets").mkdir(parents=True)
    (folder / "dist/index.html").write_text("<!doctype html><title>console</title>")
    (folder / "dist/assets/app-1.js").write_text("// built")
    (folder / "secret.txt").write_text("outside the web root")
    (folder / "kesiv-agent").write_bytes(b"the program")
    url = ADMIN.set(database=database, username="fleet_app", password="test")
    return Settings(
        database_url=url.render_as_string(False),
        agent_database_url=url.set(username="fleet_agent").render_as_string(False),
        agent_address="fleet.example:18443",
        agent_binary=folder / "kesiv-agent",
        vault_identity_file=folder / "vault_identity",
        static_dir=folder / "dist",
    )


@pytest.fixture
async def res(settings: Settings, root: asyncpg.Connection) -> AsyncIterator[Resources]:
    """App resources over empty tables. Telegram and the ECB answer from ``Remote``."""
    tables = await root.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename<>'alembic_version'"
    )
    names = ", ".join(t["tablename"] for t in tables)
    # The append-only trigger also stops TRUNCATE; only a superuser can step around it.
    await root.execute(
        f"SET session_replication_role = replica; TRUNCATE {names} CASCADE; "
        "SET session_replication_role = origin"
    )
    async with open_resources(settings) as r:
        yield r


class Remote:
    """Stand-in for the outside world; records what the app sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.telegram_down = False
        self.ecb = "<Cube time='2026-12-24'>" + "".join(
            f"<Cube currency='{c}' rate='{r}'/>"
            for c, r in {
                "USD": "1.08", "CNY": "7.56", "JPY": "162", "GBP": "0.85", "HKD": "8.4",
                "SGD": "1.45", "KRW": "1500", "CHF": "0.95", "AUD": "1.65", "CAD": "1.5",
            }.items()
        ) + "</Cube>"  # fmt: skip

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.ecb.europa.eu":
            return httpx.Response(200, text=self.ecb)
        assert request.url.host == "api.telegram.org"
        if self.telegram_down:
            raise httpx.ConnectError("down", request=request)
        if request.url.path.endswith("/sendMessage"):
            import json

            self.sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})


@pytest.fixture
async def remote(res: Resources) -> AsyncIterator[Remote]:
    fake = Remote()
    real, res.http = res.http, httpx.AsyncClient(transport=httpx.MockTransport(fake))
    yield fake
    await res.http.aclose()
    res.http = real


@pytest.fixture
async def http(res: Resources) -> AsyncIterator[httpx.AsyncClient]:
    """A browser that is not signed in."""
    api = create_api(res.settings)
    api.state.res = res
    transport = httpx.ASGITransport(wrap(api, res.settings), raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://localhost/api/v1",
        headers={"X-Requested-With": "fetch"},
    ) as c:
        yield c


@pytest.fixture
def code_now(root: asyncpg.Connection) -> Callable[[str], object]:
    async def make(secret: str) -> str:
        """A valid code, also right after another one was used."""
        await root.execute("UPDATE users SET totp_last_step = NULL")
        return totp.code_at(secret, int(time.time()) // totp.STEP_S)

    return make


class Account:
    totp_secret: str
    recovery_codes: list[str]
    recovery_key: str


async def run_setup(res: Resources, http: httpx.AsyncClient, *, reset: bool = False) -> Account:
    import contextlib
    import io

    from app.cli import setup_link

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert await setup_link(res, reset) == 0
    token = out.getvalue().split("/setup#")[1].split()[0]
    begin = (await http.post("/setup/begin", json={"token": token})).json()
    done = await http.post(
        "/setup/finish",
        json={
            "token": token,
            "email": EMAIL,
            "password": PASSWORD,
            "code": totp.code_at(begin["totp_secret"], int(time.time()) // totp.STEP_S),
            "timezone": "Asia/Shanghai",
        },
    )
    assert done.status_code == 200, done.text
    a = Account()
    a.totp_secret = begin["totp_secret"]
    a.recovery_codes, a.recovery_key = done.json()["recovery_codes"], done.json()["recovery_key"]
    return a


@pytest.fixture
async def account(res: Resources, http: httpx.AsyncClient) -> Account:
    """Runs first-time setup; ``http`` is signed in afterwards."""
    return await run_setup(res, http)


@pytest.fixture
def owner(account: Account, http: httpx.AsyncClient) -> httpx.AsyncClient:
    return http


@pytest.fixture(scope="session")
def example_yaml() -> Iterator[str]:
    yield (Path(__file__).parents[2] / "fleet/fleet.example.yaml").read_text(encoding="utf-8")
