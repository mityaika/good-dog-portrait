"""add preview error message

Revision ID: 0003_preview_error_message
Revises: 0002_preview_presentation
Create Date: 2026-04-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0003_preview_error_message"
down_revision = "0002_preview_presentation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("preview_sets", sa.Column("error_message", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("preview_sets", "error_message")
