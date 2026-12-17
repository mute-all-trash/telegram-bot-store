from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import InventoryMovement, Product, StockMovement


def record_stock_movement(
    session: AsyncSession,
    *,
    product_id: UUID,
    delta: int,
    reason: str,
    order_id: UUID | None = None,
    reservation_id: UUID | None = None,
    admin_user_id: UUID | None = None,
    note: str | None = None,
) -> StockMovement | None:
    if delta == 0:
        return None
    movement = StockMovement(
        product_id=product_id,
        delta=delta,
        reason=reason,
        order_id=order_id,
        reservation_id=reservation_id,
        admin_user_id=admin_user_id,
        note=note,
    )
    session.add(movement)
    return movement


def record_inventory_movement(
    session: AsyncSession,
    *,
    product: Product,
    quantity_delta: int,
    movement_type: str,
    idempotency_key: str,
    order_id: UUID | None = None,
    reservation_id: UUID | None = None,
    admin_user_id: UUID | None = None,
    note: str | None = None,
) -> InventoryMovement:
    """Append a stock movement in the same transaction as the balance change."""
    if quantity_delta == 0:
        raise ValueError("Складское движение не может иметь нулевое количество.")
    if product.stock_quantity < 0:
        raise ValueError("Остаток товара не может быть отрицательным.")
    if not idempotency_key or len(idempotency_key) > 180:
        raise ValueError("Некорректный ключ идемпотентности складского движения.")

    movement = InventoryMovement(
        product_id=product.id,
        order_id=order_id,
        reservation_id=reservation_id,
        admin_user_id=admin_user_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        quantity_after=product.stock_quantity,
        idempotency_key=idempotency_key,
        note=note,
    )
    session.add(movement)
    return movement
