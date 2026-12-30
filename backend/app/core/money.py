"""Money as integer minor units plus a currency code. Never floats."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

EXPONENT = {"JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0, "USDT": 6, "USDC": 6}
# Stablecoins are totalled at 1:1 with the dollar; the ECB does not publish them.
PEGGED = {"USDT": "USD", "USDC": "USD"}


def exponent(currency: str) -> int:
    return EXPONENT.get(currency, 2)


def to_minor(amount: Decimal | str | int, currency: str) -> int:
    try:
        value = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError("not a number") from exc
    scaled = value.scaleb(exponent(currency))
    if not value.is_finite() or scaled != scaled.to_integral_value():
        raise ValueError(f"{currency} allows at most {exponent(currency)} decimals")
    return int(scaled)


def from_minor(minor: int, currency: str) -> Decimal:
    return Decimal(minor).scaleb(-exponent(currency))


def convert(
    amount: Decimal, currency: str, target: str, per_eur: Mapping[str, Decimal]
) -> Decimal | None:
    """``amount`` in ``target``, or None when a rate is missing (never a silent zero)."""
    src, dst = PEGGED.get(currency, currency), PEGGED.get(target, target)
    if src == dst:
        return amount
    if src not in per_eur or dst not in per_eur:
        return None
    return amount / per_eur[src] * per_eur[dst]
