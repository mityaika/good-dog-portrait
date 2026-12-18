"""extend print orders for checkout and fulfillment

Revision ID: 0007_print_checkout
Revises: 0006_speculative_final_render
Create Date: 2026-05-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0007_print_checkout"
down_revision = "0006_speculative_final_render"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.add_column(sa.Column("provider_variant_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("provider_store_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("stripe_session_id", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("payment_status", sa.String(length=32), nullable=False, server_default="pending"))
        batch_op.add_column(sa.Column("retail_amount_cents", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("hd_credit_amount_cents", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("charged_amount_cents", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("shipping_country", sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column("recipient_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
        batch_op.add_column(sa.Column("print_asset_path", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("provider_error_message", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("tracking_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
        batch_op.add_column(sa.Column("checkout_return_token_hash", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("checkout_url", sa.String(length=1024), nullable=True))
    op.create_index("ix_print_orders_stripe_session_id", "print_orders", ["stripe_session_id"])

    op.execute("UPDATE print_orders SET payment_status = 'paid' WHERE payment_status IS NULL")
    op.execute("UPDATE print_orders SET retail_amount_cents = 0 WHERE retail_amount_cents IS NULL")
    op.execute("UPDATE print_orders SET hd_credit_amount_cents = 0 WHERE hd_credit_amount_cents IS NULL")
    op.execute("UPDATE print_orders SET charged_amount_cents = 0 WHERE charged_amount_cents IS NULL")

    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.alter_column("payment_status", server_default=None)
        batch_op.alter_column("retail_amount_cents", server_default=None)
        batch_op.alter_column("hd_credit_amount_cents", server_default=None)
        batch_op.alter_column("charged_amount_cents", server_default=None)
        batch_op.alter_column("recipient_json", server_default=None)
        batch_op.alter_column("tracking_json", server_default=None)


def downgrade() -> None:
    op.drop_index("ix_print_orders_stripe_session_id", table_name="print_orders")
    with op.batch_alter_table("print_orders") as batch_op:
        batch_op.drop_column("checkout_url")
        batch_op.drop_column("checkout_return_token_hash")
        batch_op.drop_column("tracking_json")
        batch_op.drop_column("provider_error_message")
        batch_op.drop_column("print_asset_path")
        batch_op.drop_column("recipient_json")
        batch_op.drop_column("shipping_country")
        batch_op.drop_column("charged_amount_cents")
        batch_op.drop_column("hd_credit_amount_cents")
        batch_op.drop_column("retail_amount_cents")
        batch_op.drop_column("payment_status")
        batch_op.drop_column("stripe_session_id")
        batch_op.drop_column("provider_store_id")
        batch_op.drop_column("provider_variant_id")
