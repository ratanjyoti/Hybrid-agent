"""Visitor accounts (ADR 0047)

`users.is_admin` tells the admin from people who signed up. Every account that exists now was made from ADMIN_EMAIL, so
they all start as admins; at the next start the app keeps the current one and locks the others, as it did before.
`llm_calls.user_id` holds who spent the money, filled in here from the project's owner where the project still exists.

Revision ID: 5b0f4a7d2e91
Revises: 3f6338bec6cb
Create Date: 2026-12-21 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5b0f4a7d2e91"
down_revision: str | None = "3f6338bec6cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("is_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.execute("UPDATE users SET is_admin = true")
    op.add_column("llm_calls", sa.Column("user_id", sa.String(length=26), nullable=True))
    op.create_foreign_key(
        op.f("fk_llm_calls_user_id_users"), "llm_calls", "users", ["user_id"], ["id"], ondelete="SET NULL"
    )
    op.execute("UPDATE llm_calls c SET user_id = p.owner_id FROM projects p WHERE p.id = c.project_id")
    op.create_index("ix_llm_calls_user_created", "llm_calls", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_llm_calls_user_created", table_name="llm_calls")
    op.drop_constraint(op.f("fk_llm_calls_user_id_users"), "llm_calls", type_="foreignkey")
    op.drop_column("llm_calls", "user_id")
    # People who signed up would become admins' equals without the column: lock them out instead.
    op.execute("UPDATE users SET password_hash = '!' WHERE NOT is_admin")
    op.drop_column("users", "is_admin")
