"""llm_calls outlive their run and session (ADR 0042)

Deleting a session or project used to cascade into `llm_calls`, so past spend vanished from Usage and from the monthly
budget. The two foreign keys now clear the link instead (ON DELETE SET NULL), and `run_id` may be empty. Existing rows
keep their values: only the constraints change.

Downgrade restores CASCADE and NOT NULL. Rows whose run was deleted meanwhile cannot satisfy NOT NULL, so it deletes
them, as the old cascade would have.

Revision ID: 3f6338bec6cb
Revises: 7c1e2b9d0a10
Create Date: 2026-12-14 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f6338bec6cb"
down_revision: str | None = "7c1e2b9d0a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FKS = (("run_id", "runs"), ("session_id", "sessions"))


def _relink(ondelete: str) -> None:
    for column, target in FKS:
        name = op.f(f"fk_llm_calls_{column}_{target}")
        op.drop_constraint(name, "llm_calls", type_="foreignkey")
        op.create_foreign_key(name, "llm_calls", target, [column], ["id"], ondelete=ondelete)


def upgrade() -> None:
    op.alter_column("llm_calls", "run_id", existing_type=sa.String(length=26), nullable=True)
    _relink("SET NULL")


def downgrade() -> None:
    _relink("CASCADE")
    op.execute("DELETE FROM llm_calls WHERE run_id IS NULL")
    op.alter_column("llm_calls", "run_id", existing_type=sa.String(length=26), nullable=False)
