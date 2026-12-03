"""Persist executor invocation claims across workers and process restarts.

Revision ID: 0009_durable_action_execution_claims
Revises: 0008_lifecycle_action_claims
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_durable_action_execution_claims"
down_revision = "0008_lifecycle_action_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "action_execution_claims",
        sa.Column("action_id", sa.String(length=255), primary_key=True),
        sa.Column("claim_token", sa.String(length=32), nullable=False),
        sa.Column("claimed_at", sa.String(length=40), nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_bin",
    )


def downgrade() -> None:
    op.drop_table("action_execution_claims")
