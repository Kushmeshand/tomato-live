"""Phase 4: add next_retry_at column to outbox_events for exponential backoff & dead-lettering.

Revision ID: 0003_outbox_retry_fields
Revises: 0002_phase2_payments_dispatch
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_outbox_retry_fields"
down_revision: str | None = "0002_phase2_payments_dispatch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("outbox_events") as batch_op:
        batch_op.add_column(sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("outbox_events") as batch_op:
        batch_op.drop_column("next_retry_at")
