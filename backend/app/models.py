"""Tables of Phase 0 (docs/04-data-model.md). Credentials exist only as vault ciphertext."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

SERVER_STATUS = ("active", "cancelling", "cancelled", "expired", "suspended", "lost")
LIVE_STATUS = ("active", "cancelling", "suspended")
VIRT_TYPES = ("kvm", "lxc", "ovz", "dedicated", "nat")
TWOFA_METHODS = ("none", "totp", "email", "sms")
TRISTATE = ("unknown", "yes", "no")
SECRET_KINDS = ("password", "ssh_key", "api_token", "note")
SOURCE_KINDS = ("forum_post", "review", "benchmark", "deal_page", "ticket")
EVENT_KINDS = ("renewed", "price_changed", "cancelled", "kept", "expired", "refunded")
CONTAINER_CYCLES = ("none", "monthly", "quarterly", "semiannual", "annual")
# Where an end date came from (LFC-06). Empty means nobody said.
EXPIRES_SOURCES = ("order", "purchase_record", "container_created", "owner_set")
CASE_RULES = ("scan_hosts", "scan_ports", "smtp", "smtp_submission", "flood", "connections",
              "traffic", "cpu", "memory", "disk", "report")  # fmt: skip
CASE_LEVELS = ("low", "medium", "high", "critical")
CASE_STATES = ("open", "watching", "confirmed", "appealed", "dismissed", "closed")
CASE_DONE = ("dismissed", "closed")
CASE_EVENT_KINDS = ("signal", "state", "note", "appeal", "answer")
CONTAINER_EVENT_KINDS = ("created", "renewed", "auto_renewed", "frozen", "unfrozen", "modified",
                         "deleted")  # fmt: skip


ORDER_STATES = ("waiting", "sent", "done", "failed", "expired", "unknown")


def one_of(column: str, values: tuple[str, ...]) -> CheckConstraint:
    options = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({options})", name=column)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {  # noqa: RUF012 - SQLAlchemy declarative hook
        dict[str, Any]: JSONB,
        list[str]: ARRAY(Text),
        str: Text,
        bytes: LargeBinary,
        uuid.UUID: UUID(as_uuid=True),
        dt.datetime: DateTime(timezone=True),
        dt.date: Date,
    }


class Stamped:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------- fleet
class Provider(Stamped, Base):
    __tablename__ = "providers"
    __table_args__ = (
        Index("uq_providers_name", text("lower(name)"), unique=True),
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
        one_of("tos_allows_resale", TRISTATE),
        one_of("tos_allows_proxy", TRISTATE),
    )
    name: Mapped[str]
    website: Mapped[str | None]
    panel_url: Mapped[str | None]
    affiliate_url: Mapped[str | None]
    support_contact: Mapped[str | None]
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    tos_allows_resale: Mapped[str] = mapped_column(server_default="unknown")
    tos_allows_proxy: Mapped[str] = mapped_column(server_default="unknown")
    notes: Mapped[str | None]


class ProviderAccount(Stamped, Base):
    __tablename__ = "provider_accounts"
    __table_args__ = (
        UniqueConstraint("provider_id", "login"),
        one_of("twofa_method", TWOFA_METHODS),
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("providers.id", ondelete="RESTRICT"))
    login: Mapped[str]
    # Pointer to a credential kept outside this vault (a pw file name, a Bitwarden item).
    secret_ref: Mapped[str | None]
    twofa_method: Mapped[str] = mapped_column(server_default="none")
    payment_method: Mapped[str | None]
    email_alias_used: Mapped[str | None]
    notes: Mapped[str | None]


class Server(Stamped, Base):
    __tablename__ = "servers"
    __table_args__ = (
        Index("uq_servers_scope_alias", "owner_scope", text("lower(alias)"), unique=True),
        one_of("status", SERVER_STATUS),
        one_of("virt_type", VIRT_TYPES),
        CheckConstraint("ssh_port BETWEEN 1 AND 65535", name="ssh_port"),
    )
    owner_scope: Mapped[str] = mapped_column(server_default="platform")
    alias: Mapped[str]
    provider_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("providers.id", ondelete="RESTRICT"), index=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("provider_accounts.id", ondelete="RESTRICT"), index=True
    )
    hostname: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    virt_type: Mapped[str | None]
    country: Mapped[str | None]
    city: Mapped[str | None]
    datacenter: Mapped[str | None]
    vcpu: Mapped[int | None]
    ram_mb: Mapped[int | None]
    disk_gb: Mapped[int | None]
    bandwidth_mbps: Mapped[int | None]
    traffic_quota_gb: Mapped[int | None]
    os: Mapped[str | None]
    role_tags: Mapped[list[str]] = mapped_column(server_default="{}")
    route_tags: Mapped[list[str]] = mapped_column(server_default="{}")
    ssh_port: Mapped[int | None]
    ssh_user: Mapped[str | None]
    secret_ref: Mapped[str | None]
    notes: Mapped[str | None]

    ips: Mapped[list[ServerIP]] = relationship(
        cascade="all, delete-orphan", order_by="ServerIP.position", passive_deletes=True
    )
    contract: Mapped[Contract | None] = relationship(
        cascade="all, delete-orphan", back_populates="server", passive_deletes=True
    )


class ServerIP(Base):
    __tablename__ = "server_ips"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    ip: Mapped[str] = mapped_column(INET)
    position: Mapped[int] = mapped_column(SmallInteger)  # 0 is the primary address
    is_nat: Mapped[bool] = mapped_column(server_default="false")
    port_range: Mapped[str | None]


class Contract(Stamped, Base):
    __tablename__ = "contracts"
    __table_args__ = (
        one_of("cycle", ("monthly", "quarterly", "semiannual", "annual", "biennial", "triennial",
                         "one_time", "free")),
        CheckConstraint("price_minor >= 0", name="price"),
        CheckConstraint("renewal_price_minor >= 0", name="renewal_price"),
        CheckConstraint("anchor_day BETWEEN 1 AND 31", name="anchor_day"),
        Index("ix_contracts_next_due_on", "next_due_on"),
    )  # fmt: skip
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), unique=True
    )
    started_on: Mapped[dt.date | None]
    cycle: Mapped[str]
    currency: Mapped[str]
    price_minor: Mapped[int | None] = mapped_column(BigInteger)
    renewal_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    next_due_on: Mapped[dt.date | None]
    anchor_day: Mapped[int | None] = mapped_column(SmallInteger)
    auto_renew: Mapped[bool] = mapped_column(server_default="false")
    cancel_at_period_end: Mapped[bool] = mapped_column(server_default="false")
    promo_code: Mapped[str | None]
    order_ref: Mapped[str | None]
    invoice_urls: Mapped[list[str]] = mapped_column(server_default="{}")

    server: Mapped[Server] = relationship(back_populates="contract")


class ContractEvent(Base):
    __tablename__ = "contract_events"
    __table_args__ = (one_of("kind", EVENT_KINDS),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    contract_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str]
    at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    due_before: Mapped[dt.date | None]
    due_after: Mapped[dt.date | None]
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None]
    note: Mapped[str | None]
    automatic: Mapped[bool] = mapped_column(server_default="false")


class Source(Stamped, Base):
    __tablename__ = "sources"
    __table_args__ = (one_of("kind", SOURCE_KINDS),)
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str]
    url: Mapped[str | None]
    title: Mapped[str | None]
    note: Mapped[str | None]


class Evaluation(Stamped, Base):
    __tablename__ = "evaluations"
    __table_args__ = (CheckConstraint("score BETWEEN 1 AND 10", name="score"),)
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    tool: Mapped[str]
    run_on: Mapped[dt.date | None]
    summary: Mapped[str | None]
    score: Mapped[int | None] = mapped_column(SmallInteger)
    raw_output: Mapped[str | None]


class Container(Stamped, Base):
    """A record of who has which container until when. Nothing here acts on a host (that is P1)."""

    __tablename__ = "containers"
    __table_args__ = (
        UniqueConstraint("server_id", "name"),
        one_of("cycle", CONTAINER_CYCLES),
        one_of("expires_source", EXPIRES_SOURCES),
        CheckConstraint("anchor_day BETWEEN 1 AND 31", name="anchor_day"),
        Index("ix_containers_expires_at", "expires_at"),
    )
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    name: Mapped[str]
    role: Mapped[str | None]
    customer: Mapped[str | None]
    expires_at: Mapped[dt.datetime | None]
    expires_source: Mapped[str | None]
    cycle: Mapped[str] = mapped_column(server_default="none")
    # Day of month to return to after a short month, in the owner's time zone.
    anchor_day: Mapped[int | None] = mapped_column(SmallInteger)
    auto_renew: Mapped[bool] = mapped_column(server_default="false")
    grace_days: Mapped[int] = mapped_column(server_default="3")
    freeze_days: Mapped[int] = mapped_column(server_default="7")
    auto_destroy: Mapped[bool] = mapped_column(server_default="true")
    notes: Mapped[str | None]
    # The owner has asked for the deletion on the server; until then it can be undone.
    delete_at: Mapped[dt.datetime | None]
    # Since when record and server agree without a break. Null: they differ, or nobody looks.
    agrees_since: Mapped[dt.datetime | None]


class ContainerEvent(Base):
    """What happened to a container. Rows are only added; they outlive the container."""

    __tablename__ = "container_events"
    __table_args__ = (one_of("kind", CONTAINER_EVENT_KINDS),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    container_id: Mapped[uuid.UUID] = mapped_column(index=True)  # no key: the record may be gone
    name: Mapped[str]
    kind: Mapped[str]
    at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    before: Mapped[dict[str, Any] | None]
    after: Mapped[dict[str, Any] | None]
    actor: Mapped[str]
    automatic: Mapped[bool] = mapped_column(server_default="false")


# ---------------------------------------------------------------- abuse monitoring
class UsageSample(Base):
    """One container, one minute. Kept for eight days, for the rules that compare days."""

    __tablename__ = "usage_samples"
    container_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("containers.id", ondelete="CASCADE"), primary_key=True
    )
    minute: Mapped[dt.datetime] = mapped_column(primary_key=True, index=True)
    tx: Mapped[int] = mapped_column(BigInteger)
    rx: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[dict[str, Any]]  # the whole measurement, abuse_rules.Sample


class AbuseCase(Stamped, Base):
    """One rule on one container, from the first signal until the owner is done with it."""

    __tablename__ = "abuse_cases"
    __table_args__ = (
        one_of("rule", CASE_RULES),
        one_of("level", CASE_LEVELS),
        one_of("state", CASE_STATES),
        Index(
            "uq_abuse_cases_open",
            "container_id",
            "rule",
            unique=True,
            postgresql_where=text("state NOT IN ('dismissed', 'closed') AND rule <> 'report'"),
        ),
    )
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    # Empty: a report whose container is not known yet, or the record is gone.
    container_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("containers.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None]  # of the container; stays when the record is gone
    rule: Mapped[str]
    level: Mapped[str]
    state: Mapped[str] = mapped_column(server_default="open")
    port: Mapped[int | None]
    evidence: Mapped[dict[str, Any]]
    signals: Mapped[int] = mapped_column(server_default="1")
    opened_at: Mapped[dt.datetime]
    last_seen_at: Mapped[dt.datetime]
    alerted_at: Mapped[dt.datetime | None]  # empty: a message is due


class AbuseCaseEvent(Base):
    """What happened in a case. Rows are only added."""

    __tablename__ = "abuse_case_events"
    __table_args__ = (one_of("kind", CASE_EVENT_KINDS),)
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("abuse_cases.id", ondelete="CASCADE"), index=True
    )
    at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    kind: Mapped[str]
    before: Mapped[str | None]
    after: Mapped[str | None]
    text: Mapped[str | None]
    data: Mapped[dict[str, Any] | None]
    actor: Mapped[str]


class AbuseException(Base):
    """This rule is quiet for this container until then, for this reason."""

    __tablename__ = "abuse_exceptions"
    __table_args__ = (one_of("rule", CASE_RULES),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    container_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("containers.id", ondelete="CASCADE"), index=True
    )
    rule: Mapped[str]
    port: Mapped[int | None]
    reason: Mapped[str]
    until: Mapped[dt.datetime]
    created_by: Mapped[str]


# ---------------------------------------------------------------- nodes
class Node(Stamped, Base):
    """The agent on one server: who it is, and what it saw last."""

    __tablename__ = "nodes"
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), unique=True
    )
    # The certificate in use, and a renewed one that the agent has not used yet.
    cert_serial: Mapped[str | None] = mapped_column(unique=True)
    cert_until: Mapped[dt.datetime | None]
    next_serial: Mapped[str | None] = mapped_column(unique=True)
    next_until: Mapped[dt.datetime | None]
    revoked_at: Mapped[dt.datetime | None]
    last_seen_at: Mapped[dt.datetime | None]
    offline_alerted_at: Mapped[dt.datetime | None]
    agent_version: Mapped[str | None]
    facts: Mapped[dict[str, Any] | None]
    observed: Mapped[dict[str, Any] | None]  # {"containers": [...], "guard": {...}}
    usage: Mapped[dict[str, Any] | None]  # what each running container takes, by name


class ContainerOrder(Base):
    """One change of a container on its server: signed by the console, carried out by the agent."""

    __tablename__ = "container_orders"
    __table_args__ = (
        one_of("state", ORDER_STATES),
        Index("ix_container_orders_node_id_state", "node_id", "state"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    container: Mapped[str]
    action: Mapped[str]
    args: Mapped[dict[str, Any]]
    text: Mapped[str]  # exactly what is signed
    signature: Mapped[str]
    state: Mapped[str] = mapped_column(server_default="waiting")
    error: Mapped[str | None]
    actor: Mapped[str]
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    until: Mapped[dt.datetime]
    sent_at: Mapped[dt.datetime | None]
    finished_at: Mapped[dt.datetime | None]


class ServerDay(Base):
    """What went through the network card of a server in one day of the owner's time zone."""

    __tablename__ = "server_days"
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[dt.date] = mapped_column(primary_key=True)
    rx: Mapped[int] = mapped_column(BigInteger)
    tx: Mapped[int] = mapped_column(BigInteger)


class NodeEnrolment(Base):
    """A one-time token. Only its hash is stored."""

    __tablename__ = "node_enrolments"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str]
    expires_at: Mapped[dt.datetime]
    used_at: Mapped[dt.datetime | None]


class CertificateRequest(Base):
    """Written by the listener, signed by the console. Without a node: the listener's own."""

    __tablename__ = "certificate_requests"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), index=True
    )
    enrolment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("node_enrolments.id", ondelete="CASCADE")
    )
    csr: Mapped[str]
    certificate: Mapped[str | None]
    refused: Mapped[str | None]


# ---------------------------------------------------------------- vault
class Secret(Stamped, Base):
    __tablename__ = "secrets"
    __table_args__ = (
        one_of("kind", SECRET_KINDS),
        CheckConstraint("num_nonnulls(server_id, account_id, setting_key) = 1", name="one_owner"),
    )
    server_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("provider_accounts.id", ondelete="CASCADE"), index=True
    )
    setting_key: Mapped[str | None] = mapped_column(unique=True)
    label: Mapped[str]
    kind: Mapped[str]


class SecretVersion(Base):
    __tablename__ = "secret_versions"
    __table_args__ = (
        UniqueConstraint("secret_id", "version"),
        Index(
            "uq_secret_versions_active",
            "secret_id",
            unique=True,
            postgresql_where=text("burned_at IS NULL"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    secret_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("secrets.id", ondelete="CASCADE"))
    version: Mapped[int]
    ciphertext: Mapped[bytes]
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    burned_at: Mapped[dt.datetime | None]


# ---------------------------------------------------------------- operations
class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict[str, Any]]
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class FxRate(Base):
    __tablename__ = "fx_rates"
    rate_date: Mapped[dt.date] = mapped_column(primary_key=True)
    currency: Mapped[str] = mapped_column(primary_key=True)
    per_eur: Mapped[Decimal] = mapped_column(Numeric(18, 6))


class ReminderSent(Base):
    __tablename__ = "reminders_sent"
    contract_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[dt.date] = mapped_column(primary_key=True)
    mark: Mapped[str] = mapped_column(primary_key=True)  # "14", "3", "1" or "overdue:<date>"
    sent_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class ContainerReminderSent(Base):
    """Keyed by the end date as well, so a renewed container gets its reminders again."""

    __tablename__ = "container_reminders_sent"
    container_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("containers.id", ondelete="CASCADE"), primary_key=True
    )
    expires_at: Mapped[dt.datetime] = mapped_column(primary_key=True)
    mark: Mapped[str] = mapped_column(primary_key=True)  # "7", "3", "1", "grace", "frozen", "ended"
    sent_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_target", "target_type", "target_id"),)
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), index=True)
    actor: Mapped[str]  # the owner's e-mail, or "system"
    action: Mapped[str]
    target_type: Mapped[str | None]
    target_id: Mapped[str | None]
    target_label: Mapped[str | None]
    before: Mapped[dict[str, Any] | None]
    after: Mapped[dict[str, Any] | None]
    ip: Mapped[str | None]
    user_agent: Mapped[str | None]


# ---------------------------------------------------------------- owner sign-in
class User(Stamped, Base):
    __tablename__ = "users"
    __table_args__ = (Index("uq_users_email", text("lower(email)"), unique=True),)
    email: Mapped[str]
    password_hash: Mapped[str]
    totp_sealed: Mapped[bytes]
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    recovery_hashes: Mapped[list[str]] = mapped_column(server_default="{}")


class UserSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    stepup_until: Mapped[dt.datetime | None]
    ip: Mapped[str | None]
    user_agent: Mapped[str | None]


class SetupToken(Base):
    __tablename__ = "setup_tokens"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    expires_at: Mapped[dt.datetime]
    is_reset: Mapped[bool] = mapped_column(server_default="false")
    totp_sealed: Mapped[bytes | None]


class RateLimit(Base):
    __tablename__ = "rate_limits"
    key: Mapped[str] = mapped_column(primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger)
    hits: Mapped[int]
