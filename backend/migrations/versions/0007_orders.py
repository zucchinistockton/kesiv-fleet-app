"""Orders for containers, and deletions that wait."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("containers", sa.Column("delete_at", sa.DateTime(timezone=True)))
    op.create_table(
        "container_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("container", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("args", postgresql.JSONB(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), server_default="waiting", nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('waiting', 'sent', 'done', 'failed', 'expired', 'unknown')",
            name=op.f("ck_container_orders_state"),
        ),
        sa.ForeignKeyConstraint(
            ["node_id"], ["nodes.id"], ondelete="CASCADE",
            name=op.f("fk_container_orders_node_id_nodes"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_container_orders")),
    )  # fmt: skip
    op.create_index("ix_container_orders_node_id_state", "container_orders", ["node_id", "state"])
    # The listener hands orders out and notes the answer. It cannot write one.
    op.execute("GRANT SELECT ON container_orders TO fleet_agent")
    op.execute(
        "GRANT UPDATE (state, error, sent_at, finished_at) ON container_orders TO fleet_agent"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON container_orders TO fleet_app")


def downgrade() -> None:
    op.drop_table("container_orders")
    op.drop_column("containers", "delete_at")
