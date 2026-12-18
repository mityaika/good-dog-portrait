"""Retryable webhook receipts and atomic preview quota accounting.

Revision ID: 0011_webhooks_and_quotas
Revises: 0010_streaming_partial_previews
"""

import sqlalchemy as sa

from alembic import op

revision = "0011_webhooks_and_quotas"
down_revision = "0010_streaming_partial_previews"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("uploads", sa.Column("browser_id", sa.String(64), nullable=True))
    op.create_index("ix_uploads_browser_id", "uploads", ["browser_id"])
    with op.batch_alter_table("webhooks") as batch:
        batch.add_column(sa.Column("state", sa.String(16), nullable=False, server_default="legacy"))
        batch.add_column(sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("claim_token", sa.String(64), nullable=True))
        batch.add_column(sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("error_code", sa.String(64), nullable=True))
        batch.add_column(sa.Column("received_at", sa.DateTime(timezone=True), nullable=True))
        batch.alter_column("processed_at", existing_type=sa.DateTime(timezone=True), nullable=True)
    op.execute("UPDATE webhooks SET received_at = processed_at, processed_at = NULL")
    with op.batch_alter_table("webhooks") as batch:
        batch.alter_column("received_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        batch.alter_column("state", existing_type=sa.String(16), server_default="received")
    op.create_table(
        "preview_quotas",
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "preview_reservations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("preview_set_id", sa.String(32), sa.ForeignKey("preview_sets.id"), nullable=True, unique=True),
        sa.Column("upload_id", sa.String(32), sa.ForeignKey("uploads.id"), nullable=False),
        sa.Column("browser_id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("counter_keys", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for name in ("upload_id", "browser_id", "user_id", "day"):
        op.create_index(f"ix_preview_reservations_{name}", "preview_reservations", [name])


def downgrade():
    op.drop_table("preview_reservations")
    op.drop_table("preview_quotas")
    op.drop_index("ix_uploads_browser_id", table_name="uploads")
    op.drop_column("uploads", "browser_id")
    # Preserve the receipt time when rolling back; old code has no completion semantics.
    op.execute("UPDATE webhooks SET processed_at = COALESCE(processed_at, received_at)")
    with op.batch_alter_table("webhooks") as batch:
        batch.alter_column("processed_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        for name in ("state", "attempts", "claim_token", "lease_until", "error_code", "received_at"):
            batch.drop_column(name)
