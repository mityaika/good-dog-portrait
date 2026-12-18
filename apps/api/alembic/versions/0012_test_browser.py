"""Persist browser test classification for uploads, previews, and metrics."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0012_test_browser"
down_revision = "0011_preview_slot_failures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("uploads", "preview_sets", "audit_logs"):
        op.add_column(table, sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    for table in ("audit_logs", "preview_sets", "uploads"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("is_test")
