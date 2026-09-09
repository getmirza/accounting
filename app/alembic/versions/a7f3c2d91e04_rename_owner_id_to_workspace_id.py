"""Rename transaction.owner_id to workspace_id."""

from collections.abc import Sequence

from alembic import op

revision: str = "a7f3c2d91e04"
down_revision: str | Sequence[str] | None = "3c8a1b2f4d5e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Rename owner_id column to workspace_id on transaction."""
    with op.batch_alter_table("transaction", recreate="always") as batch_op:
        batch_op.alter_column("owner_id", new_column_name="workspace_id")


def downgrade() -> None:
    """Revert workspace_id column back to owner_id."""
    with op.batch_alter_table("transaction", recreate="always") as batch_op:
        batch_op.alter_column("workspace_id", new_column_name="owner_id")
