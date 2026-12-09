"""session history summary (ADR 0010)

Revision ID: 7c1e2b9d0a10
Revises: 45ae5a606de4
Create Date: 2026-12-09 11:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7c1e2b9d0a10"
down_revision: str | None = "45ae5a606de4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("history_summary", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("history_summary_until", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "history_summary_until")
    op.drop_column("sessions", "history_summary")
