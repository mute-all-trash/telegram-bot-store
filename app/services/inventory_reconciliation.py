from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import InventoryMovement, Product


async def get_inventory_reconciliation(
    session: AsyncSession,
    *,
    limit: int,
    offset: int,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Return a read-only comparison of product balances and the latest ledger snapshots."""
    latest_ledger_balance = (
        select(InventoryMovement.quantity_after)
        .where(InventoryMovement.product_id == Product.id)
        .order_by(InventoryMovement.movement_number.desc())
        .limit(1)
        .scalar_subquery()
    )
    ledger_balance = func.coalesce(latest_ledger_balance, 0).label("ledger_quantity")

    mismatch_query = (
        select(
            Product.id.label("product_id"),
            Product.name.label("product_name"),
            Product.stock_quantity.label("current_quantity"),
            ledger_balance,
            (Product.stock_quantity - ledger_balance).label("difference"),
        )
        .where(Product.stock_quantity != ledger_balance)
    )
    total_products = int(
        (await session.execute(select(func.count()).select_from(Product))).scalar_one()
    )
    mismatch_count = int(
        (
            await session.execute(
                select(func.count()).select_from(mismatch_query.order_by(None).subquery())
            )
        ).scalar_one()
    )
    result = await session.execute(
        mismatch_query.order_by(Product.name, Product.id).limit(limit).offset(offset)
    )
    return total_products, mismatch_count, [dict(row) for row in result.mappings().all()]


async def get_inventory_ledger_integrity(
    session: AsyncSession,
    *,
    limit: int,
    offset: int,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Find movements whose snapshot does not follow the preceding ledger balance."""
    previous_balance = func.coalesce(
        func.lag(InventoryMovement.quantity_after).over(
            partition_by=InventoryMovement.product_id,
            order_by=InventoryMovement.movement_number,
        ),
        0,
    ).label("previous_quantity")
    chain = (
        select(
            InventoryMovement.id.label("movement_id"),
            InventoryMovement.movement_number,
            InventoryMovement.product_id,
            InventoryMovement.movement_type,
            InventoryMovement.quantity_delta,
            InventoryMovement.quantity_after,
            previous_balance,
        )
        .subquery()
    )
    expected_balance = (chain.c.previous_quantity + chain.c.quantity_delta).label(
        "expected_quantity"
    )
    mismatch_query = (
        select(
            chain.c.movement_id,
            chain.c.movement_number,
            chain.c.product_id,
            Product.name.label("product_name"),
            chain.c.movement_type,
            chain.c.quantity_delta,
            chain.c.previous_quantity,
            expected_balance,
            chain.c.quantity_after.label("actual_quantity"),
        )
        .join(Product, Product.id == chain.c.product_id)
        .where(chain.c.quantity_after != expected_balance)
    )
    total_movements = int(
        (await session.execute(select(func.count()).select_from(InventoryMovement))).scalar_one()
    )
    mismatch_count = int(
        (
            await session.execute(
                select(func.count()).select_from(mismatch_query.order_by(None).subquery())
            )
        ).scalar_one()
    )
    result = await session.execute(
        mismatch_query.order_by(chain.c.movement_number).limit(limit).offset(offset)
    )
    return total_movements, mismatch_count, [dict(row) for row in result.mappings().all()]
