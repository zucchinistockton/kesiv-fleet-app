"""FastAPI dependencies: database session, signed-in owner, step-up."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import Actor
from app.core.config import Settings
from app.core.errors import StepUpRequired, Unauthorized
from app.core.security import Sessions, now
from app.core.vault import Vault
from app.models import User, UserSession


@dataclass
class Resources:
    """Everything a request may need, created once at startup and passed explicitly."""

    settings: Settings
    engine: AsyncEngine
    db: async_sessionmaker[AsyncSession]
    vault: Vault
    sessions: Sessions
    http: httpx.AsyncClient


def resources(request: Request) -> Resources:
    return request.app.state.res  # type: ignore[no-any-return]


Res = Annotated[Resources, Depends(resources)]


async def session(res: Res) -> AsyncIterator[AsyncSession]:
    async with res.db() as db:
        yield db


DB = Annotated[AsyncSession, Depends(session)]


@dataclass
class Owner:
    user: User
    session: UserSession
    actor: Actor


def client(request: Request) -> tuple[str | None, str | None]:
    return request.state.client_ip, request.headers.get("user-agent")


async def owner(request: Request, res: Res, db: DB) -> Owner:
    found = await res.sessions.load(db, request)
    if found is None:
        raise Unauthorized
    return Owner(found[0], found[1], Actor(found[0].email, *client(request)))


Me = Annotated[Owner, Depends(owner)]


async def stepped_up(me: Me) -> Owner:
    until = me.session.stepup_until
    if until is None or until < now():
        raise StepUpRequired
    return me


MeStepUp = Annotated[Owner, Depends(stepped_up)]
