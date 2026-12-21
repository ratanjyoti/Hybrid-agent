"""What hosted sandboxes use of the free computing time (ADR 0049)

Revision ID: 8d2c6e1f4a73
Revises: 5b0f4a7d2e91
Create Date: 2026-12-22 00:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2c6e1f4a73"
down_revision: str | None = "5b0f4a7d2e91"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sandbox_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cpu_ms", sa.BigInteger(), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("memory_mb", sa.Integer(), nullable=False),
        sa.Column("egress_bytes", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_sandbox_runs_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sandbox_runs")),
    )
    op.create_index("ix_sandbox_runs_started", "sandbox_runs", ["started_at"])
    op.create_index("ix_sandbox_runs_user_started", "sandbox_runs", ["user_id", "started_at"])


def downgrade() -> None:
    op.drop_table("sandbox_runs")
