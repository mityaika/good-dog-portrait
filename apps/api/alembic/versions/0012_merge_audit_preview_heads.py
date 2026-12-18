"""Join audit reliability and deployed preview-slot failure migrations.

Revision ID: 0012_merge_audit_preview_heads
Revises: 0011_webhooks_and_quotas, 0011_preview_slot_failures
"""

revision = "0012_merge_audit_preview_heads"
down_revision = ("0011_webhooks_and_quotas", "0011_preview_slot_failures")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Alembic applies whichever parent is missing before joining the branches.
    pass


def downgrade() -> None:
    # Splitting the heads changes no data; parent downgrades remain explicit.
    pass
