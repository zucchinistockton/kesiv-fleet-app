"""What containers take right now, and the traffic of a server by day."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("usage", postgresql.JSONB()))
    op.create_table(
        "server_days",
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("rx", sa.BigInteger(), nullable=False),
        sa.Column("tx", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="CASCADE",
            name=op.f("fk_server_days_server_id_servers"),
        ),
        sa.PrimaryKeyConstraint("server_id", "day", name=op.f("pk_server_days")),
    )  # fmt: skip
    op.execute("GRANT UPDATE (usage) ON nodes TO fleet_agent")
    op.execute("GRANT SELECT, INSERT, UPDATE ON server_days TO fleet_agent")
    op.execute("GRANT SELECT ON server_days TO fleet_app")


def downgrade() -> None:
    op.drop_table("server_days")
    op.drop_column("nodes", "usage")
