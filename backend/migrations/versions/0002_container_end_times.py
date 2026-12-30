"""Containers end at a time, not on a day; their history and their reminders (issue #9)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# In the owner's time zone; UTC until the preferences have been saved once.
# A day without an hour meant "until the end of that day".
TO_TIME = """UPDATE containers SET expires_at = (expires_on + time '23:59:59') AT TIME ZONE
    coalesce((SELECT value->>'timezone' FROM settings WHERE key = 'prefs'), 'UTC')"""
TO_DAY = """UPDATE containers SET expires_on = (expires_at AT TIME ZONE
    coalesce((SELECT value->>'timezone' FROM settings WHERE key = 'prefs'), 'UTC'))::date"""


def upgrade() -> None:
    op.add_column("containers", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.execute(TO_TIME)
    op.drop_column("containers", "expires_on")
    op.add_column("containers", sa.Column("expires_source", sa.Text()))
    op.add_column(
        "containers", sa.Column("cycle", sa.Text(), server_default="none", nullable=False)
    )
    op.add_column("containers", sa.Column("anchor_day", sa.SmallInteger()))
    op.add_column(
        "containers",
        sa.Column("auto_renew", sa.Boolean(), server_default="false", nullable=False),
    )
    for name, rule in (
        ("cycle", "cycle IN ('none', 'monthly', 'quarterly', 'semiannual', 'annual')"),
        (
            "expires_source",
            "expires_source IN ('order', 'purchase_record', 'container_created', 'owner_set')",
        ),
        ("anchor_day", "anchor_day BETWEEN 1 AND 31"),
    ):
        op.create_check_constraint(op.f(f"ck_containers_{name}"), "containers", rule)
    op.create_index("ix_containers_expires_at", "containers", ["expires_at"])

    op.create_table(
        "container_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("server_id", sa.UUID(), nullable=False),
        sa.Column("container_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("automatic", sa.Boolean(), server_default="false", nullable=False),
        sa.CheckConstraint(
            "kind IN ('created', 'renewed', 'auto_renewed', 'frozen', 'unfrozen', 'modified', "
            "'deleted')",
            name=op.f("ck_container_events_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["server_id"],
            ["servers.id"],
            name=op.f("fk_container_events_server_id_servers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_container_events")),
    )
    op.create_index(op.f("ix_container_events_server_id"), "container_events", ["server_id"])
    op.create_index(op.f("ix_container_events_container_id"), "container_events", ["container_id"])
    op.create_table(
        "container_reminders_sent",
        sa.Column("container_id", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mark", sa.Text(), nullable=False),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["container_id"],
            ["containers.id"],
            name=op.f("fk_container_reminders_sent_container_id_containers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "container_id", "expires_at", "mark", name=op.f("pk_container_reminders_sent")
        ),
    )
    # History can only be added to, like contract_events.
    op.execute("GRANT SELECT, INSERT ON container_events TO fleet_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON container_reminders_sent TO fleet_app")


def downgrade() -> None:
    op.drop_table("container_reminders_sent")
    op.drop_table("container_events")
    op.add_column("containers", sa.Column("expires_on", sa.Date()))
    op.execute(TO_DAY)
    op.drop_index("ix_containers_expires_at", table_name="containers")
    for column in ("expires_at", "expires_source", "cycle", "anchor_day", "auto_renew"):
        op.drop_column("containers", column)
