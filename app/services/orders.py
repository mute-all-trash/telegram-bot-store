from datetime import UTC, datetime, timedelta
from secrets import token_hex
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.currencies import SUPPORTED_CURRENCIES
from app.db.models import (
    Cart,
    CartItem,
    InventoryReservation,
    Order,
    OrderItem,
    Product,
)
from app.services.inventory import record_inventory_movement, record_stock_movement


class CheckoutError(ValueError):
    """Raised when a cart cannot be checked out safely."""


async def create_order_from_cart(
    session: AsyncSession,
    *,
    customer_id: UUID,
    shipping_name: str,
    shipping_phone: str,
    shipping_address: str,
    reservation_minutes: int = 15,
) -> Order:
    """Create an order and reserve stock in one database transaction."""
    async with session.begin():
        cart_result = await session.execute(
            select(Cart).where(Cart.customer_id == customer_id).with_for_update()
        )
        cart = cart_result.scalar_one_or_none()
        if cart is None:
            raise CheckoutError("Корзина не найдена.")

        items_result = await session.execute(
            select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.product_id)
        )
        cart_items = list(items_result.scalars().all())
        if not cart_items:
            raise CheckoutError("Корзина пуста.")

        product_ids = [item.product_id for item in cart_items]
        products_result = await session.execute(
            select(Product)
            .where(Product.id.in_(product_ids), Product.is_active.is_(True))
            .order_by(Product.id)
            .with_for_update()
        )
        products = {product.id: product for product in products_result.scalars().all()}
        if len(products) != len(cart_items):
            raise CheckoutError("Один или несколько товаров больше недоступны.")

        currencies = {product.currency for product in products.values()}
        if len(currencies) != 1:
            raise CheckoutError("В корзине товары с разными валютами. Оформление невозможно.")

        for item in cart_items:
            product = products[item.product_id]
            if product.stock_quantity < item.quantity:
                raise CheckoutError(
                    f"Недостаточно товара «{product.name}»: доступно {product.stock_quantity}."
                )

        currency = currencies.pop()
        if currency not in SUPPORTED_CURRENCIES:
            supported = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise CheckoutError(
                f"Валюта {currency} не поддерживается. Доступные валюты: {supported}."
            )
        subtotal = sum(
            (products[item.product_id].price * item.quantity for item in cart_items),
            start=0,
        )
        now = datetime.now(UTC)
        order = Order(
            customer_id=customer_id,
            order_number=f"TS-{token_hex(5).upper()}",
            status="awaiting_payment",
            currency=currency,
            subtotal=subtotal,
            total=subtotal,
            shipping_name=shipping_name,
            shipping_phone=shipping_phone,
            shipping_address=shipping_address,
        )
        session.add(order)
        await session.flush()

        reserved: list[tuple[Product, InventoryReservation, int]] = []
        for item in cart_items:
            product = products[item.product_id]
            product.stock_quantity -= item.quantity
            session.add(
                OrderItem(
                    order_id=order.id,
                    product_id=product.id,
                    product_name=product.name,
                    sku=product.sku,
                    unit_price=product.price,
                    quantity=item.quantity,
                    line_total=product.price * item.quantity,
                )
            )
            reservation = InventoryReservation(
                id=uuid4(),
                order_id=order.id,
                product_id=product.id,
                quantity=item.quantity,
                status="active",
                expires_at=now + timedelta(minutes=reservation_minutes),
            )
            session.add(reservation)
            record_inventory_movement(
                session,
                product=product,
                quantity_delta=-item.quantity,
                movement_type="order_reserved",
                idempotency_key=f"reservation:{reservation.id}:reserved",
                order_id=order.id,
                reservation_id=reservation.id,
                note="Резервирование товара при оформлении заказа.",
            )
            reserved.append((product, reservation, item.quantity))
        await session.flush()
        for product, reservation, quantity in reserved:
            record_stock_movement(
                session,
                product_id=product.id,
                delta=-quantity,
                reason="checkout_reserved",
                order_id=order.id,
                reservation_id=reservation.id,
            )

        for item in cart_items:
            await session.delete(item)

        await session.flush()
        return order


async def expire_inventory_reservations(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    batch_size: int = 100,
) -> int:
    """Release expired stock with the same order -> reservation -> product lock order
    used by payment confirmation, preventing lock-order deadlocks.
    """
    current_time = now or datetime.now(UTC)
    released = 0

    async with session.begin():
        candidate_result = await session.execute(
            select(InventoryReservation.id, InventoryReservation.order_id)
            .where(
                InventoryReservation.status == "active",
                InventoryReservation.expires_at <= current_time,
            )
            .order_by(InventoryReservation.expires_at, InventoryReservation.id)
            .limit(batch_size)
        )
        candidates = candidate_result.all()
        if not candidates:
            return 0

        order_ids = sorted({row.order_id for row in candidates}, key=str)
        order_result = await session.execute(
            select(Order).where(Order.id.in_(order_ids)).order_by(Order.id).with_for_update()
        )
        orders = {order.id: order for order in order_result.scalars().all()}

        reservation_ids = [row.id for row in candidates]
        reservation_result = await session.execute(
            select(InventoryReservation)
            .where(
                InventoryReservation.id.in_(reservation_ids),
                InventoryReservation.status == "active",
                InventoryReservation.expires_at <= current_time,
            )
            .order_by(InventoryReservation.order_id, InventoryReservation.id)
            .with_for_update(skip_locked=True)
        )
        reservations = list(reservation_result.scalars().all())

        product_ids = sorted({row.product_id for row in reservations}, key=str)
        product_result = await session.execute(
            select(Product).where(Product.id.in_(product_ids)).order_by(Product.id).with_for_update()
        )
        products = {product.id: product for product in product_result.scalars().all()}

        affected_order_ids: set[UUID] = set()
        for reservation in reservations:
            product = products.get(reservation.product_id)
            if product is None:
                raise RuntimeError("Не найден товар для истекающего резерва.")
            product.stock_quantity += reservation.quantity
            record_inventory_movement(
                session,
                product=product,
                quantity_delta=reservation.quantity,
                movement_type="reservation_released",
                idempotency_key=f"reservation:{reservation.id}:expired",
                order_id=reservation.order_id,
                reservation_id=reservation.id,
                note="Возврат остатка после истечения резерва.",
            )
            record_stock_movement(
                session,
                product_id=product.id,
                delta=reservation.quantity,
                reason="reservation_expired",
                order_id=reservation.order_id,
                reservation_id=reservation.id,
            )
            reservation.status = "expired"
            affected_order_ids.add(reservation.order_id)
            released += 1

        for order_id in sorted(affected_order_ids, key=str):
            order = orders.get(order_id)
            if order is None or order.status != "awaiting_payment":
                continue

            active_result = await session.execute(
                select(InventoryReservation.id).where(
                    InventoryReservation.order_id == order_id,
                    InventoryReservation.status == "active",
                ).limit(1)
            )
            if active_result.scalar_one_or_none() is None:
                order.status = "expired"

    return released
