"""Several Apple accounts per user; API keys bound to one of them.

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "apple_sessions_new",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blob", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "account_id"),
    )
    # Existing sessions become account 1; their blobs are not re-encrypted.
    op.execute(
        "INSERT INTO apple_sessions_new (user_id, account_id, name, created_at, blob, updated_at) "
        "SELECT user_id, 1, 'Account 1', COALESCE(updated_at, CURRENT_TIMESTAMP), blob, "
        "COALESCE(updated_at, CURRENT_TIMESTAMP) FROM apple_sessions"
    )
    op.drop_table("apple_sessions")
    op.rename_table("apple_sessions_new", "apple_sessions")
    op.add_column("api_keys", sa.Column("account_id", sa.Integer(), nullable=False, server_default="1"))


def downgrade() -> None:
    # Only account 1 fits the old shape; other accounts and their keys are dropped.
    op.execute("DELETE FROM api_keys WHERE account_id <> 1")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("account_id")
    op.create_table(
        "apple_sessions_old",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("blob", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        "INSERT INTO apple_sessions_old (user_id, blob, updated_at) "
        "SELECT user_id, blob, updated_at FROM apple_sessions WHERE account_id = 1"
    )
    op.drop_table("apple_sessions")
    op.rename_table("apple_sessions_old", "apple_sessions")
