"""Pure logic: dates, money, one-time codes, the vault, reminder offsets."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import httpx
import pyrage
import pytest
from pyrage import x25519

from app.core import totp
from app.core.dates import add_months, anchor_for, first_due_after, next_period
from app.core.middleware import CoreMiddleware, client_ip
from app.core.money import convert, from_minor, to_minor
from app.core.vault import Vault, VaultError
from app.jobs import mark_for, parse_ecb
from app.modules.fleet import money
from app.modules.prefs import Prefs
from app.modules.telegram import renewal_message

D = dt.date


def test_month_end_contracts_return_to_their_day():
    due, seen = D(2027, 1, 31), []
    for _ in range(4):
        due = next_period(due, "monthly", 31)
        seen.append(due)
    assert seen == [D(2027, 2, 28), D(2027, 3, 31), D(2027, 4, 30), D(2027, 5, 31)]


def test_leap_day_yearly_contract():
    assert next_period(D(2028, 2, 29), "annual", 29) == D(2029, 2, 28)
    assert add_months(D(2029, 2, 28), 36, 29) == D(2032, 2, 29)


@pytest.mark.parametrize(
    ("cycle", "expected"),
    [("monthly", D(2027, 1, 10)), ("quarterly", D(2027, 1, 10)), ("annual", D(2027, 10, 10))],
)
def test_first_due_date_is_counted_from_the_start(cycle, expected):
    assert first_due_after(D(2026, 10, 10), cycle, D(2026, 12, 24)) == expected


def test_no_due_date_for_one_time_and_free():
    assert first_due_after(D(2026, 1, 1), "one_time", D(2026, 12, 24)) is None
    assert next_period(D(2026, 1, 1), "free", 1) is None


def test_anchor_day_follows_the_start_date_only_if_it_agrees():
    assert anchor_for(D(2027, 2, 28), D(2026, 10, 31)) == 31
    assert anchor_for(D(2027, 2, 15), D(2026, 10, 31)) == 15


def test_money_is_exact():
    assert to_minor("18.66", "USD") == 1866
    assert to_minor("980", "JPY") == 980
    assert from_minor(1866, "USD") == Decimal("18.66")
    assert money(12_500_000, "USDT") == "12.50"
    assert money(100_000_000, "JPY") == "100000000.00"
    for amount, currency in (("1.005", "USD"), ("9.5", "JPY"), ("nan", "USD"), ("x", "USD")):
        with pytest.raises(ValueError):
            to_minor(amount, currency)


def test_conversion_never_invents_a_rate():
    rates = {"EUR": Decimal(1), "USD": Decimal("1.08"), "CNY": Decimal("7.56")}
    assert convert(Decimal("7"), "CNY", "USD", rates) == Decimal("1")
    assert convert(Decimal("5"), "USDT", "USD", {}) == Decimal("5")
    assert convert(Decimal("5"), "THB", "USD", rates) is None


def test_totp_matches_rfc6238_and_refuses_replay():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # the RFC 6238 test key
    assert totp.code_at(secret, 59 // 30) == "287082"
    assert totp.code_at(secret, 1111111109 // 30) == "081804"
    step = totp.verify(secret, "287 082", now=59)
    assert step == 1
    assert totp.verify(secret, "287082", now=59, last_step=step) is None
    assert totp.verify(secret, "287082", now=59 + 120) is None


def test_vault_binds_a_blob_to_its_row():
    vault = Vault(x25519.Identity.generate())
    blob = vault.seal("secret:a:1", "hunter2")
    assert b"hunter2" not in blob
    assert vault.open("secret:a:1", blob) == "hunter2"
    with pytest.raises(VaultError):
        vault.open("secret:b:1", blob)
    with pytest.raises(VaultError):
        Vault(x25519.Identity.generate()).open("secret:a:1", blob)
    with pytest.raises(VaultError):
        vault.open("secret:a:1", blob[:-1] + bytes([blob[-1] ^ 1]))


def test_offline_recovery_key_opens_blobs_without_the_server():
    vault = Vault(x25519.Identity.generate())
    private, recipient = vault.new_recovery_key()
    blob = vault.with_recovery(recipient).seal("r", "hunter2")
    assert b"hunter2" in pyrage.decrypt(blob, [x25519.Identity.from_str(private)])


def test_reminder_uses_the_closest_offset_once():
    p, today = Prefs(), D(2026, 12, 24)
    marks = {n: mark_for(n, p, today) for n in (20, 14, 10, 3, 2, 1, 0, -1)}
    assert marks == {20: None, 14: "14", 10: "14", 3: "3", 2: "3", 1: "1", 0: "1",
                     -1: "overdue:2026-12-24"}  # fmt: skip
    assert mark_for(-1, Prefs(overdue_daily=False), today) is None


@pytest.mark.parametrize("language", ["en", "zh-CN"])
def test_telegram_message_escapes_names(language):
    contract = {"next_due_on": D(2027, 1, 7), "days_left": 14, "due_price": "18.66",
                "currency": "USD", "auto_renew": True, "cancel_at_period_end": False,
                "renewal_expected": False}  # fmt: skip
    provider = {"name": "A&B", "panel_url": 'https://x.example/?a=1&b="2"'}
    text = renewal_message(
        [{"alias": "<la-1>", "provider": provider, "contract": contract, "containers": []}],
        language,
    )
    assert "&lt;la-1&gt;" in text and "A&amp;B" in text and "<la-1>" not in text
    assert "2027-01-07" in text and "18.66 USD" in text and '"2"' not in text


def test_ecb_answer_must_look_right():
    with pytest.raises(ValueError):
        parse_ecb("<html>maintenance</html>")


def test_forwarded_address_is_believed_only_from_the_proxy():
    import ipaddress

    trusted = (ipaddress.ip_network("127.0.0.1/32"),)
    assert client_ip("127.0.0.1", "6.6.6.6, 9.9.9.9", trusted) == "9.9.9.9"
    assert client_ip("8.8.8.8", "9.9.9.9", trusted) == "8.8.8.8"
    assert client_ip("127.0.0.1", "nonsense", trusted) == "127.0.0.1"


@pytest.mark.parametrize(
    ("secure_url", "proto", "status", "hsts"),
    [
        ("https://fleet.example.com", "http", 308, False),
        ("https://fleet.example.com", "https", 200, True),
        ("https://fleet.example.com", None, 200, False),  # the SSH tunnel
        (None, "http", 200, False),
    ],
)
async def test_a_public_console_answers_only_over_https(secure_url, proto, status, hsts):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"private"})

    transport = httpx.ASGITransport(CoreMiddleware(app, (), secure_url))
    async with httpx.AsyncClient(transport=transport, base_url="http://x") as http:
        r = await http.get("/servers", headers={"x-forwarded-proto": proto} if proto else {})
    assert (r.status_code, "strict-transport-security" in r.headers) == (status, hsts)
    if status == 308:
        assert r.headers["location"] == "https://fleet.example.com/" and not r.content
