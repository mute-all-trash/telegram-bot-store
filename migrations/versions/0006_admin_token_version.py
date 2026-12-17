"""Track administrator token versions so password and role changes revoke sessions.

Revision ID: 0006_admin_token_version
Revises: 0005_merge_heads
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_admin_token_version"
down_revision = "0005_merge_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "admin_users",
        sa.Column("token_version", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("admin_users", "token_version")
