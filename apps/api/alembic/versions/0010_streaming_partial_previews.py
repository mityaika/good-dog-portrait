"""support streaming partial previews

Revision ID: 0010_streaming_partial_previews
Revises: 0009_unique_preview_slots
Create Date: 2026-05-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0010_streaming_partial_previews"
down_revision = "0009_unique_preview_slots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("preview_images") as batch_op:
        batch_op.add_column(
            sa.Column("render_status", sa.String(length=32), nullable=False, server_default="ready"),
        )
    with op.batch_alter_table("preview_sets") as batch_op:
        batch_op.add_column(sa.Column("remaining_slots_dispatched_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("preview_sets") as batch_op:
        batch_op.drop_column("remaining_slots_dispatched_at")
    with op.batch_alter_table("preview_images") as batch_op:
        batch_op.drop_column("render_status")
