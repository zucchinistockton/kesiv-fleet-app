"""Credentials attached to a server, a provider account or a setting.

Lists show labels and dates only. Reading a value needs a recent authenticator code, is rate
limited, and writes its audit row *before* the value is decrypted.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import Actor, audit
from app.core.deps import DB, MeStepUp, Res
from app.core.errors import Conflict, NotFound
from app.core.ratelimit import enforce
from app.core.security import now
from app.core.vault import Vault, VaultError
from app.models import ProviderAccount, Secret, SecretVersion, Server
from app.modules import prefs
from app.schemas import SecretIn, SecretReveal, SecretRotate

router = APIRouter(tags=["secrets"])
REVEALS_PER_HOUR = 60


def ref(secret_id: uuid.UUID, version: int) -> str:
    return f"secret:{secret_id}:{version}"


def summary(s: Secret, v: SecretVersion) -> dict[str, Any]:
    return {
        "id": s.id,
        "label": s.label,
        "kind": s.kind,
        "version": v.version,
        "changed_at": v.created_at,
    }


def active(*where: Any) -> Any:
    return (
        select(Secret, SecretVersion)
        .join(SecretVersion, SecretVersion.secret_id == Secret.id)
        .where(SecretVersion.burned_at.is_(None), *where)
        .order_by(Secret.created_at)
    )


async def listing(db: AsyncSession, *where: Any) -> list[dict[str, Any]]:
    return [summary(s, v) for s, v in (await db.execute(active(*where))).all()]


def create(
    db: AsyncSession, vault: Vault, value: str, **fields: Any
) -> tuple[Secret, SecretVersion]:
    secret = Secret(id=uuid.uuid4(), **fields)
    version = SecretVersion(
        secret_id=secret.id, version=1, ciphertext=vault.seal(ref(secret.id, 1), value)
    )
    db.add(secret)
    return secret, version


async def _target(db: AsyncSession, s: Secret) -> tuple[str, uuid.UUID, str]:
    """Audit against the server or account, so its history shows who read which credential."""
    if s.server_id:
        row = await db.get_one(Server, s.server_id)
        return "server", row.id, f"{row.alias} / {s.label}"
    if s.account_id:
        account = await db.get_one(ProviderAccount, s.account_id)
        return "account", account.id, f"{account.login} / {s.label}"
    return "secret", s.id, s.label


async def _add(
    db: AsyncSession, vault: Vault, actor: Actor, body: SecretIn, **owner: uuid.UUID
) -> dict[str, Any]:
    secret, version = create(db, vault, body.value, label=body.label, kind=body.kind, **owner)
    await db.flush()
    db.add(version)
    await db.flush()
    audit(db, actor, "secret.created", target=await _target(db, secret), after={"kind": body.kind})
    await db.commit()
    await db.refresh(version)
    return summary(secret, version)


async def _load(db: AsyncSession, secret_id: uuid.UUID) -> tuple[Secret, SecretVersion]:
    # Settings secrets (the Telegram token) are write-only and have no reveal endpoint.
    row = (
        await db.execute(
            active(Secret.id == secret_id, Secret.setting_key.is_(None)).with_for_update()
        )
    ).first()
    if row is None:
        raise NotFound
    return row[0], row[1]


@router.post("/servers/{server_id}/secrets", status_code=201)
async def add_to_server(server_id: uuid.UUID, body: SecretIn, me: MeStepUp, db: DB, res: Res):
    if await db.get(Server, server_id) is None:
        raise NotFound
    return await _add(db, res.vault, me.actor, body, server_id=server_id)


@router.post("/accounts/{account_id}/secrets", status_code=201)
async def add_to_account(account_id: uuid.UUID, body: SecretIn, me: MeStepUp, db: DB, res: Res):
    if await db.get(ProviderAccount, account_id) is None:
        raise NotFound
    return await _add(db, res.vault, me.actor, body, account_id=account_id)


@router.post("/secrets/{secret_id}/reveal")
async def reveal(secret_id: uuid.UUID, body: SecretReveal, me: MeStepUp, db: DB, res: Res):
    await enforce(res.db, "reveal", str(me.user.id), REVEALS_PER_HOUR, 3600)
    secret, version = await _load(db, secret_id)
    ident, blob = ref(secret.id, version.version), version.ciphertext
    target = await _target(db, secret)
    audit(db, me.actor, "secret.revealed", target=target, after={"purpose": body.purpose})
    await db.commit()
    try:
        return {"value": res.vault.open(ident, blob)}
    except VaultError as exc:
        raise Conflict("The vault cannot open this credential", code="vault_failed") from exc


@router.post("/secrets/{secret_id}/rotate")
async def rotate(secret_id: uuid.UUID, body: SecretRotate, me: MeStepUp, db: DB, res: Res):
    """Store a new value; the old one is marked burned and kept encrypted."""
    secret, old = await _load(db, secret_id)
    old.burned_at = now()
    await db.flush()
    number = old.version + 1
    new = SecretVersion(
        secret_id=secret.id,
        version=number,
        ciphertext=res.vault.seal(ref(secret.id, number), body.value),
    )
    db.add(new)
    target = await _target(db, secret)
    audit(
        db,
        me.actor,
        "secret.rotated",
        target=target,
        before={"version": old.version},
        after={"version": number},
    )
    await db.commit()
    await db.refresh(new)
    return summary(secret, new)


@router.delete("/secrets/{secret_id}", status_code=204)
async def remove(secret_id: uuid.UUID, me: MeStepUp, db: DB) -> None:
    secret, version = await _load(db, secret_id)
    target = await _target(db, secret)
    audit(db, me.actor, "secret.deleted", target=target, before={"version": version.version})
    await db.delete(secret)
    await db.commit()


# ---------------------------------------------------------------- settings secrets
async def put_setting(db: AsyncSession, vault: Vault, key: str, value: str | None) -> None:
    """Replace (or clear) a write-only setting such as the Telegram bot token."""
    existing = await db.scalar(select(Secret).where(Secret.setting_key == key))
    if existing:
        await db.delete(existing)
        await db.flush()
    if value:
        _, version = create(db, vault, value, setting_key=key, label=key, kind="api_token")
        await db.flush()
        db.add(version)


async def get_setting(db: AsyncSession, vault: Vault, key: str) -> str | None:
    row = (await db.execute(active(Secret.setting_key == key))).first()
    return vault.open(ref(row[0].id, row[1].version), row[1].ciphertext) if row else None


# ---------------------------------------------------------------- recovery key
async def load_recovery(db: AsyncSession, vault: Vault) -> None:
    """Tell the vault which offline key to add. The MAC stops a swapped key in the database."""
    row = await prefs.read(db, "recovery")
    if row is None:
        return
    recipient = str(row["recipient"])
    if row.get("mac") != vault.mac("recovery-recipient", recipient):
        raise VaultError("the recovery recipient in the database was changed outside the app")
    vault.set_recovery(recipient)


async def replace_recovery_key(db: AsyncSession, vault: Vault) -> tuple[str, str]:
    """New offline key; every stored version is re-sealed so the key opens all of them.

    Returns ``(private, recipient)``. The caller commits, then calls ``vault.set_recovery``.
    """
    private, recipient = vault.new_recovery_key()
    await _reseal(db, reader=vault, vault=vault, recipient=recipient)
    return private, recipient


async def adopt(db: AsyncSession, vault: Vault, recovery_key: str) -> int:
    """Take over a backup written by a server that is gone: the owner's recovery key opens every
    credential, and this server's key seals it again. Returns how many. The caller commits."""
    reader, recipient = Vault.from_recovery_key(recovery_key)
    row = await prefs.read(db, "recovery")
    if row is None or row["recipient"] != recipient:
        raise VaultError("this key does not belong to this database")
    return await _reseal(db, reader=reader, vault=vault, recipient=recipient)


async def _reseal(db: AsyncSession, *, reader: Vault, vault: Vault, recipient: str) -> int:
    sealer = vault.with_recovery(recipient)
    mac = vault.mac("recovery-recipient", recipient)
    await prefs.write(db, "recovery", {"recipient": recipient, "mac": mac})
    versions = (await db.scalars(select(SecretVersion))).all()
    for v in versions:
        ident = ref(v.secret_id, v.version)
        v.ciphertext = sealer.seal(ident, reader.open(ident, v.ciphertext))
    return len(versions)
