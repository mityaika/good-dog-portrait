"""store selected print shipping rates

Revision ID: 0008_print_shipping_rates
Revises: 0007_print_checkout
Create Date: 2026-05-19
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0008_print_shipping_rates"
down_revision = "0007_print_checkout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.add_column(sa.Column("shipping_method", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("shipping_method_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("shipping_rate_cents", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("shipping_rate_currency", sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column("shipping_eta_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
        batch_op.add_column(sa.Column("shipping_rate_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))

    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.alter_column("shipping_rate_cents", server_default=None)
        batch_op.alter_column("shipping_eta_json", server_default=None)
        batch_op.alter_column("shipping_rate_json", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.drop_column("shipping_rate_json")
        batch_op.drop_column("shipping_eta_json")
        batch_op.drop_column("shipping_rate_currency")
        batch_op.drop_column("shipping_rate_cents")
        batch_op.drop_column("shipping_method_name")
        batch_op.drop_column("shipping_method")
