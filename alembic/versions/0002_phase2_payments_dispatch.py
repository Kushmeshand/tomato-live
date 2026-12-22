"""Phase 2: webhook_events, rider_offers, outbox_events, and order dispatch fields.

Revision ID: 0002_phase2_payments_dispatch
Revises: 0001_initial_schema
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_phase2_payments_dispatch"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    # 1. Extend orders with dispatch metadata
    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(
            sa.Column("dispatch_attempts", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True))

    # 2. webhook_events (idempotent webhook processing + audit log)
    op.create_table(
        "webhook_events",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PROCESSED",
                "IGNORED",
                "REJECTED",
                name="webhook_event_status",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("processing_note", sa.String(length=500), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_webhook_events_order_id_orders",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_events"),
    )
    op.create_index("ix_webhook_events_event_id", "webhook_events", ["event_id"], unique=True)
    op.create_index("ix_webhook_events_event_type", "webhook_events", ["event_type"], unique=False)
    op.create_index("ix_webhook_events_order_id", "webhook_events", ["order_id"], unique=False)

    # 3. rider_offers (with partial unique indexes for concurrency safety)
    op.create_table(
        "rider_offers",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("rider_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACCEPTED",
                "REJECTED",
                "EXPIRED",
                name="offer_status",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("distance_km", sa.Float(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_rider_offers_order_id_orders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"],
            ["riders.id"],
            name="fk_rider_offers_rider_id_riders",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_rider_offers"),
    )
    op.create_index("ix_rider_offers_order_id", "rider_offers", ["order_id"], unique=False)
    op.create_index("ix_rider_offers_rider_id", "rider_offers", ["rider_id"], unique=False)
    op.create_index("ix_rider_offers_status", "rider_offers", ["status"], unique=False)
    op.create_index("ix_rider_offers_expires_at", "rider_offers", ["expires_at"], unique=False)
    op.create_index(
        "ix_rider_offers_rider_status_expires",
        "rider_offers",
        ["rider_id", "status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_rider_offers_status_expires",
        "rider_offers",
        ["status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "uq_rider_offers_one_accepted_per_order",
        "rider_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACCEPTED'"),
        sqlite_where=sa.text("status = 'ACCEPTED'"),
    )
    op.create_index(
        "uq_rider_offers_one_pending_per_order",
        "rider_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
        sqlite_where=sa.text("status = 'PENDING'"),
    )

    # 4. outbox_events (transactional outbox for reliable dispatch job publishing)
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("aggregate_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=160), nullable=True),
        sa.Column("payload", JSON_VARIANT, nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "PUBLISHED",
                "FAILED",
                name="outbox_status",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_outbox_events"),
        sa.UniqueConstraint("dedupe_key", name="uq_outbox_events_dedupe_key"),
    )
    op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"], unique=False)
    op.create_index("ix_outbox_events_event_type", "outbox_events", ["event_type"], unique=False)
    op.create_index("ix_outbox_events_status", "outbox_events", ["status"], unique=False)
    op.create_index("ix_outbox_status_created_at", "outbox_events", ["status", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_table("outbox_events")
    op.drop_table("rider_offers")
    op.drop_table("webhook_events")
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_column("assigned_at")
        batch_op.drop_column("dispatch_attempts")
