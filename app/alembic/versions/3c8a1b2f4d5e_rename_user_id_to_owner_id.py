"""
rename user_id to owner_id.

Revision ID: 3c8a1b2f4d5e
Revises: bea754e2e080
Create Date: 2026-06-09 17:55:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "3c8a1b2f4d5e"
down_revision: str | Sequence[str] | None = "bea754e2e080"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Rename user_id column to owner_id."""
    with op.batch_alter_table("transaction", recreate="always") as batch_op:
        batch_op.alter_column("user_id", new_column_name="owner_id")


def downgrade() -> None:
    """Revert owner_id column back to user_id."""
    with op.batch_alter_table("transaction", recreate="always") as batch_op:
        batch_op.alter_column("owner_id", new_column_name="user_id")
