"""Persist globally unique lifecycle action ownership claims.

Revision ID: 0008_lifecycle_action_claims
Revises: 0007_shared_rate_limit_counters
"""

from alembic import op
import sqlalchemy as sa

revision = "0008_lifecycle_action_claims"
down_revision = "0007_shared_rate_limit_counters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lifecycle_action_claims",
        sa.Column("action_id", sa.String(length=255), primary_key=True),
        sa.Column("scope", sa.String(length=255), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_bin",
    )


def downgrade() -> None:
    op.drop_table("lifecycle_action_claims")
