"""Credentials, audit immutability, scheduled jobs and settings."""

from __future__ import annotations

import datetime as dt
import logging

import asyncpg
import pyrage
import pytest
from pyrage import x25519
from sqlalchemy import select

from app import jobs
from app.cli import vault_check
from app.core.vault import Vault, VaultError
from app.models import Secret, SecretVersion
from app.modules.secrets import adopt, load_recovery, ref
from tests.conftest import dsn, run_setup
from tests.test_registry import contract, get, make_server

VALUE = "Tr0ub4dor&3-unique-marker"
TOKEN = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345678"


async def add_secret(http, server_id: str, value: str = VALUE) -> str:
    body = {"label": "root password", "kind": "password", "value": value}
    r = await http.post(f"/servers/{server_id}/secrets", json=body)
    assert r.status_code == 201, r.text
    assert value not in r.text
    return r.json()["id"]


async def everything(root: asyncpg.Connection) -> str:
    """All rows of all tables as text: what a stolen database dump would show."""
    names = await root.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")
    out = []
    for n in names:
        table = n["tablename"]
        out += [r[0] for r in await root.fetch(f'SELECT t::text FROM "{table}" t')]  # noqa: S608
    return "\n".join(out)


async def test_a_database_dump_holds_no_secret(res, owner, account, root):
    sid = await make_server(owner)
    await add_secret(owner, sid)
    dump = await everything(root)
    assert "la-1" in dump  # the dump does show ordinary data
    for hidden in (VALUE, account.totp_secret, account.recovery_key, *account.recovery_codes):
        assert hidden not in dump
        assert hidden.encode().hex() not in dump  # bytea columns print as hex
    for token in dict(owner.cookies).values():
        assert token not in dump


async def test_reveal_needs_a_recent_code_and_leaves_a_trace(res, owner, account, code_now, root):
    sid = await make_server(owner)
    secret = await add_secret(owner, sid)
    await root.execute("UPDATE sessions SET stepup_until = now() - interval '1 second'")
    r = await owner.post(f"/secrets/{secret}/reveal", json={})
    assert r.json()["error"]["code"] == "step_up_required"
    bad = await owner.post("/auth/step-up", json={"code": "000000"})
    assert bad.json()["error"]["code"] == "code_wrong"
    code = await code_now(account.totp_secret)
    assert (await owner.post("/auth/step-up", json={"code": code})).status_code == 200
    r = await owner.post(f"/secrets/{secret}/reveal", json={"purpose": "copy"})
    assert r.json() == {"value": VALUE}
    s = await get(owner, sid)
    assert VALUE not in str(s)
    top = s["audit"][0]
    assert top["action"] == "secret.revealed" and top["after"] == {"purpose": "copy"}
    assert top["actor"] == "owner@example.com" and top["target_label"] == "la-1 / root password"


async def test_reveal_is_audited_even_if_the_vault_fails(res, owner, root):
    secret = await add_secret(owner, await make_server(owner))
    await root.execute("UPDATE secret_versions SET ciphertext = 'damaged'")
    r = await owner.post(f"/secrets/{secret}/reveal", json={})
    assert r.json()["error"]["code"] == "vault_failed"
    assert await root.fetchval("SELECT count(*) FROM audit_log WHERE action='secret.revealed'") == 1
    assert await vault_check(res) == 1


async def test_reveals_are_rate_limited(res, owner, monkeypatch):
    monkeypatch.setattr("app.modules.secrets.REVEALS_PER_HOUR", 2)
    secret = await add_secret(owner, await make_server(owner))
    url = f"/secrets/{secret}/reveal"
    assert [(await owner.post(url, json={})).status_code for _ in range(3)] == [200, 200, 429]


async def test_rotation_keeps_the_old_value_encrypted(res, owner, root):
    secret = await add_secret(owner, await make_server(owner))
    r = await owner.post(f"/secrets/{secret}/rotate", json={"value": "new-value"})
    assert r.json()["version"] == 2
    assert (await owner.post(f"/secrets/{secret}/reveal", json={})).json()["value"] == "new-value"
    rows = await root.fetch("SELECT version, burned_at FROM secret_versions ORDER BY version")
    assert [(x["version"], x["burned_at"] is not None) for x in rows] == [(1, True), (2, False)]


async def test_reset_reseals_everything_to_the_new_recovery_key(res, http, account, root):
    secret = await add_secret(http, await make_server(http))
    await http.post(f"/secrets/{secret}/rotate", json={"value": "second"})
    fresh = await run_setup(res, http, reset=True)
    blobs = [r[0] for r in await root.fetch("SELECT ciphertext FROM secret_versions")]
    new, old = (x25519.Identity.from_str(a.recovery_key) for a in (fresh, account))
    assert len(blobs) == 2
    for blob in blobs:
        assert pyrage.decrypt(blob, [new])
        with pytest.raises(pyrage.DecryptError):
            pyrage.decrypt(blob, [old])
    assert (await http.post(f"/secrets/{secret}/reveal", json={})).json()["value"] == "second"


async def test_swapped_recovery_recipient_is_noticed(res, account, root):
    _, attacker = res.vault.new_recovery_key()
    await root.execute(
        "UPDATE settings SET value = jsonb_set(value, '{recipient}', to_jsonb($1::text)) "
        "WHERE key = 'recovery'",
        attacker,
    )
    async with res.db() as db:
        with pytest.raises(VaultError):
            await load_recovery(db, res.vault)


async def test_audit_log_cannot_be_rewritten(res, owner, root, database):
    app = await asyncpg.connect(dsn(database).replace("postgres:", "fleet_app:", 1))
    try:
        for sql in ("UPDATE audit_log SET actor='x'", "DELETE FROM audit_log",
                    "TRUNCATE audit_log", "DELETE FROM contract_events",
                    "ALTER TABLE audit_log DISABLE TRIGGER ALL"):  # fmt: skip
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await app.execute(sql)
    finally:
        await app.close()
    for sql in ("UPDATE audit_log SET actor='x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await root.execute(sql)


async def test_audit_search_and_paging(res, owner):
    for n in range(5):
        await owner.post("/providers", json={"name": f"p{n}"})
    rows = (await owner.get("/audit", params={"limit": 2, "q": "PROVIDER.created"})).json()
    assert [r["target_label"] for r in rows] == ["p4", "p3"]
    more = {"limit": 9, "q": "provider", "before_id": rows[-1]["id"]}
    assert len((await owner.get("/audit", params=more)).json()) == 3
    assert (await owner.get("/audit", params={"q": "100%"})).json() == []


# ---------------------------------------------------------------- Telegram and jobs
async def connect_telegram(http) -> None:
    assert (await http.put("/settings/telegram-token", json={"token": TOKEN})).status_code == 204
    p = (await http.get("/settings")).json()["prefs"]
    p |= {"telegram_chat_id": "42", "reminder_hour": 0, "language": "zh-CN"}
    assert (await http.put("/settings", json=p)).status_code == 204


async def test_bot_token_is_write_only(res, owner, remote, root):
    await connect_telegram(owner)
    s = await owner.get("/settings")
    assert s.json()["telegram_connected"] and TOKEN not in s.text
    ident = await root.fetchval("SELECT id FROM secrets")
    assert (await owner.post(f"/secrets/{ident}/reveal", json={})).status_code == 404
    assert (await owner.post("/settings/telegram-test")).status_code == 204
    assert remote.sent[0]["chat_id"] == "42"
    await owner.put("/settings/telegram-token", json={"token": None})
    assert not (await owner.get("/settings")).json()["telegram_connected"]


async def test_reminders_go_out_exactly_once(res, owner, remote):
    await connect_telegram(owner)
    start = dt.datetime(2026, 12, 24, 4, tzinfo=dt.UTC)  # noon in Shanghai
    due = dt.date(2027, 1, 7)
    await make_server(owner, "a<1>", contract=contract(due))
    await make_server(owner, "quiet", status="lost", contract=contract(due))
    sent = []
    for day in range(18):
        for hour in range(3):
            assert await jobs.run(res, start + dt.timedelta(days=day, hours=hour))
        sent.append(len(remote.sent))
    # 14, 3 and 1 day before, then daily once overdue
    assert sent == [1] * 11 + [2] * 2 + [3] * 2 + [4, 5, 6]
    assert "a&lt;1&gt;" in str(remote.sent[0]["text"]) and "quiet" not in str(remote.sent)
    assert "服务器续费提醒" in str(remote.sent[0]["text"])


async def test_failed_reminder_is_retried_without_leaking_the_token(res, owner, remote, caplog):
    await connect_telegram(owner)
    await make_server(owner, contract=contract(dt.date(2026, 12, 26)))
    now = dt.datetime(2026, 12, 24, 4, tzinfo=dt.UTC)
    remote.telegram_down = True
    with caplog.at_level(logging.DEBUG):
        assert not await jobs.run(res, now)
    assert "ConnectError" in caplog.text and TOKEN not in caplog.text
    remote.telegram_down = False
    assert await jobs.run(res, now)
    assert len(remote.sent) == 1


async def test_no_reminders_before_the_chosen_hour(res, owner, remote):
    await connect_telegram(owner)
    p = (await owner.get("/settings")).json()["prefs"] | {"reminder_hour": 9}
    await owner.put("/settings", json=p)
    await make_server(owner, contract=contract(dt.date(2026, 12, 26)))
    await jobs.run(res, dt.datetime(2026, 12, 24, 0, 30, tzinfo=dt.UTC))  # 08:30 in Shanghai
    assert remote.sent == []
    await jobs.run(res, dt.datetime(2026, 12, 24, 1, 0, tzinfo=dt.UTC))
    assert len(remote.sent) == 1


async def test_bad_settings_are_refused(res, owner):
    p = (await owner.get("/settings")).json()["prefs"]
    for bad in ({"timezone": "Mars/Base"}, {"reminder_days": []}, {"reminder_hour": 24}):
        assert (await owner.put("/settings", json={**p, **bad})).status_code == 422


def test_models_match_the_migration(database):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from tests.conftest import ADMIN

    url = ADMIN.set(database=database).render_as_string(False)
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=Path(__file__).parent.parent,
        env={**os.environ, "FLEET_MIGRATE_DATABASE_URL": url},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr


async def test_backup_can_move_to_a_new_server(res, owner, account, root):
    """The promise of the recovery key: the old server is gone, only a backup and the key remain."""
    server = await make_server(owner)
    await add_secret(owner, server)
    moved = Vault(x25519.Identity.generate())
    async with res.db() as db:
        with pytest.raises(VaultError):  # another server's database is refused as it is
            await load_recovery(db, moved)
        for typo in ("", "AGE-SECRET-KEY-1"):
            with pytest.raises(VaultError, match="not an age secret key"):
                await adopt(db, moved, typo)
        with pytest.raises(VaultError, match="does not belong"):
            await adopt(db, moved, moved.new_recovery_key()[0])
        assert await adopt(db, moved, account.recovery_key + "\n") >= 1
        await load_recovery(db, moved)
        mine = select(SecretVersion).join(Secret).where(Secret.server_id == server)
        v = (await db.scalars(mine)).one()
        assert moved.open(ref(v.secret_id, v.version), v.ciphertext) == VALUE
        with pytest.raises(VaultError):  # and the lost server's key opens nothing any more
            res.vault.open(ref(v.secret_id, v.version), v.ciphertext)
        await db.rollback()


async def test_dashboard_says_when_reminders_or_backups_stopped(res, owner, remote, root):
    async def codes() -> list[str]:
        return [p["code"] for p in (await owner.get("/dashboard")).json()["problems"]]

    await root.execute("DELETE FROM settings WHERE key IN ('jobs_ok', 'backup_ok')")
    assert await codes() == ["reminders_off", "jobs_stale", "backup_stale", "offsite_off"]
    await connect_telegram(owner)
    await make_server(owner, contract=contract(dt.datetime.now(dt.UTC).date()))
    remote.telegram_down = True
    assert not await jobs.run(res)
    # A failed reminder is not a success.
    assert await codes() == ["jobs_stale", "backup_stale", "offsite_off"]
    remote.telegram_down = False
    assert await jobs.run(res)
    # Written by deploy/backup.sh and deploy/offsite.sh, exactly like this.
    for key in ("backup_ok", "offsite_ok"):
        await root.execute(
            "INSERT INTO settings (key, value) VALUES ($1, jsonb_build_object('at', now()))", key
        )
    assert await codes() == []
    await root.execute(
        "UPDATE settings SET value = jsonb_build_object('at', now() - interval '4 hours') "
        "WHERE key IN ('jobs_ok', 'backup_ok')"
    )
    assert await codes() == ["jobs_stale"]  # a backup from four hours ago is fine
    await root.execute(
        "UPDATE settings SET value = jsonb_build_object('at', now() - interval '2 days') "
        "WHERE key = 'offsite_ok'"
    )
    assert await codes() == ["jobs_stale", "offsite_stale"]
