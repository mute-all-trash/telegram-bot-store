"""Merge the payment-state and admin-audit migration branches.

Revision ID: 0005_merge_heads
Revises: 0003_payment_states, 0004_admin_audit_logs
"""

revision = "0005_merge_heads"
down_revision = ("0003_payment_states", "0004_admin_audit_logs")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
