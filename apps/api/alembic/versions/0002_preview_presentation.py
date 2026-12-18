"""add preview presentation

Revision ID: 0002_preview_presentation
Revises: 0001_initial
Create Date: 2026-04-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0002_preview_presentation"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "preview_sets",
        sa.Column("presentation", sa.String(length=16), nullable=False, server_default="neutral"),
    )


def downgrade() -> None:
    op.drop_column("preview_sets", "presentation")
