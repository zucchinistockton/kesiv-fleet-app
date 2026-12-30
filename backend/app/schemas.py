"""Request bodies. Money travels as decimal strings and is stored as integer minor units."""

from __future__ import annotations

import datetime as dt
import ipaddress
import uuid
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.core.dates import CYCLES, END_OF_DAY
from app.core.money import to_minor
from app.models import (
    CONTAINER_CYCLES,
    EXPIRES_SOURCES,
    SECRET_KINDS,
    SERVER_STATUS,
    SOURCE_KINDS,
    TRISTATE,
    TWOFA_METHODS,
    VIRT_TYPES,
)


def _blank_to_none(v: object) -> object:
    return None if isinstance(v, str) and not v.strip() else v


def _http_url(v: str) -> str:
    # Links are rendered as <a href>: refuse javascript:, data: and friends.
    if not v.lower().startswith(("http://", "https://")):
        raise ValueError("must start with http:// or https://")
    return v


def _tags(values: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for v in values:
        if tag := v.strip().lower():
            if len(tag) > 32:
                raise ValueError("a tag has at most 32 characters")
            seen[tag] = None
    return list(seen)


Blank = BeforeValidator(_blank_to_none)
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Line = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None, Blank
]
Text = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=20000)] | None, Blank
]
Url = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=2000), AfterValidator(_http_url)
]
OptUrl = Annotated[Url | None, Blank]
Tags = Annotated[list[str], Field(max_length=30), AfterValidator(_tags)]
Size = Annotated[int, Field(ge=0, le=2_000_000_000)] | None
Currency = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{3,5}$")]
Price = Annotated[Decimal, Field(ge=0, le=Decimal(10_000_000))] | None


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderIn(Body):
    name: Name
    website: OptUrl = None
    panel_url: OptUrl = None
    affiliate_url: OptUrl = None
    support_contact: Line = None
    rating: Annotated[int, Field(ge=1, le=5)] | None = None
    tos_allows_resale: Literal[TRISTATE] = "unknown"
    tos_allows_proxy: Literal[TRISTATE] = "unknown"
    notes: Text = None


class AccountIn(Body):
    provider_id: uuid.UUID
    login: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    secret_ref: Line = None
    twofa_method: Literal[TWOFA_METHODS] = "none"
    payment_method: Line = None
    email_alias_used: Line = None
    notes: Text = None


def _port_ranges(v: str) -> str:
    """ "20000-20099, 30000" -> "20000-20099,30000": sorted, valid and without overlaps."""
    spans = []
    for part in v.replace(" ", "").split(","):
        first, dash, last = part.partition("-")
        if not first.isdecimal() or (dash and not last.isdecimal()):
            raise ValueError("write ports as 20000-20099, several ranges separated by commas")
        low, high = int(first), int(last or first)
        if not 1 <= low <= high <= 65535:
            raise ValueError("ports go from 1 to 65535, the lower one first")
        spans.append((low, high))
    spans.sort()
    if any(b[0] <= a[1] for a, b in pairwise(spans)):
        raise ValueError("these port ranges overlap")
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


PortRanges = Annotated[
    Annotated[str, StringConstraints(max_length=200), AfterValidator(_port_ranges)] | None, Blank
]


class IPIn(Body):
    ip: Annotated[str, AfterValidator(lambda v: str(ipaddress.ip_address(v.strip())))]
    is_nat: bool = False
    port_range: PortRanges = None


class ContractIn(Body):
    started_on: dt.date | None = None
    cycle: Literal[CYCLES]
    currency: Currency = "USD"
    price: Price = None
    renewal_price: Price = None
    next_due_on: dt.date | None = None
    auto_renew: bool = False
    promo_code: Line = None
    order_ref: Line = None
    invoice_urls: Annotated[list[Url], Field(max_length=20)] = []

    @model_validator(mode="after")
    def _decimals(self) -> ContractIn:
        for amount in (self.price, self.renewal_price):
            if amount is not None:
                to_minor(amount, self.currency)
        return self


class ServerIn(Body):
    alias: Name
    provider_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    hostname: Line = None
    status: Literal[SERVER_STATUS] = "active"
    virt_type: Annotated[Literal[VIRT_TYPES] | None, Blank] = None
    country: Annotated[
        Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{2}$")] | None, Blank
    ] = None
    city: Line = None
    datacenter: Line = None
    vcpu: Size = None
    ram_mb: Size = None
    disk_gb: Size = None
    bandwidth_mbps: Size = None
    traffic_quota_gb: Size = None
    os: Line = None
    role_tags: Tags = []
    route_tags: Tags = []
    ssh_port: Annotated[int, Field(ge=1, le=65535)] | None = None
    ssh_user: Annotated[
        Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$")] | None, Blank
    ] = None
    secret_ref: Line = None
    notes: Text = None
    ips: Annotated[list[IPIn], Field(max_length=50)] = []
    contract: ContractIn | None = None


class RenewIn(Body):
    """``expected_due_on`` is what the owner saw; a second click then changes nothing."""

    expected_due_on: dt.date | None
    next_due_on: dt.date | None = None
    amount: Price = None
    note: Line = None


class SourceIn(Body):
    kind: Literal[SOURCE_KINDS]
    url: OptUrl = None
    title: Line = None
    note: Text = None

    @model_validator(mode="after")
    def _something(self) -> SourceIn:
        if not (self.url or self.title or self.note):
            raise ValueError("add a link, a title or a note")
        return self


class EvaluationIn(Body):
    tool: Name
    run_on: dt.date | None = None
    summary: Text = None
    score: Annotated[int, Field(ge=1, le=10)] | None = None
    raw_output: Annotated[Annotated[str, Field(max_length=200_000)] | None, Blank] = None


def _whole_day(v: object) -> object:
    """A date without a time means the end of that day, not its first second."""
    if isinstance(v, str) and len(v.strip()) == 10:
        v = dt.date.fromisoformat(v.strip())
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        return dt.datetime.combine(v, END_OF_DAY)
    return _blank_to_none(v)


# With a zone, or without one for the owner's local time.
Moment = Annotated[dt.datetime | None, BeforeValidator(_whole_day)]


class ContainerIn(Body):
    name: Name
    role: Line = None
    customer: Line = None
    expires_at: Moment = None
    expires_source: Annotated[Literal[EXPIRES_SOURCES] | None, Blank] = None
    cycle: Literal[CONTAINER_CYCLES] = "none"
    auto_renew: bool = False
    grace_days: Annotated[int, Field(ge=0, le=365)] = 3
    freeze_days: Annotated[int, Field(ge=0, le=365)] = 7
    auto_destroy: bool = True
    notes: Text = None


SecretValue = Annotated[str, Field(min_length=1, max_length=32000)]


class SecretIn(Body):
    label: Name
    kind: Literal[SECRET_KINDS] = "password"
    value: SecretValue


class SecretRotate(Body):
    value: SecretValue


class SecretReveal(Body):
    purpose: Literal["show", "copy"] = "show"
