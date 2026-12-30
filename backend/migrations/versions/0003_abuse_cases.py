"""Measurements, abuse cases, their history and exceptions (issue #25)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

MEASURED = ("scan_hosts", "scan_ports", "smtp", "smtp_submission", "flood", "connections",
            "traffic", "cpu", "memory", "disk", "report")  # fmt: skip


def any_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def moment(name: str, *, now: bool = False, empty: bool = False) -> sa.Column:
    default = sa.text("now()") if now else None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=empty)


def key(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    name = op.f(f"fk_{table}_{column}_{target}")
    return sa.ForeignKeyConstraint([column], [f"{target}.id"], name=name, ondelete=ondelete)


def upgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.create_table(
        "usage_samples",
        sa.Column("container_id", sa.UUID(), nullable=False),
        moment("minute"),
        sa.Column("tx", sa.BigInteger(), nullable=False),
        sa.Column("rx", sa.BigInteger(), nullable=False),
        sa.Column("data", jsonb, nullable=False),
        key("usage_samples", "container_id", "containers", "CASCADE"),
        sa.PrimaryKeyConstraint("container_id", "minute", name=op.f("pk_usage_samples")),
    )
    op.create_index(op.f("ix_usage_samples_minute"), "usage_samples", ["minute"])
    op.create_table(
        "abuse_cases",
        sa.Column("id", sa.UUID(), nullable=False),
        moment("created_at", now=True),
        moment("updated_at", now=True),
        sa.Column("server_id", sa.UUID(), nullable=False),
        sa.Column("container_id", sa.UUID()),
        sa.Column("name", sa.Text()),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), server_default="open", nullable=False),
        sa.Column("port", sa.Integer()),
        sa.Column("evidence", jsonb, nullable=False),
        sa.Column("signals", sa.Integer(), server_default="1", nullable=False),
        moment("opened_at"),
        moment("last_seen_at"),
        moment("alerted_at", empty=True),
        sa.CheckConstraint(any_of("rule", MEASURED), name=op.f("ck_abuse_cases_rule")),
        sa.CheckConstraint(
            any_of("level", ("low", "medium", "high", "critical")),
            name=op.f("ck_abuse_cases_level"),
        ),
        sa.CheckConstraint(
            any_of("state", ("open", "watching", "confirmed", "appealed", "dismissed", "closed")),
            name=op.f("ck_abuse_cases_state"),
        ),
        key("abuse_cases", "server_id", "servers", "CASCADE"),
        key("abuse_cases", "container_id", "containers", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_abuse_cases")),
    )
    op.create_index(op.f("ix_abuse_cases_server_id"), "abuse_cases", ["server_id"])
    op.create_index(op.f("ix_abuse_cases_container_id"), "abuse_cases", ["container_id"])
    op.create_index(
        "uq_abuse_cases_open",
        "abuse_cases",
        ["container_id", "rule"],
        unique=True,
        postgresql_where=sa.text("state NOT IN ('dismissed', 'closed') AND rule <> 'report'"),
    )
    op.create_table(
        "abuse_case_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        moment("at", now=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("before", sa.Text()),
        sa.Column("after", sa.Text()),
        sa.Column("text", sa.Text()),
        sa.Column("data", jsonb),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.CheckConstraint(
            any_of("kind", ("signal", "state", "note", "appeal", "answer")),
            name=op.f("ck_abuse_case_events_kind"),
        ),
        key("abuse_case_events", "case_id", "abuse_cases", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_abuse_case_events")),
    )
    op.create_index(op.f("ix_abuse_case_events_case_id"), "abuse_case_events", ["case_id"])
    op.create_table(
        "abuse_exceptions",
        sa.Column("id", sa.UUID(), nullable=False),
        moment("created_at", now=True),
        sa.Column("container_id", sa.UUID(), nullable=False),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("port", sa.Integer()),
        sa.Column("reason", sa.Text(), nullable=False),
        moment("until"),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.CheckConstraint(any_of("rule", MEASURED), name=op.f("ck_abuse_exceptions_rule")),
        key("abuse_exceptions", "container_id", "containers", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_abuse_exceptions")),
    )
    op.create_index(op.f("ix_abuse_exceptions_container_id"), "abuse_exceptions", ["container_id"])
    # Measurements are never changed, a case is never deleted, its history is only added to.
    op.execute("GRANT SELECT, INSERT, DELETE ON usage_samples TO fleet_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON abuse_cases TO fleet_app")
    op.execute("GRANT SELECT, INSERT ON abuse_case_events TO fleet_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON abuse_exceptions TO fleet_app")


def downgrade() -> None:
    for table in ("abuse_exceptions", "abuse_case_events", "abuse_cases", "usage_samples"):
        op.drop_table(table)
