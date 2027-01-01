"""Commands for the server console: ``fleetctl <command>``.

setup-link [--reset]  print the link that creates (or resets) the owner sign-in
serve                 run the web app (used by systemd)
agents                run the listener for node agents (used by systemd, as another user)
tell-address          send the address of the console to the Telegram chat
cut-off               refuse the certificates of all node agents at once
jobs                  run the hourly jobs once
vault-check           try to open every stored credential; prints counts, never values
adopt                 after restoring a backup on a new server: re-seal its credentials to this
                      server; asks for your recovery key
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import getpass
import secrets as pysecrets
import sys

import uvicorn
from sqlalchemy import delete, func, select

from app import agents, jobs
from app.core.audit import Actor, audit
from app.core.config import get_settings
from app.core.deps import Resources
from app.core.security import now, sha256
from app.core.vault import VaultError
from app.main import configure_logging, open_resources
from app.models import SecretVersion, SetupToken, User
from app.modules import nodes, prefs, secrets, telegram
from app.modules.secrets import ref


async def setup_link(res: Resources, reset: bool) -> int:
    async with res.db() as db:
        exists = await db.scalar(select(func.count()).select_from(User))
        if exists and not reset:
            print("An owner already exists. To replace a lost password or authenticator, run:")
            print("  fleetctl setup-link --reset")
            return 1
        token = pysecrets.token_urlsafe(32)
        ttl = res.settings.setup_ttl_s
        await db.execute(delete(SetupToken))  # only the newest link works
        db.add(
            SetupToken(
                token_hash=sha256(token),
                expires_at=now() + dt.timedelta(seconds=ttl),
                is_reset=bool(exists),
            )
        )
        audit(db, Actor("server console"), "setup_link.created", after={"reset": bool(exists)})
        await db.commit()
    # After '#': browsers keep this part to themselves, so it reaches no server log.
    print(f"Open within {ttl // 60} minutes (works once):\n")
    print(f"  {res.settings.public_url}/setup#{token}\n")
    return 0


async def tell_address(res: Resources) -> int:
    async with res.db() as db:
        token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
        chat = (await prefs.load(db)).telegram_chat_id
    if not token or not chat:
        print("Telegram is not connected.")
        return 1
    await telegram.send(res.http, token, chat, f"Kesiv Fleet: {res.settings.public_url}")
    return 0


async def vault_check(res: Resources) -> int:
    good = bad = 0
    async with res.db() as db:
        for v in await db.scalars(select(SecretVersion)):
            try:
                res.vault.open(ref(v.secret_id, v.version), v.ciphertext)
                good += 1
            except VaultError:
                bad += 1
                print(f"cannot open secret {v.secret_id} version {v.version}")
    print(f"{good} credentials open, {bad} do not")
    return 1 if bad else 0


async def adopt(res: Resources, recovery_key: str) -> int:
    async with res.db() as db:
        try:
            count = await secrets.adopt(db, res.vault, recovery_key)
        except VaultError as exc:
            print(f"Nothing changed: {exc}.")
            return 1
        audit(db, Actor("server console"), "vault.adopted", after={"credential_versions": count})
        await db.commit()
    print(f"{count} credential versions now belong to this server. Next, replace the sign-in:")
    print("  fleetctl setup-link --reset")
    return 0


async def _run(args: argparse.Namespace) -> int:
    if args.command == "adopt":
        # From a pipe or typed without echo; never an argument, which other users could see.
        key = getpass.getpass("Recovery key: ") if sys.stdin.isatty() else sys.stdin.readline()
        async with open_resources(get_settings(), adopting=True) as res:
            return await adopt(res, key)
    async with open_resources(get_settings()) as res:
        if args.command == "setup-link":
            return await setup_link(res, args.reset)
        if args.command == "vault-check":
            return await vault_check(res)
        if args.command == "tell-address":
            return await tell_address(res)
        if args.command == "cut-off":
            async with res.db() as db:
                count = await nodes.cut_off(db, Actor("server console"))
            print(f"{count} agents are cut off. Containers keep running.")
            return 0
        return 0 if await jobs.run(res) else 1


def main() -> int:
    raw = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(prog="fleetctl", description=__doc__, formatter_class=raw)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup-link").add_argument("--reset", action="store_true")
    for name in ("serve", "agents", "jobs", "vault-check", "tell-address", "cut-off", "adopt"):
        commands.add_parser(name)
    args = parser.parse_args()
    s = get_settings()
    configure_logging(s.log_level)
    if args.command == "serve":
        uvicorn.run("app.main:create_app", factory=True, host=s.host, port=s.port,
                    log_config=None, server_header=False, proxy_headers=False)  # fmt: skip
        return 0
    if args.command == "agents":
        asyncio.run(agents.serve(s))
        return 0
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
