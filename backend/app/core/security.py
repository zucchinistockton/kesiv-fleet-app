"""Owner sign-in: Argon2id passwords, server-side sessions, recent-authentication step-up."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import secrets
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models import User, UserSession

MIN_PASSWORD = 12

# OWASP Argon2id profile m=19 MiB, t=2, p=1: bounded memory on a small host.
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_slots = asyncio.Semaphore(2)
_dummy: str | None = None


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(stored: str | None, password: str) -> bool:
    """Unknown users cost the same time as known ones."""
    global _dummy
    if _dummy is None:
        _dummy = await hash_password(secrets.token_urlsafe(16))

    def check() -> bool:
        try:
            return _hasher.verify(stored or _dummy or "", password)
        except (VerificationError, InvalidHashError):
            return False

    async with _slots:
        return await asyncio.to_thread(check) and stored is not None


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Sessions:
    """Only the SHA-256 of a cookie is stored: a database dump holds no usable session."""

    def __init__(self, settings: Settings):
        self._s = settings
        self.cookie = "__Host-fleet" if settings.cookie_secure else "fleet_sid"

    async def create(
        self, db: AsyncSession, user_id: uuid.UUID, ip: str | None, user_agent: str | None
    ) -> str:
        token = secrets.token_urlsafe(32)
        db.add(
            UserSession(
                token_hash=sha256(token),
                user_id=user_id,
                # A sign-in already took password + code, so it counts as a step-up.
                stepup_until=now() + dt.timedelta(seconds=self._s.stepup_ttl_s),
                ip=ip,
                user_agent=(user_agent or "")[:300] or None,
            )
        )
        await db.execute(delete(UserSession).where(UserSession.created_at < self._oldest()))
        return token

    def _oldest(self) -> dt.datetime:
        return now() - dt.timedelta(seconds=self._s.session_ttl_s)

    async def load(self, db: AsyncSession, request: Request) -> tuple[User, UserSession] | None:
        token = request.cookies.get(self.cookie)
        if not token or len(token) > 128:
            return None
        idle = now() - dt.timedelta(seconds=self._s.session_idle_s)
        row = (
            await db.execute(
                select(User, UserSession)
                .join(UserSession, UserSession.user_id == User.id)
                .where(
                    UserSession.token_hash == sha256(token),
                    UserSession.created_at > self._oldest(),
                    UserSession.last_seen_at > idle,
                )
            )
        ).first()
        if row is None:
            return None
        if row[1].last_seen_at < now() - dt.timedelta(minutes=1):
            await db.execute(
                update(UserSession)
                .where(UserSession.token_hash == row[1].token_hash)
                .values(last_seen_at=func.now())
            )
            await db.commit()
        return row[0], row[1]

    def set_cookie(self, response: Response, token: str) -> None:
        response.set_cookie(
            self.cookie,
            token,
            max_age=self._s.session_ttl_s,
            httponly=True,
            samesite="strict",
            secure=self._s.cookie_secure,
            path="/",
        )

    def clear_cookie(self, response: Response) -> None:
        response.delete_cookie(self.cookie, path="/", secure=self._s.cookie_secure, httponly=True)
