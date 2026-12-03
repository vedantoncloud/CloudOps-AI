"""Persist executor invocation claims across workers and process restarts.

Revision ID: 0009_exec_claims
Revises: 0008_lifecycle_action_claims
"""

from alembic import op
import sqlalchemy as sa

# Keep revision identifiers within Alembic's default version_num column width.
revision = "0009_exec_claims"
down_revision = "0008_lifecycle_action_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Multiple app/test workers can observe the same pre-migration revision.
    # IF NOT EXISTS makes this additive DDL safe if another runner wins the
    # table-creation race; Alembic still records the revision normally.
    op.create_table(
        "action_execution_claims",
        sa.Column("action_id", sa.String(length=255), primary_key=True),
        sa.Column("claim_token", sa.String(length=32), nullable=False),
        sa.Column("claimed_at", sa.String(length=40), nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_bin",
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("action_execution_claims")
