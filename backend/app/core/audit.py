"""Append-only audit trail. The database refuses UPDATE and DELETE on this table."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, Base

_SKIP = {"id", "created_at", "updated_at", "owner_scope"}


@dataclass(frozen=True)
class Actor:
    name: str
    ip: str | None = None
    user_agent: str | None = None


SYSTEM = Actor("system")


def plain(value: Any) -> Any:
    if isinstance(value, dt.date | dt.datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, bytes):
        return "[sealed]"
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return value


def snapshot(row: Base) -> dict[str, Any]:
    """Column values of a row as JSON. Vault rows are never passed here."""
    columns = inspect(type(row)).columns.keys()
    return {c: plain(getattr(row, c)) for c in columns if c not in _SKIP}


def changed(before: dict[str, Any], after: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    keys = [k for k in {**before, **after} if before.get(k) != after.get(k)]
    return {k: before.get(k) for k in keys}, {k: after.get(k) for k in keys}


def audit(
    db: AsyncSession,
    actor: Actor,
    action: str,
    *,
    target: tuple[str, Any, str | None] | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    """Add a row to the caller's transaction, so a change and its audit commit together."""
    kind, ident, label = target or (None, None, None)
    db.add(
        AuditLog(
            actor=actor.name,
            action=action,
            target_type=kind,
            target_id=str(ident) if ident is not None else None,
            target_label=label,
            before=before,
            after=after,
            ip=actor.ip,
            user_agent=(actor.user_agent or "")[:300] or None,
        )
    )
