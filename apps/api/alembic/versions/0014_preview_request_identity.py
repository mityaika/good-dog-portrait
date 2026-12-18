"""Persist browser-scoped logical preview requests for safe connection recovery."""

import sqlalchemy as sa

from alembic import op

revision = "0014_preview_request_identity"
down_revision = "0013_merge_audit_test_browser"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("preview_reservations") as batch:
        batch.add_column(sa.Column("request_key", sa.String(64), nullable=True))
        batch.add_column(sa.Column("request_fingerprint", sa.String(64), nullable=True))
        batch.create_unique_constraint("uq_preview_reservation_request", ["request_key"])


def downgrade() -> None:
    with op.batch_alter_table("preview_reservations") as batch:
        batch.drop_constraint("uq_preview_reservation_request", type_="unique")
        batch.drop_column("request_fingerprint")
        batch.drop_column("request_key")
