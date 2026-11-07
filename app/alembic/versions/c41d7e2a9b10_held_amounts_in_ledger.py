"""
Held amounts in the ledger (docs/finance/HELD_LEDGER_2026-11.md).

Adds four columns to `transaction`. All are additive with defaults, so the
previous code keeps working against the new schema (rollback = old image).
Existing rows become kind "transfer", held_change 0 and held NULL (nothing
held); the service fills rows for existing active holds at startup.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c41d7e2a9b10"
down_revision: str | Sequence[str] | None = "a7f3c2d91e04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add kind, hold_id, held_change and held."""
    op.add_column(
        "transaction",
        sa.Column("kind", sa.String(), nullable=False, server_default="transfer"),
    )
    op.add_column("transaction", sa.Column("hold_id", sa.String(), nullable=True))
    op.add_column(
        "transaction",
        sa.Column("held_change", sa.Numeric(), nullable=False, server_default="0"),
    )
    op.add_column("transaction", sa.Column("held", sa.Numeric(), nullable=True))
    op.create_index("ix_transaction_kind", "transaction", ["kind"])
    op.create_index("ix_transaction_hold_id", "transaction", ["hold_id"])


def downgrade() -> None:
    """Drop the held columns."""
    op.drop_index("ix_transaction_hold_id", table_name="transaction")
    op.drop_index("ix_transaction_kind", table_name="transaction")
    op.drop_column("transaction", "held")
    op.drop_column("transaction", "held_change")
    op.drop_column("transaction", "hold_id")
    op.drop_column("transaction", "kind")
