"""enforce unique preview slots

Revision ID: 0009_unique_preview_slots
Revises: 0008_print_shipping_rates
Create Date: 2026-05-28
"""

from __future__ import annotations

from alembic import op

revision = "0009_unique_preview_slots"
down_revision = "0008_print_shipping_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("preview_images") as batch_op:
        batch_op.create_unique_constraint("uq_preview_images_set_slot", ["preview_set_id", "slot_index"])


def downgrade() -> None:
    with op.batch_alter_table("preview_images") as batch_op:
        batch_op.drop_constraint("uq_preview_images_set_slot", type_="unique")
