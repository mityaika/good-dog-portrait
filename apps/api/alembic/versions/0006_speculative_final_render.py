"""support speculative final rendering

Revision ID: 0006_speculative_final_render
Revises: 0005_preview_shares
Create Date: 2026-04-29
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0006_speculative_final_render"
down_revision = "0005_preview_shares"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(sa.Column("speculative_render_expires_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("final_renders") as batch_op:
        batch_op.add_column(sa.Column("delivery_email_sent_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("final_renders") as batch_op:
        batch_op.drop_column("delivery_email_sent_at")
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_column("speculative_render_expires_at")
