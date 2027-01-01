"""Telegram messages to the owner. The bot token is read from the vault only when it is needed
and never logged; httpx errors can carry the URL, so only their class name is reported."""

from __future__ import annotations

import datetime as dt
import html
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import in_zone
from app.core.errors import Upstream
from app.models import Secret

API = "https://api.telegram.org/bot{token}/{method}"
TOKEN_KEY = "telegram_bot_token"  # noqa: S105 - the name of the setting, not a token


async def connected(db: AsyncSession) -> bool:
    return bool(await db.scalar(select(Secret.id).where(Secret.setting_key == TOKEN_KEY)))


TEXTS = {
    "en": {
        "title": "Server renewals",
        "in_days": "due in {n} days",
        "tomorrow": "due tomorrow",
        "today": "due today",
        "overdue": "OVERDUE by {n} days",
        "overdue_1": "OVERDUE by 1 day",
        "auto": "renews automatically",
        "expected": "was the renewal charged? Check with the provider, then confirm it here",
        "expiry": "will not be renewed",
        "move": "Still in use there, move first",
        "until": "until {day}",
        "open_end": "no end",
        "panel": "open panel",
        "containers": "Containers ending",
        "c_grace": "ended, still running until {until}",
        "c_frozen": "frozen, deletion from {until}",
        "c_kept": "frozen, no automatic deletion",
        "c_ended": "deletion is due",
        "ends": "ends",
        "test": "Kesiv Fleet can reach you here. Renewal reminders will arrive in this chat.",
        "abuse": "Security",
        "silent": "No contact",
        "silent_since": "last heard from at {at}. Its containers may well be running.",
        "abuse_since": "Since {at}. Nothing was changed on the server. Decide in the console.",
        "scan_hosts": "port scan: {hosts} addresses on port {port}, {failed} without an answer",
        "scan_ports": "port scan: {ports} ports on one address, {failed} without an answer",
        "smtp": "sends mail: {connections} connections to port 25 in {minutes} minutes",
        "smtp_submission": "{connections} connections to mail servers in {minutes} minutes",
        "flood": "flood: {connections} new connections a minute, {packets} packets a second",
        "connections": "{connections} new connections in one minute",
        "traffic": "sent {gb} GB in 24 hours, usually {usual_gb} GB",
        "cpu": "CPU at {percent} % of its limit for {minutes} minutes",
        "memory": "memory at {percent} % of its limit, {killed} processes killed",
        "disk": "disk at {percent} % of its limit",
    },
    "zh-CN": {
        "title": "服务器续费提醒",
        "in_days": "{n} 天后到期",
        "tomorrow": "明天到期",
        "today": "今天到期",
        "overdue": "已逾期 {n} 天",
        "overdue_1": "已逾期 1 天",
        "auto": "自动续费",
        "expected": "自动续费是否已扣款？请在服务商处核对，然后在控制台确认",
        "expiry": "不再续费",
        "move": "以下容器仍在使用，请先迁移",
        "until": "至 {day}",
        "open_end": "无到期时间",
        "panel": "打开面板",
        "containers": "容器到期提醒",
        "c_grace": "已到期，继续运行至 {until}",
        "c_frozen": "已冻结，{until} 起删除",
        "c_kept": "已冻结，不自动删除",
        "c_ended": "已到删除时间",
        "ends": "到期时间",
        "test": "Kesiv Fleet 已连接。续费提醒会发送到此聊天。",
        "abuse": "安全提醒",
        "silent": "失去联系",
        "silent_since": "最后一次联系：{at}。其上的容器可能仍在运行。",
        "abuse_since": "开始于 {at}。服务器上未做任何更改，请在控制台处理。",
        "scan_hosts": "端口扫描：端口 {port} 上 {hosts} 个地址，{failed} 个无响应",
        "scan_ports": "端口扫描：同一地址的 {ports} 个端口，{failed} 个无响应",
        "smtp": "发送邮件：{minutes} 分钟内 {connections} 次连接 25 端口",
        "smtp_submission": "{minutes} 分钟内 {connections} 次连接邮件服务器",
        "flood": "流量攻击：每分钟 {connections} 个新连接，每秒 {packets} 个数据包",
        "connections": "一分钟内 {connections} 个新连接",
        "traffic": "24 小时内发送 {gb} GB，平时为 {usual_gb} GB",
        "cpu": "CPU 达到上限的 {percent}%，已持续 {minutes} 分钟",
        "memory": "内存达到上限的 {percent}%，{killed} 个进程被终止",
        "disk": "磁盘达到上限的 {percent}%",
    },
}


async def call(http: httpx.AsyncClient, token: str, method: str, **payload: Any) -> Any:
    try:
        r = await http.post(API.format(token=token, method=method), json=payload, timeout=10)
        body = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise Upstream(f"Telegram: {type(exc).__name__}", code="telegram_failed") from None
    if not body.get("ok"):
        reason = str(body.get("description", r.status_code))[:200]
        raise Upstream(f"Telegram: {reason}", code="telegram_failed")
    return body["result"]


async def send(http: httpx.AsyncClient, token: str, chat_id: str, text: str) -> None:
    preview = {"is_disabled": True}
    await call(http, token, "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
               link_preview_options=preview)  # fmt: skip


async def recent_chats(http: httpx.AsyncClient, token: str) -> list[dict[str, str]]:
    """Chats that wrote to the bot lately, so the owner need not look up a numeric id."""
    chats: dict[str, str] = {}
    for update in await call(http, token, "getUpdates", timeout=0, limit=50):
        message = update.get("message") or update.get("channel_post") or {}
        if chat := message.get("chat"):
            name = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
            chats[str(chat["id"])] = str(name)
    return [{"id": k, "name": v} for k, v in chats.items()]


def when(days: int, t: dict[str, str]) -> str:
    if days < 0:
        return t["overdue_1"] if days == -1 else t["overdue"].format(n=-days)
    return {0: t["today"], 1: t["tomorrow"]}.get(days) or t["in_days"].format(n=days)


def staying(boxes: list[dict[str, Any]], t: dict[str, str]) -> list[str]:
    """The first ten by name and date; the console has the full list."""
    out = []
    for b in boxes[:10]:
        end = b["expires_at"]
        out.append(f"{b['name']} ({t['until'].format(day=end.date()) if end else t['open_end']})")
    return out + (["…"] if len(boxes) > 10 else [])


def renewal_message(rows: list[dict[str, Any]], language: str) -> str:
    """One message for everything that became due, soonest first."""
    t = TEXTS[language]
    lines = [f"⏰ <b>{t['title']}</b>"]
    for r in rows:
        c, provider = r["contract"], r["provider"]
        due: dt.date = c["next_due_on"]
        line = f"\n<b>{html.escape(r['alias'])}</b>"
        if provider:
            line += f" ({html.escape(provider['name'])})"
        line += f"\n{when(c['days_left'], t)}, {due.isoformat()}"
        if c["due_price"]:
            line += f", {c['due_price']} {c['currency']}"
        if c["cancel_at_period_end"]:
            line += f", {t['expiry']}"
        elif c["renewal_expected"]:
            line += f"\n⚠️ {t['expected']}"
        elif c["auto_renew"]:
            line += f", {t['auto']}"
        if r["containers"]:
            line += f"\n{t['move']}: {html.escape(', '.join(staying(r['containers'], t)))}"
        if provider and provider["panel_url"]:
            line += f'\n<a href="{html.escape(provider["panel_url"])}">{t["panel"]}</a>'
        lines.append(line)
    return "\n".join(lines)[:4000]


def clock(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M")


def container_line(r: dict[str, Any], t: dict[str, str]) -> str:
    who = f" ({html.escape(r['customer'])})" if r["customer"] else ""
    if r["state"] == "active":
        what = when(r["days_left"], t)
    elif r["state"] == "grace":
        what = t["c_grace"].format(until=clock(r["frozen_from"]))
    elif r["state"] == "ended":
        what = t["c_ended"]
    elif r["deleted_from"]:
        what = t["c_frozen"].format(until=clock(r["deleted_from"]))
    else:
        what = t["c_kept"]
    name = html.escape(f"{r['server']} / {r['name']}")
    return f"\n<b>{name}</b>{who}\n{what}\n{t['ends']}: {clock(r['expires_at'])}"


def split(title: str, lines: list[str]) -> list[str]:
    """Several messages when one would be longer than Telegram allows."""
    out, text = [], title
    for line in lines:
        if len(text) + len(line) > 3900:
            out.append(text)
            text = title
        text += "\n" + line
    return [*out, text]


def container_messages(rows: list[dict[str, Any]], language: str) -> list[str]:
    """Soonest first."""
    t = TEXTS[language]
    return split(f"📦 <b>{t['containers']}</b>", [container_line(r, t) for r in rows])


MARKS = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}


def abuse_messages(rows: list[dict[str, Any]], language: str, tz: str) -> list[str]:
    """Counts only. Addresses that were contacted stay in the console."""
    t = TEXTS[language]
    lines = []
    for r in rows:
        name = html.escape(f"{r['server']} / {r['name']}")
        what = t[r["rule"]].format(**r["evidence"])
        since = t["abuse_since"].format(at=clock(in_zone(r["at"], tz)))
        lines.append(f"\n{MARKS[r['level']]} <b>{name}</b>\n{what}\n{since}")
    return split(f"🛡 <b>{t['abuse']}</b>", lines)


def silent_message(rows: list[dict[str, Any]], language: str, tz: str) -> str:
    t = TEXTS[language]
    lines = [f"📡 <b>{t['silent']}</b>"]
    for r in rows:
        since = t["silent_since"].format(at=clock(in_zone(r["at"], tz)))
        lines.append(f"\n<b>{html.escape(r['server'])}</b>\n{since}")
    return "\n".join(lines)[:4000]


DELETION = {
    "planned": {
        "en": "was stopped and will be deleted in 24 hours. Undo it on its page in the console.",
        "zh-CN": "已停止，将在 24 小时后删除。可在控制台的容器页面撤销。",
    },
    "done": {"en": "has been deleted.", "zh-CN": "已删除。"},
    "failed": {
        "en": "could not be deleted. It stays as it is; its page in the console says why.",
        "zh-CN": "删除失败，保持原样。原因见控制台的容器页面。",
    },
}


def deletion(server: str, name: str, step: str) -> dict[str, str]:
    """The message for one step, in both languages."""
    who = f"🗑 <b>{html.escape(server)} / {html.escape(name)}</b>"
    return {language: f"{who}\n{text}" for language, text in DELETION[step].items()}
