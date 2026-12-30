"""Fixed-window limits in PostgreSQL. Counts are committed at once, so a failed request still
uses up an attempt."""

from __future__ import annotations

import hashlib
import time

from sqlalchemy import case
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import RateLimited
from app.models import RateLimit


async def enforce(
    maker: async_sessionmaker[AsyncSession], name: str, ident: str, limit: int, window_s: int
) -> None:
    now = int(time.time())
    window = now - now % window_s
    # Hashed, so the table holds no e-mail or IP addresses.
    key = f"{name}:{hashlib.sha256(ident.encode()).hexdigest()[:32]}"
    stmt = insert(RateLimit).values(key=key, window_start=window, hits=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=[RateLimit.key],
        set_={
            "hits": case(
                (RateLimit.window_start == stmt.excluded.window_start, RateLimit.hits + 1), else_=1
            ),
            "window_start": stmt.excluded.window_start,
        },
    ).returning(RateLimit.hits)
    async with maker() as db:
        hits = await db.scalar(stmt)
        await db.commit()
    if hits is not None and hits > limit:
        raise RateLimited(retry_after=window + window_s - now)
