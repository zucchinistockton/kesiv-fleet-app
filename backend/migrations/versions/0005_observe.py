"""Since when a container's record and its server agree (issue #14)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("containers", sa.Column("agrees_since", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("containers", "agrees_since")
