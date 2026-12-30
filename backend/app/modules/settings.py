"""Preferences and the Telegram connection."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import StringConstraints
from sqlalchemy import select

from app.core.audit import audit, changed
from app.core.deps import DB, Me, MeStepUp, Res
from app.core.errors import Invalid
from app.models import FxRate
from app.modules import prefs, secrets, telegram
from app.schemas import Body

router = APIRouter(prefix="/settings", tags=["settings"])
BotToken = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^\d{5,15}:[A-Za-z0-9_-]{30,60}$")
]


class TokenIn(Body):
    token: BotToken | None  # None disconnects the bot


@router.get("")
async def read(_: Me, db: DB) -> dict[str, Any]:
    currencies = await db.scalars(select(FxRate.currency).distinct().order_by(FxRate.currency))
    return {
        "prefs": (await prefs.load(db)).model_dump(),
        "telegram_connected": await telegram.connected(db),
        "currencies": sorted({"USD", "EUR", *currencies}),
    }


@router.put("", status_code=204)
async def write(body: prefs.Prefs, me: Me, db: DB) -> None:
    before = (await prefs.load(db)).model_dump()
    after = body.model_dump()
    await prefs.write(db, "prefs", after)
    b, a = changed(before, after)
    if a:
        audit(db, me.actor, "settings.updated", before=b, after=a)
    await db.commit()


@router.put("/telegram-token", status_code=204)
async def set_token(body: TokenIn, me: MeStepUp, db: DB, res: Res) -> None:
    if body.token:
        await telegram.call(res.http, body.token, "getMe")  # refuse a mistyped token right away
    await secrets.put_setting(db, res.vault, telegram.TOKEN_KEY, body.token)
    audit(db, me.actor, "telegram.connected" if body.token else "telegram.disconnected")
    await db.commit()


async def _token(db: DB, res: Res) -> str:
    token = await secrets.get_setting(db, res.vault, telegram.TOKEN_KEY)
    if token is None:
        raise Invalid("Add a bot token first", code="telegram_not_set")
    return token


@router.post("/telegram-chats")
async def chats(_: Me, db: DB, res: Res) -> list[dict[str, str]]:
    return await telegram.recent_chats(res.http, await _token(db, res))


@router.post("/telegram-test", status_code=204)
async def test(_: Me, db: DB, res: Res) -> None:
    p = await prefs.load(db)
    if not p.telegram_chat_id:
        raise Invalid("Choose a chat first", code="telegram_not_set")
    text = telegram.TEXTS[p.language]["test"]
    await telegram.send(res.http, await _token(db, res), p.telegram_chat_id, text)
