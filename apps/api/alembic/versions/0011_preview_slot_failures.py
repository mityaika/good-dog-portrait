"""Track failed preview slots without ending other running slots.

Revision ID: 0011_preview_slot_failures
Revises: 0010_streaming_partial_previews
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0011_preview_slot_failures"
down_revision = "0010_streaming_partial_previews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("preview_sets") as batch_op:
        batch_op.add_column(sa.Column("failed_slot_indexes", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("preview_sets") as batch_op:
        batch_op.drop_column("failed_slot_indexes")
