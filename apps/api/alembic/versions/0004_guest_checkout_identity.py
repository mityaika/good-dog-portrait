"""support guest checkout identity

Revision ID: 0004_guest_checkout_identity
Revises: 0003_preview_error_message
Create Date: 2026-04-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0004_guest_checkout_identity"
down_revision = "0003_preview_error_message"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch_op:
        batch_op.alter_column("user_id", existing_type=sa.String(length=32), nullable=True)
        batch_op.add_column(sa.Column("customer_email", sa.String(length=320), nullable=True))
        batch_op.add_column(sa.Column("checkout_return_token_hash", sa.String(length=128), nullable=True))
    op.create_index("ix_orders_customer_email", "orders", ["customer_email"])


def downgrade() -> None:
    op.drop_index("ix_orders_customer_email", table_name="orders")
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_column("checkout_return_token_hash")
        batch_op.drop_column("customer_email")
        batch_op.alter_column("user_id", existing_type=sa.String(length=32), nullable=False)
