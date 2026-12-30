"""Node agents: identity, one-time tokens, certificate requests (issue #12)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# The listener for agents runs as "fleet_agent". It is the only process that nodes can reach, so it
# gets what a report needs and nothing else: no vault table, no contracts, no names of customers.
LISTENER = (
    "GRANT USAGE ON SCHEMA public TO fleet_agent",
    "GRANT SELECT ON nodes, node_enrolments, certificate_requests, settings, abuse_exceptions "
    "TO fleet_agent",
    "GRANT SELECT (id, server_id, name) ON containers TO fleet_agent",
    "GRANT UPDATE (cert_serial, cert_until, next_serial, next_until, last_seen_at, "
    "offline_alerted_at, agent_version, facts, observed, updated_at) ON nodes TO fleet_agent",
    "GRANT UPDATE (used_at) ON node_enrolments TO fleet_agent",
    "GRANT INSERT ON certificate_requests TO fleet_agent",
    "GRANT SELECT, INSERT ON usage_samples, abuse_case_events TO fleet_agent",
    "GRANT SELECT, INSERT, UPDATE ON abuse_cases TO fleet_agent",
)


def moment(name: str, *, now: bool = False, empty: bool = True) -> sa.Column:
    default = sa.text("now()") if now else None
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=default, nullable=empty and not now
    )


def key(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    name = op.f(f"fk_{table}_{column}_{target}")
    return sa.ForeignKeyConstraint([column], [f"{target}.id"], name=name, ondelete="CASCADE")


def upgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.create_table(
        "nodes",
        sa.Column("id", sa.UUID(), nullable=False),
        moment("created_at", now=True),
        moment("updated_at", now=True),
        sa.Column("server_id", sa.UUID(), nullable=False),
        sa.Column("cert_serial", sa.Text()),
        moment("cert_until"),
        sa.Column("next_serial", sa.Text()),
        moment("next_until"),
        moment("revoked_at"),
        moment("last_seen_at"),
        moment("offline_alerted_at"),
        sa.Column("agent_version", sa.Text()),
        sa.Column("facts", jsonb),
        sa.Column("observed", jsonb),
        key("nodes", "server_id", "servers"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nodes")),
        sa.UniqueConstraint("server_id", name=op.f("uq_nodes_server_id")),
        sa.UniqueConstraint("cert_serial", name=op.f("uq_nodes_cert_serial")),
        sa.UniqueConstraint("next_serial", name=op.f("uq_nodes_next_serial")),
    )
    op.create_table(
        "node_enrolments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("node_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        moment("expires_at", empty=False),
        moment("used_at"),
        key("node_enrolments", "node_id", "nodes"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_node_enrolments")),
    )
    op.create_index(op.f("ix_node_enrolments_node_id"), "node_enrolments", ["node_id"])
    op.create_table(
        "certificate_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        moment("created_at", now=True),
        sa.Column("node_id", sa.UUID()),
        sa.Column("enrolment_id", sa.UUID()),
        sa.Column("csr", sa.Text(), nullable=False),
        sa.Column("certificate", sa.Text()),
        sa.Column("refused", sa.Text()),
        key("certificate_requests", "node_id", "nodes"),
        key("certificate_requests", "enrolment_id", "node_enrolments"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_certificate_requests")),
    )
    op.create_index(op.f("ix_certificate_requests_node_id"), "certificate_requests", ["node_id"])
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON nodes, node_enrolments, certificate_requests "
        "TO fleet_app"
    )
    for statement in LISTENER:
        op.execute(statement)


def downgrade() -> None:
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM fleet_agent")
    op.execute("REVOKE SELECT (id, server_id, name) ON containers FROM fleet_agent")
    op.execute("REVOKE USAGE ON SCHEMA public FROM fleet_agent")
    for table in ("certificate_requests", "node_enrolments", "nodes"):
        op.drop_table(table)
