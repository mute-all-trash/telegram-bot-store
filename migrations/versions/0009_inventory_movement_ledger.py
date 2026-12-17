"""Create append-only inventory movement ledger.

Revision ID: 0009_inventory_movement_ledger
Revises: 0008_payment_checkout_lock
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_inventory_movement_ledger"
down_revision = "0008_payment_checkout_lock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_movements",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("movement_number", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reservation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("admin_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("movement_type", sa.String(length=40), nullable=False),
        sa.Column("quantity_delta", sa.Integer(), nullable=False),
        sa.Column("quantity_after", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=180), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("quantity_delta <> 0", name="ck_inventory_movements_nonzero_quantity_delta"),
        sa.CheckConstraint("quantity_after >= 0", name="ck_inventory_movements_nonnegative_quantity_after"),
        sa.CheckConstraint(
            "movement_type IN ('opening_balance', 'order_reserved', 'reservation_released', "
            "'payment_review_reacquired', 'payment_review_refund_restocked', 'admin_adjustment')",
            name="ck_inventory_movements_valid_inventory_movement_type",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT",
                                name="fk_inventory_movements_product_id_products"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT",
                                name="fk_inventory_movements_order_id_orders"),
        sa.ForeignKeyConstraint(["reservation_id"], ["inventory_reservations.id"], ondelete="RESTRICT",
                                name="fk_inventory_movements_reservation_id_inventory_reservations"),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="RESTRICT",
                                name="fk_inventory_movements_admin_user_id_admin_users"),
        sa.PrimaryKeyConstraint("id", name="pk_inventory_movements"),
        sa.UniqueConstraint("idempotency_key", name="uq_inventory_movements_idempotency_key"),
        sa.UniqueConstraint("movement_number", name="uq_inventory_movements_movement_number"),
    )
    op.create_index(
        "ix_inventory_movements_product_created",
        "inventory_movements",
        ["product_id", "created_at"],
    )
    op.create_index(
        "ix_inventory_movements_product_number",
        "inventory_movements",
        ["product_id", "movement_number"],
    )
    op.create_index("ix_inventory_movements_order", "inventory_movements", ["order_id"])

    # Keep stock and active reservations on one consistent snapshot while backfilling.
    # The lock is acquired before either SELECT and held until the migration transaction commits.
    op.execute(
        "LOCK TABLE products, inventory_reservations IN SHARE ROW EXCLUSIVE MODE"
    )

    bind = op.get_bind()
    product_rows = bind.execute(
        sa.text(
            """
            SELECT
                p.id,
                p.stock_quantity,
                COALESCE(SUM(r.quantity) FILTER (WHERE r.status = 'active'), 0) AS active_reserved
            FROM products AS p
            LEFT JOIN inventory_reservations AS r ON r.product_id = p.id
            GROUP BY p.id, p.stock_quantity
            ORDER BY p.id
            """
        )
    ).mappings().all()
    active_reservations = bind.execute(
        sa.text(
            """
            SELECT id, product_id, order_id, quantity
            FROM inventory_reservations
            WHERE status = 'active'
            ORDER BY product_id, created_at, id
            """
        )
    ).mappings().all()

    reservations_by_product: dict[object, list[Any]] = {}
    for reservation in active_reservations:
        reservations_by_product.setdefault(reservation["product_id"], []).append(reservation)

    migration_time = datetime.now(UTC)
    opening_movements = []
    reservation_movements = []
    for product in product_rows:
        product_id = product["id"]
        opening_quantity = product["stock_quantity"] + product["active_reserved"]
        if opening_quantity <= 0:
            continue
        opening_movements.append(
            {
                "id": uuid4(),
                "product_id": product_id,
                "movement_type": "opening_balance",
                "quantity_delta": opening_quantity,
                "quantity_after": opening_quantity,
                "idempotency_key": f"migration:0009:product:{product_id}",
                "note": (
                    "Начальный остаток на момент миграции: свободный остаток плюс активные резервы."
                ),
                "created_at": migration_time,
            }
        )
        running_quantity = opening_quantity
        for index, reservation in enumerate(reservations_by_product.get(product_id, []), start=1):
            running_quantity -= reservation["quantity"]
            reservation_movements.append(
                {
                    "id": uuid4(),
                    "product_id": product_id,
                    "order_id": reservation["order_id"],
                    "reservation_id": reservation["id"],
                    "movement_type": "order_reserved",
                    "quantity_delta": -reservation["quantity"],
                    "quantity_after": running_quantity,
                    "idempotency_key": f"migration:0009:reservation:{reservation['id']}:reserved",
                    "note": "Активный резерв, существовавший на момент включения журнала.",
                    "created_at": migration_time + timedelta(microseconds=index),
                }
            )
        if running_quantity != product["stock_quantity"]:
            raise RuntimeError(
                f"Начальное заполнение журнала не сошлось с остатком товара {product_id}."
            )

    movement_table = sa.table(
        "inventory_movements",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("product_id", postgresql.UUID(as_uuid=True)),
        sa.column("order_id", postgresql.UUID(as_uuid=True)),
        sa.column("reservation_id", postgresql.UUID(as_uuid=True)),
        sa.column("movement_type", sa.String()),
        sa.column("quantity_delta", sa.Integer()),
        sa.column("quantity_after", sa.Integer()),
        sa.column("idempotency_key", sa.String()),
        sa.column("note", sa.Text()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    if opening_movements:
        op.bulk_insert(movement_table, opening_movements)
    if reservation_movements:
        op.bulk_insert(movement_table, reservation_movements)

    op.execute(
        """
        CREATE FUNCTION prevent_inventory_movement_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'inventory_movements is append-only';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_inventory_movements_append_only
        BEFORE UPDATE OR DELETE ON inventory_movements
        FOR EACH ROW EXECUTE FUNCTION prevent_inventory_movement_mutation();
        """
    )
    # TRUNCATE does not fire row-level DELETE triggers, so guard it separately.
    op.execute(
        """
        CREATE TRIGGER trg_inventory_movements_no_truncate
        BEFORE TRUNCATE ON inventory_movements
        FOR EACH STATEMENT EXECUTE FUNCTION prevent_inventory_movement_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_inventory_movements_no_truncate ON inventory_movements")
    op.execute("DROP TRIGGER IF EXISTS trg_inventory_movements_append_only ON inventory_movements")
    op.execute("DROP FUNCTION IF EXISTS prevent_inventory_movement_mutation()")
    op.drop_index("ix_inventory_movements_order", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_product_number", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_product_created", table_name="inventory_movements")
    op.drop_table("inventory_movements")
