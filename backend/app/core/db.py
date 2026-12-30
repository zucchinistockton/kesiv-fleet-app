"""Async SQLAlchemy engine and session factory."""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.errors import Conflict


def make_engine(url: str, **kw: Any) -> AsyncEngine:
    return create_async_engine(
        url,
        pool_size=3,
        max_overflow=4,
        pool_pre_ping=True,
        hide_parameters=True,  # bound values (ciphertexts, hashes) never reach errors or logs
        **kw,
    )


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def commit(db: AsyncSession, duplicate: str) -> None:
    """Commit; a unique-key clash becomes a readable 409 instead of a 500."""
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise Conflict(duplicate, code="duplicate") from exc
        raise
