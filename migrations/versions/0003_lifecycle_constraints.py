"""Constrain order, payment and reservation lifecycle states.

Revision ID: 0003_lifecycle_constraints
Revises: 0002_carts
"""

from alembic import op

revision = "0003_lifecycle_constraints"
down_revision = "0002_carts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_orders_valid_order_status",
        "orders",
        "status IN ('awaiting_payment', 'paid', 'processing', 'shipped', "
        "'delivered', 'cancelled', 'expired', 'payment_review')",
    )
    op.create_check_constraint(
        "ck_payments_valid_payment_status",
        "payments",
        "status IN ('pending', 'succeeded', 'failed', 'refunded')",
    )
    op.create_check_constraint(
        "ck_inventory_reservations_valid_reservation_status",
        "inventory_reservations",
        "status IN ('active', 'expired', 'consumed')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_inventory_reservations_valid_reservation_status",
        "inventory_reservations",
        type_="check",
    )
    op.drop_constraint(
        "ck_payments_valid_payment_status",
        "payments",
        type_="check",
    )
    op.drop_constraint(
        "ck_orders_valid_order_status",
        "orders",
        type_="check",
    )
