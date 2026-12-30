"""Runs migrations as the schema owner ``fleet_owner``; the app's own role cannot alter tables.

``FLEET_MIGRATE_DATABASE_URL`` points at a login that may ``SET ROLE fleet_owner`` (on the server:
the ``postgres`` OS user over the local socket, so no database password exists anywhere).
"""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _main() -> None:
    engine = create_async_engine(os.environ["FLEET_MIGRATE_DATABASE_URL"], pool_size=1)
    async with engine.connect() as conn:
        await conn.execute(text("SET ROLE fleet_owner"))
        await conn.run_sync(_run)
        await conn.commit()
    await engine.dispose()


asyncio.run(_main())
