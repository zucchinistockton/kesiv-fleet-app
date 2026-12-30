"""First-run setup, sign-in and step-up for the single owner account.

Setup starts from a link the owner prints on the server (``fleetctl setup-link``), so no initial
password ever exists. A reset link replaces password, authenticator, recovery codes and the
offline recovery key in one go.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

import segno
from fastapi import APIRouter, Request, Response
from pydantic import Field, StringConstraints
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import totp
from app.core.audit import Actor, audit
from app.core.deps import DB, Me, MeStepUp, Res, Resources, client
from app.core.errors import Invalid, Unauthorized
from app.core.ratelimit import enforce
from app.core.security import MIN_PASSWORD, hash_password, now, sha256, verify_password
from app.models import SetupToken, User, UserSession
from app.modules import prefs, secrets
from app.schemas import Body

router = APIRouter(tags=["auth"])
ISSUER = "Kesiv Fleet"

Password = Annotated[str, Field(min_length=MIN_PASSWORD, max_length=200)]
Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]
Code = Annotated[str, Field(min_length=6, max_length=20)]
Token = Annotated[str, Field(min_length=20, max_length=100)]


class SetupBegin(Body):
    token: Token


class SetupFinish(Body):
    token: Token
    email: Email
    password: Password
    code: Code
    timezone: str = "UTC"
    language: Literal["en", "zh-CN"] = "en"


class Login(Body):
    email: Annotated[str, Field(max_length=200)]
    password: Annotated[str, Field(max_length=200)]
    code: Code


class StepUp(Body):
    code: Code


class ChangePassword(Body):
    current_password: Annotated[str, Field(max_length=200)]
    new_password: Password


# ---------------------------------------------------------------- setup
async def _setup_row(db: AsyncSession, res: Resources, request: Request, token: str) -> SetupToken:
    await enforce(res.db, "setup", request.state.client_ip or "-", 20, 900)
    row = await db.get(SetupToken, sha256(token), with_for_update=True)
    if row is None or row.expires_at < now():
        raise Invalid("This setup link is not valid any more", code="setup_link_invalid")
    return row


@router.post("/setup/begin")
async def setup_begin(body: SetupBegin, request: Request, db: DB, res: Res) -> dict[str, Any]:
    row = await _setup_row(db, res, request, body.token)
    ref = f"setup:{row.token_hash}"
    if row.totp_sealed is None:  # a page reload keeps the same QR code
        row.totp_sealed = res.vault.seal(ref, totp.new_secret())
    secret = res.vault.open(ref, row.totp_sealed)
    is_reset = row.is_reset
    email = await db.scalar(select(User.email))
    await db.commit()
    uri = totp.otpauth_uri(secret, email or "owner", ISSUER)
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=2)
    return {"totp_secret": secret, "qr": qr, "is_reset": is_reset, "email": email}


@router.post("/setup/finish")
async def setup_finish(
    body: SetupFinish, request: Request, response: Response, db: DB, res: Res
) -> dict[str, Any]:
    row = await _setup_row(db, res, request, body.token)
    if row.totp_sealed is None:
        raise Invalid("Scan the QR code first", code="setup_link_invalid")
    seed = res.vault.open(f"setup:{row.token_hash}", row.totp_sealed)
    step = totp.verify(seed, body.code)
    if step is None:
        raise Invalid("That code does not match", code="code_wrong")
    user = await db.scalar(select(User))
    if user is not None and not row.is_reset:
        raise Invalid("An owner already exists", code="setup_link_invalid")

    first_run = user is None
    if user is None:
        user = User(email=body.email, password_hash="", totp_sealed=b"")
        db.add(user)
        await db.flush()
    codes = totp.new_recovery_codes()
    user.email = body.email
    user.password_hash = await hash_password(body.password)
    user.totp_sealed = res.vault.seal(f"totp:{user.id}", seed)
    user.totp_last_step = step
    user.recovery_hashes = [_recovery_hash(res, user, c) for c in codes]
    recovery_key, recipient = await secrets.replace_recovery_key(db, res.vault)
    if first_run:
        # A chat may be connected already, when the server was prepared before the first sign-in.
        known = await prefs.read(db, "prefs") or {}
        chosen = {"timezone": body.timezone, "language": body.language}
        await prefs.write(db, "prefs", prefs.Prefs.model_validate({**known, **chosen}).model_dump())
    await db.execute(delete(UserSession))
    await db.execute(delete(SetupToken))
    ip, agent = client(request)
    action = "owner.created" if first_run else "owner.reset"
    audit(db, Actor(user.email, ip, agent), action, target=("user", user.id, user.email))
    token = await res.sessions.create(db, user.id, ip, agent)
    await db.commit()
    res.vault.set_recovery(recipient)
    res.sessions.set_cookie(response, token)
    return {"recovery_codes": codes, "recovery_key": recovery_key}


# ---------------------------------------------------------------- sign-in
def _recovery_hash(res: Resources, user: User, code: str) -> str:
    return res.vault.mac(f"recovery-code:{user.id}", totp.clean_recovery(code) or "")


async def _second_factor(db: AsyncSession, res: Resources, user: User, code: str) -> str | None:
    """Accept an authenticator code or a one-time recovery code; returns which one it was."""
    await db.refresh(user, with_for_update=True)  # one code cannot be used by two requests
    seed = res.vault.open(f"totp:{user.id}", user.totp_sealed)
    step = totp.verify(seed, code, last_step=user.totp_last_step)
    if step is not None:
        user.totp_last_step = step
        return "totp"
    if totp.clean_recovery(code):
        hashed = _recovery_hash(res, user, code)
        if hashed in user.recovery_hashes:
            user.recovery_hashes = [h for h in user.recovery_hashes if h != hashed]
            return "recovery_code"
    return None


@router.get("/auth/status")
async def status(request: Request, db: DB, res: Res) -> dict[str, Any]:
    found = await res.sessions.load(db, request)
    if found is None:
        exists = await db.scalar(select(func.count()).select_from(User))
        return {"signed_in": False, "needs_setup": not exists}
    user, session = found
    return {
        "signed_in": True,
        "needs_setup": False,
        "email": user.email,
        "stepup_until": session.stepup_until,
        "recovery_codes_left": len(user.recovery_hashes),
    }


@router.post("/auth/login", status_code=204)
async def login(body: Login, request: Request, response: Response, db: DB, res: Res) -> None:
    ip, agent = client(request)
    email = body.email.strip().lower()
    await enforce(res.db, "login-ip", ip or "-", 10, 900)
    await enforce(res.db, "login-email", email, 20, 3600)
    user = await db.scalar(select(User).where(func.lower(User.email) == email))
    ok = await verify_password(user.password_hash if user else None, body.password)
    how = await _second_factor(db, res, user, body.code) if ok and user else None
    if user is None or how is None:
        await db.rollback()
        # One answer for every failure; the audit row says which part was wrong.
        label = "password" if not ok else "code"
        audit(db, Actor("anonymous", ip, agent), "login.failed", after={"wrong": label})
        await db.commit()
        raise Unauthorized("E-mail, password or code is wrong", code="login_failed")
    token = await res.sessions.create(db, user.id, ip, agent)
    audit(db, Actor(user.email, ip, agent), "login.ok", after={"second_factor": how})
    await db.commit()
    res.sessions.set_cookie(response, token)


@router.post("/auth/logout", status_code=204)
async def logout(me: Me, response: Response, db: DB, res: Res) -> None:
    await db.execute(delete(UserSession).where(UserSession.token_hash == me.session.token_hash))
    await db.commit()
    res.sessions.clear_cookie(response)


@router.post("/auth/step-up")
async def step_up(body: StepUp, me: Me, db: DB, res: Res) -> dict[str, dt.datetime]:
    await enforce(res.db, "step-up", str(me.user.id), 10, 900)
    how = await _second_factor(db, res, me.user, body.code)
    if how is None:
        await db.rollback()
        audit(db, me.actor, "step_up.failed")
        await db.commit()
        raise Invalid("That code does not match", code="code_wrong")
    until = now() + dt.timedelta(seconds=res.settings.stepup_ttl_s)
    await db.execute(
        update(UserSession)
        .where(UserSession.token_hash == me.session.token_hash)
        .values(stepup_until=until)
    )
    audit(db, me.actor, "step_up.ok", after={"second_factor": how})
    await db.commit()
    return {"stepup_until": until}


@router.post("/auth/password", status_code=204)
async def change_password(body: ChangePassword, me: MeStepUp, db: DB, res: Res) -> None:
    await enforce(res.db, "password", str(me.user.id), 10, 900)
    if not await verify_password(me.user.password_hash, body.current_password):
        raise Invalid("The current password is wrong", code="password_wrong")
    me.user.password_hash = await hash_password(body.new_password)
    others = UserSession.token_hash != me.session.token_hash
    await db.execute(delete(UserSession).where(others))
    audit(db, me.actor, "owner.password_changed", target=("user", me.user.id, me.user.email))
    await db.commit()
