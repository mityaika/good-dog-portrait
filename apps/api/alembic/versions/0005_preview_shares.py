"""add preview share links

Revision ID: 0005_preview_shares
Revises: 0004_guest_checkout_identity
Create Date: 2026-04-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0005_preview_shares"
down_revision = "0004_guest_checkout_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preview_shares",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("preview_image_id", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=48), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["preview_image_id"], ["preview_images.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("preview_image_id"),
    )
    op.create_index("ix_preview_shares_slug", "preview_shares", ["slug"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_preview_shares_slug", table_name="preview_shares")
    op.drop_table("preview_shares")
