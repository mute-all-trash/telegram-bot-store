from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.currencies import CURRENCY_EXPONENT
from app.db.models import (
    AdminAuditLog,
    Customer,
    InventoryReservation,
    Order,
    OrderItem,
    Payment,
)


class PaymentError(ValueError):
    """Raised when an order cannot safely enter or complete payment."""


def to_minor_units(amount: Decimal, currency: str) -> int:
    exponent = CURRENCY_EXPONENT.get(currency)
    if exponent is None:
        raise PaymentError(f"Валюта {currency} не поддерживается платежным модулем.")
    return int((amount * (10**exponent)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


async def _lock_order_reservations(
    session: AsyncSession,
    *,
    order_id: UUID,
) -> list[InventoryReservation]:
    """Lock every reservation for an order in a stable order.

    Lock order for payment and expiry paths is order -> payment (when present)
    -> reservations -> products. The expiry worker uses order -> reservations
    -> products, so both paths serialize on the order row first.
    """
    result = await session.execute(
        select(InventoryReservation)
        .where(InventoryReservation.order_id == order_id)
        .order_by(InventoryReservation.id)
        .with_for_update()
    )
    return list(result.scalars().all())


async def _has_complete_live_reservations(
    session: AsyncSession,
    *,
    order_id: UUID,
    reservations: list[InventoryReservation],
    now: datetime,
) -> bool:
    """Require the reservation product/quantity map to match every order line."""
    item_result = await session.execute(
        select(OrderItem.product_id, OrderItem.quantity).where(
            OrderItem.order_id == order_id
        )
    )
    expected_items = list(item_result.all())
    if not expected_items or any(item.product_id is None for item in expected_items):
        return False

    expected_by_product: dict[UUID, int] = {}
    for item in expected_items:
        assert item.product_id is not None
        expected_by_product[item.product_id] = (
            expected_by_product.get(item.product_id, 0) + item.quantity
        )

    reserved_by_product: dict[UUID, int] = {}
    for reservation in reservations:
        reserved_by_product[reservation.product_id] = (
            reserved_by_product.get(reservation.product_id, 0) + reservation.quantity
        )

    return (
        len(reservations) == len(expected_by_product)
        and reserved_by_product == expected_by_product
        and all(
            reservation.status == "active" and reservation.expires_at > now
            for reservation in reservations
        )
    )


async def prepare_telegram_payment(
    session: AsyncSession,
    *,
    order_number: str,
    telegram_user_id: int,
    currency: str,
) -> tuple[Payment, Order]:
    """Create or reuse one pending payment for an eligible order."""
    async with session.begin():
        order_result = await session.execute(
            select(Order)
            .join(Customer, Customer.id == Order.customer_id)
            .where(
                Order.order_number == order_number,
                Customer.telegram_user_id == telegram_user_id,
            )
            .with_for_update(of=Order)
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise PaymentError("Заказ не найден.")

        if order.status != "awaiting_payment":
            raise PaymentError("Этот заказ больше не ожидает оплаты.")
        if order.currency != currency:
            raise PaymentError(
                f"Для заказа валюта {order.currency}, а платежи настроены в {currency}."
            )

        reservations = await _lock_order_reservations(session, order_id=order.id)
        if not await _has_complete_live_reservations(
            session,
            order_id=order.id,
            reservations=reservations,
            now=datetime.now(UTC),
        ):
            raise PaymentError("Резерв товара истёк или неполон. Создайте новый заказ.")

        payments_result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .with_for_update()
        )
        payments = list(payments_result.scalars().all())
        if any(payment.status in {"processing", "succeeded", "refunded"} for payment in payments):
            raise PaymentError("По заказу уже есть платёж, требующий завершения или проверки.")

        pending_payments = [payment for payment in payments if payment.status == "pending"]
        if len(pending_payments) > 1:
            raise PaymentError("У заказа обнаружено несколько ожидающих платежей.")
        if pending_payments:
            return pending_payments[0], order
        if any(payment.status != "failed" for payment in payments):
            raise PaymentError("Платёж по этому заказу находится в недопустимом состоянии.")

        # Keep the original idempotency key for the first attempt for backwards
        # compatibility. Every retry after an explicitly failed attempt gets
        # a distinct immutable key.
        attempt = len(payments) + 1
        key = (
            f"telegram-invoice:{order.id}"
            if not payments
            else f"telegram-invoice:{order.id}:attempt:{attempt}"
        )
        payment = Payment(
            order_id=order.id,
            provider="telegram",
            status="pending",
            amount=order.total,
            currency=order.currency,
            idempotency_key=key,
        )
        session.add(payment)
        await session.flush()
        return payment, order


async def validate_pre_checkout(
    session: AsyncSession,
    *,
    payment_id: UUID,
    telegram_user_id: int,
    currency: str,
    total_amount: int,
) -> bool:
    """Validate ownership, payment snapshot and every live stock reservation."""
    async with session.begin():
        payment_probe = await session.execute(
            select(Payment.order_id).where(Payment.id == payment_id)
        )
        order_id = payment_probe.scalar_one_or_none()
        if order_id is None:
            return False

        order_result = await session.execute(
            select(Order)
            .join(Customer, Customer.id == Order.customer_id)
            .where(
                Order.id == order_id,
                Customer.telegram_user_id == telegram_user_id,
            )
            .with_for_update(of=Order)
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            return False

        payment_result = await session.execute(
            select(Payment).where(Payment.id == payment_id).with_for_update()
        )
        payment = payment_result.scalar_one_or_none()
        if payment is None or payment.status != "pending":
            return False
        if order.status != "awaiting_payment":
            return False
        if currency != order.currency or currency != payment.currency:
            return False
        expected_amount = to_minor_units(order.total, currency)
        if total_amount != expected_amount or to_minor_units(payment.amount, currency) != expected_amount:
            return False

        reservations = await _lock_order_reservations(session, order_id=order.id)
        if not await _has_complete_live_reservations(
            session,
            order_id=order.id,
            reservations=reservations,
            now=datetime.now(UTC),
        ):
            return False

        # The order row and payment row are locked in this transaction. Only
        # the first Telegram pre-checkout query can move pending -> processing.
        payment.status = "processing"
        return True


async def record_successful_telegram_payment(
    session: AsyncSession,
    *,
    payment_id: UUID,
    telegram_user_id: int,
    currency: str,
    total_amount: int,
    telegram_charge_id: str,
    provider_charge_id: str | None,
) -> str:
    """Record a successful charge exactly once.

    Returns 'paid', 'manual_review', or 'duplicate'. A late or incomplete
    reservation is recorded as a successful charge but never treated as ready
    for fulfilment.
    """
    async with session.begin():
        payment_probe = await session.execute(
            select(Payment.order_id).where(Payment.id == payment_id)
        )
        order_id = payment_probe.scalar_one_or_none()
        if order_id is None:
            raise PaymentError("Платёж не найден.")

        order_result = await session.execute(
            select(Order)
            .join(Customer, Customer.id == Order.customer_id)
            .where(
                Order.id == order_id,
                Customer.telegram_user_id == telegram_user_id,
            )
            .with_for_update(of=Order)
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise PaymentError("Заказ не найден.")

        payment_result = await session.execute(
            select(Payment).where(Payment.id == payment_id).with_for_update()
        )
        payment = payment_result.scalar_one_or_none()
        if payment is None:
            raise PaymentError("Платёж не найден.")

        normalized_provider_charge_id = provider_charge_id or None
        if payment.status in {"succeeded", "refunded"}:
            if (
                payment.telegram_payment_charge_id == telegram_charge_id
                and payment.provider_payment_id == normalized_provider_charge_id
            ):
                return "duplicate"
            raise PaymentError("Заказ уже связан с другим успешным платежом.")

        if currency != order.currency or currency != payment.currency:
            raise PaymentError("Валюта платежа не совпадает с заказом.")
        expected_amount = to_minor_units(order.total, currency)
        if (
            total_amount != expected_amount
            or to_minor_units(payment.amount, currency) != expected_amount
        ):
            raise PaymentError("Сумма платежа не совпадает с заказом.")
        if not telegram_charge_id:
            raise PaymentError("Telegram не передал идентификатор платежа.")

        was_failed = payment.status == "failed"
        if payment.status not in {"pending", "processing", "failed"}:
            raise PaymentError("Платёж находится в недопустимом состоянии.")

        payment.telegram_payment_charge_id = telegram_charge_id
        payment.provider_payment_id = normalized_provider_charge_id
        payment.status = "succeeded"

        if was_failed or order.status != "awaiting_payment":
            order.status = "payment_review"
            return "manual_review"

        reservations = await _lock_order_reservations(session, order_id=order.id)
        if not await _has_complete_live_reservations(
            session,
            order_id=order.id,
            reservations=reservations,
            now=datetime.now(UTC),
        ):
            order.status = "payment_review"
            return "manual_review"

        for reservation in reservations:
            reservation.status = "consumed"
        order.status = "paid"
        return "paid"



async def release_stale_telegram_checkout(
    session: AsyncSession,
    *,
    order_id: UUID,
    admin_user_id: UUID,
    external_reference: str,
    note: str,
) -> tuple[Payment, Order]:
    """Release a stuck checkout only after an operator verified no charge exists."""
    async with session.begin():
        order = await session.get(Order, order_id, with_for_update=True)
        if order is None:
            raise PaymentError("Заказ не найден.")
        if order.status not in {"awaiting_payment", "expired"}:
            raise PaymentError("Заказ больше не ожидает оплаты.")

        result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .with_for_update()
        )
        payments = list(result.scalars().all())
        processing = [payment for payment in payments if payment.status == "processing"]
        if (
            len(processing) != 1
            or any(payment.status not in {"processing", "failed"} for payment in payments)
        ):
            raise PaymentError("Для заказа не найден единственный зависший платёж.")
        payment = processing[0]
        if payment.provider != "telegram":
            raise PaymentError("Восстановление поддерживается только для Telegram-платежей.")
        if payment.telegram_payment_charge_id or payment.provider_payment_id:
            raise PaymentError("У платежа уже есть идентификатор списания; требуется ручная проверка оплаты.")

        payment.status = "failed"
        session.add(
            AdminAuditLog(
                admin_user_id=admin_user_id,
                action="payment.checkout_released",
                entity_type="payment",
                entity_id=str(payment.id),
                details={
                    "order_id": str(order.id),
                    "external_reference": external_reference,
                    "note": note,
                    "operator_confirmed_no_charge": True,
                },
            )
        )
        await session.flush()
        return payment, order
