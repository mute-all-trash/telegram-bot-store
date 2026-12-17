"""Allow only one active Telegram checkout attempt per payment.

Revision ID: 0008_payment_checkout_lock
Revises: 0007_operational_tables
"""

from alembic import op

revision = "0008_payment_checkout_lock"
down_revision = "0007_operational_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Both 0003 branches created a payment-status CHECK under different names.
    # Drop both: otherwise the older constraint still rejects "processing".
    op.drop_constraint("ck_payments_valid_payment_status", "payments", type_="check")
    op.drop_constraint("ck_payments_valid_status", "payments", type_="check")
    op.create_check_constraint(
        "ck_payments_valid_status",
        "payments",
        "status IN ('pending', 'processing', 'succeeded', 'failed', 'refunded')",
    )


def downgrade() -> None:
    op.execute("UPDATE payments SET status = 'pending' WHERE status = 'processing'")
    op.drop_constraint("ck_payments_valid_status", "payments", type_="check")
    # Restore the constraints created by both 0003 migration branches.
    op.create_check_constraint(
        "ck_payments_valid_payment_status",
        "payments",
        "status IN ('pending', 'succeeded', 'failed', 'refunded')",
    )
    op.create_check_constraint(
        "ck_payments_valid_status",
        "payments",
        "status IN ('pending', 'succeeded', 'failed', 'refunded')",
    )
