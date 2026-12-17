from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminAuditLog, InventoryReservation, Order, OrderItem, Payment, Product
from app.services.inventory import record_inventory_movement


class PaymentReviewError(ValueError):
    """Raised when a payment-review case cannot be resolved safely."""


async def resolve_payment_review(
    session: AsyncSession,
    *,
    order_id: UUID,
    admin_user_id: UUID,
    action: Literal["fulfill", "refund_confirmed"],
    external_reference: str,
    note: str,
) -> tuple[Order, Payment]:
    """Resolve a captured payment after its inventory reservation expired.

    Fulfilment reacquires released inventory. Refund confirmation records a
    refund already completed by an operator with the external provider; it
    never initiates a refund itself.
    """
    async with session.begin():
        order_result = await session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise PaymentReviewError("Заказ не найден.")
        if order.status != "payment_review":
            raise PaymentReviewError("Заказ не находится на ручной проверке оплаты.")

        payment_result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.id)
            .with_for_update()
        )
        payments = list(payment_result.scalars().all())
        unsettled = [
            payment for payment in payments if payment.status in {"pending", "processing"}
        ]
        if unsettled:
            raise PaymentReviewError(
                "У заказа остаются платежи в ожидании или обработке. "
                "Сначала необходимо проверить их состояние у провайдера."
            )
        successful = [payment for payment in payments if payment.status == "succeeded"]
        if len(successful) != 1:
            raise PaymentReviewError(
                "Для заказа должна существовать ровно одна успешная запись платежа."
            )
        payment = successful[0]
        if payment.amount != order.total or payment.currency != order.currency:
            raise PaymentReviewError(
                "Сумма или валюта успешного платежа не совпадает с заказом."
            )

        reservation_result = await session.execute(
            select(InventoryReservation)
            .where(InventoryReservation.order_id == order.id)
            .order_by(InventoryReservation.id)
            .with_for_update()
        )
        reservations = list(reservation_result.scalars().all())

        item_result = await session.execute(
            select(OrderItem.product_id, OrderItem.quantity).where(
                OrderItem.order_id == order.id
            )
        )
        expected_items = list(item_result.all())
        if not expected_items or any(row.product_id is None for row in expected_items):
            raise PaymentReviewError("Позиции заказа содержат товар без идентификатора.")

        expected_by_product: dict[UUID, int] = {}
        for row in expected_items:
            assert row.product_id is not None
            expected_by_product[row.product_id] = (
                expected_by_product.get(row.product_id, 0) + row.quantity
            )

        reserved_by_product: dict[UUID, int] = {}
        for reservation in reservations:
            reserved_by_product[reservation.product_id] = (
                reserved_by_product.get(reservation.product_id, 0) + reservation.quantity
            )

        if (
            len(reservations) != len(expected_by_product)
            or reserved_by_product != expected_by_product
        ):
            raise PaymentReviewError(
                "Состав и количество резервов не совпадают с позициями заказа."
            )
        if any(row.status not in {"active", "expired"} for row in reservations):
            raise PaymentReviewError("Обнаружен резерв в неожиданном состоянии.")

        product_ids = sorted(expected_by_product, key=str)
        product_result = await session.execute(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        )
        products = {product.id: product for product in product_result.scalars().all()}
        if len(products) != len(product_ids):
            raise PaymentReviewError("Не удалось найти все товары заказа.")

        if action == "fulfill":
            for reservation in reservations:
                product = products[reservation.product_id]
                if reservation.status == "expired":
                    if product.stock_quantity < reservation.quantity:
                        raise PaymentReviewError(
                            f"Недостаточно остатка товара «{product.name}» "
                            "для выполнения оплаченного заказа."
                        )
                    product.stock_quantity -= reservation.quantity
                    record_inventory_movement(
                        session,
                        product=product,
                        quantity_delta=-reservation.quantity,
                        movement_type="payment_review_reacquired",
                        idempotency_key=f"reservation:{reservation.id}:reacquired",
                        order_id=order.id,
                        reservation_id=reservation.id,
                        admin_user_id=admin_user_id,
                        note="Повторное резервирование для исполнения оплаченного заказа.",
                    )
                reservation.status = "consumed"
            order.status = "paid"
            audit_action = "payment_review.fulfilment_approved"
        elif action == "refund_confirmed":
            for reservation in reservations:
                if reservation.status == "active":
                    product = products[reservation.product_id]
                    product.stock_quantity += reservation.quantity
                    record_inventory_movement(
                        session,
                        product=product,
                        quantity_delta=reservation.quantity,
                        movement_type="payment_review_refund_restocked",
                        idempotency_key=f"reservation:{reservation.id}:refund-restocked",
                        order_id=order.id,
                        reservation_id=reservation.id,
                        admin_user_id=admin_user_id,
                        note="Восстановление активного резерва после подтверждённого возврата.",
                    )
                reservation.status = "expired"
            payment.status = "refunded"
            order.status = "cancelled"
            audit_action = "payment_review.refund_recorded"
        else:
            raise PaymentReviewError("Неизвестное решение по платежу.")

        session.add(
            AdminAuditLog(
                admin_user_id=admin_user_id,
                action=audit_action,
                entity_type="order",
                entity_id=str(order.id),
                details={
                    "payment_id": str(payment.id),
                    "external_reference": external_reference,
                    "note": note,
                },
            )
        )
        await session.flush()
        return order, payment



async def resolve_multiple_successful_payments(
    session: AsyncSession,
    *,
    order_id: UUID,
    admin_user_id: UUID,
    fulfil_payment_id: UUID,
    refund_confirmations: list[dict[str, Any]],
) -> tuple[Order, Payment, list[Payment]]:
    """Keep one captured payment for fulfilment and record external refunds for extras."""
    async with session.begin():
        order_result = await session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise PaymentReviewError("Заказ не найден.")
        if order.status != "payment_review":
            raise PaymentReviewError("Заказ не находится на ручной проверке оплаты.")

        payment_result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.id)
            .with_for_update()
        )
        payments = list(payment_result.scalars().all())
        if any(payment.status in {"pending", "processing"} for payment in payments):
            raise PaymentReviewError(
                "У заказа остаются платежи в ожидании или обработке. "
                "Сначала необходимо проверить их у провайдера."
            )

        successful = [payment for payment in payments if payment.status == "succeeded"]
        if len(successful) < 2:
            raise PaymentReviewError("Для этой процедуры требуется минимум два успешных платежа.")
        retained = next(
            (payment for payment in successful if payment.id == fulfil_payment_id),
            None,
        )
        if retained is None:
            raise PaymentReviewError("Выбранный платёж не является успешным платежом этого заказа.")
        if retained.amount != order.total or retained.currency != order.currency:
            raise PaymentReviewError("Сумма или валюта выбранного платежа не совпадает с заказом.")
        if not (retained.telegram_payment_charge_id or retained.provider_payment_id):
            raise PaymentReviewError("У выбранного платежа отсутствует идентификатор списания.")

        extra_payments = [payment for payment in successful if payment.id != retained.id]
        if any(
            not (payment.telegram_payment_charge_id or payment.provider_payment_id)
            for payment in extra_payments
        ):
            raise PaymentReviewError(
                "У дополнительного успешного платежа отсутствует идентификатор списания."
            )
        confirmations_by_id: dict[UUID, dict[str, Any]] = {}
        for confirmation in refund_confirmations:
            payment_ref = confirmation["payment_id"]
            if isinstance(payment_ref, str):
                payment_ref = UUID(payment_ref)
            if payment_ref in confirmations_by_id:
                raise PaymentReviewError("Для одного платежа передано несколько подтверждений возврата.")
            confirmations_by_id[payment_ref] = confirmation
        if set(confirmations_by_id) != {payment.id for payment in extra_payments}:
            raise PaymentReviewError(
                "Нужно предоставить подтверждение внешнего возврата для каждого дополнительного платежа."
            )

        for payment in extra_payments:
            confirmation = confirmations_by_id[payment.id]
            reference = str(confirmation["external_reference"]).strip()
            note = str(confirmation["note"]).strip()
            refund_amount = confirmation["refund_amount"]
            refund_currency = str(confirmation["refund_currency"]).upper()
            if (
                not reference
                or len(note) < 5
                or refund_amount != payment.amount
                or refund_currency != payment.currency
            ):
                raise PaymentReviewError(
                    "Подтверждённая сумма и валюта возврата должны точно совпадать с платежом."
                )
            payment.status = "refunded"
            session.add(
                AdminAuditLog(
                    admin_user_id=admin_user_id,
                    action="payment_review.additional_payment_refund_recorded",
                    entity_type="payment",
                    entity_id=str(payment.id),
                    details={
                        "order_id": str(order.id),
                        "external_reference": reference,
                        "refund_amount": str(refund_amount),
                        "refund_currency": refund_currency,
                        "note": note,
                        "refund_confirmed_externally": True,
                    },
                )
            )

        reservation_result = await session.execute(
            select(InventoryReservation)
            .where(InventoryReservation.order_id == order.id)
            .order_by(InventoryReservation.id)
            .with_for_update()
        )
        reservations = list(reservation_result.scalars().all())
        item_result = await session.execute(
            select(OrderItem.product_id, OrderItem.quantity).where(OrderItem.order_id == order.id)
        )
        expected_items = list(item_result.all())
        if not expected_items or any(row.product_id is None for row in expected_items):
            raise PaymentReviewError("Позиции заказа содержат товар без идентификатора.")

        expected_by_product: dict[UUID, int] = {}
        for row in expected_items:
            assert row.product_id is not None
            expected_by_product[row.product_id] = expected_by_product.get(row.product_id, 0) + row.quantity
        reserved_by_product: dict[UUID, int] = {}
        for reservation in reservations:
            reserved_by_product[reservation.product_id] = (
                reserved_by_product.get(reservation.product_id, 0) + reservation.quantity
            )
        if len(reservations) != len(expected_by_product) or reserved_by_product != expected_by_product:
            raise PaymentReviewError("Состав и количество резервов не совпадают с позициями заказа.")

        reservation_states = {reservation.status for reservation in reservations}
        if reservation_states == {"consumed"}:
            pass
        elif reservation_states.issubset({"active", "expired"}):
            product_ids = sorted(expected_by_product, key=str)
            product_result = await session.execute(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
            )
            products = {product.id: product for product in product_result.scalars().all()}
            if len(products) != len(product_ids):
                raise PaymentReviewError("Не удалось найти все товары заказа.")
            for reservation in reservations:
                product = products[reservation.product_id]
                if reservation.status == "expired":
                    if product.stock_quantity < reservation.quantity:
                        raise PaymentReviewError(
                            f"Недостаточно остатка товара «{product.name}» для выполнения заказа."
                        )
                    product.stock_quantity -= reservation.quantity
                    record_inventory_movement(
                        session,
                        product=product,
                        quantity_delta=-reservation.quantity,
                        movement_type="payment_review_reacquired",
                        idempotency_key=f"reservation:{reservation.id}:reacquired",
                        order_id=order.id,
                        reservation_id=reservation.id,
                        admin_user_id=admin_user_id,
                        note="Повторное резервирование для исполнения оплаченного заказа.",
                    )
                reservation.status = "consumed"
        else:
            raise PaymentReviewError("Обнаружена смешанная или неожиданная конфигурация резервов.")

        order.status = "paid"
        session.add(
            AdminAuditLog(
                admin_user_id=admin_user_id,
                action="payment_review.multiple_payments_resolved",
                entity_type="order",
                entity_id=str(order.id),
                details={
                    "retained_payment_id": str(retained.id),
                    "refunded_payment_ids": [str(payment.id) for payment in extra_payments],
                    "note": "Дополнительные списания возвращены оператором у провайдера.",
                },
            )
        )
        await session.flush()
        return order, retained, extra_payments

async def refund_all_successful_payments(
    session: AsyncSession,
    *,
    order_id: UUID,
    admin_user_id: UUID,
    refund_confirmations: list[dict[str, Any]],
) -> tuple[Order, list[Payment]]:
    """Record externally completed refunds for every captured payment and cancel the order."""
    async with session.begin():
        order_result = await session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )
        order = order_result.scalar_one_or_none()
        if order is None:
            raise PaymentReviewError("Заказ не найден.")
        if order.status != "payment_review":
            raise PaymentReviewError("Полный возврат доступен только для заказа на ручной проверке оплаты.")

        payment_result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.id)
            .with_for_update()
        )
        payments = list(payment_result.scalars().all())
        if any(payment.status in {"pending", "processing"} for payment in payments):
            raise PaymentReviewError(
                "У заказа остаются платежи в ожидании или обработке. "
                "Сначала необходимо проверить их у провайдера."
            )
        successful = [payment for payment in payments if payment.status == "succeeded"]
        if not successful:
            raise PaymentReviewError("У заказа нет успешных списаний для возврата.")
        if any(
            not (payment.telegram_payment_charge_id or payment.provider_payment_id)
            for payment in successful
        ):
            raise PaymentReviewError("У одного из успешных платежей отсутствует идентификатор списания.")
        if any(
            payment.amount != order.total or payment.currency != order.currency
            for payment in successful
        ):
            raise PaymentReviewError(
                "Сумма или валюта одного из успешных списаний не совпадает с заказом."
            )

        confirmations_by_id: dict[UUID, dict[str, Any]] = {}
        for confirmation in refund_confirmations:
            payment_ref = confirmation["payment_id"]
            if isinstance(payment_ref, str):
                payment_ref = UUID(payment_ref)
            if payment_ref in confirmations_by_id:
                raise PaymentReviewError("Для одного платежа передано несколько подтверждений возврата.")
            confirmations_by_id[payment_ref] = confirmation
        if set(confirmations_by_id) != {payment.id for payment in successful}:
            raise PaymentReviewError(
                "Нужно подтвердить внешний возврат каждого успешного списания без пропусков и лишних платежей."
            )

        for payment in successful:
            confirmation = confirmations_by_id[payment.id]
            reference = str(confirmation["external_reference"]).strip()
            note = str(confirmation["note"]).strip()
            refund_amount = confirmation["refund_amount"]
            refund_currency = str(confirmation["refund_currency"]).upper()
            if (
                not reference
                or len(note) < 5
                or refund_amount != payment.amount
                or refund_currency != payment.currency
            ):
                raise PaymentReviewError(
                    "Сумма и валюта каждого подтверждённого возврата должны точно совпадать с платежом."
                )

        reservation_result = await session.execute(
            select(InventoryReservation)
            .where(InventoryReservation.order_id == order.id)
            .order_by(InventoryReservation.id)
            .with_for_update()
        )
        reservations = list(reservation_result.scalars().all())
        item_result = await session.execute(
            select(OrderItem.product_id, OrderItem.quantity).where(OrderItem.order_id == order.id)
        )
        expected_items = list(item_result.all())
        if not expected_items or any(row.product_id is None for row in expected_items):
            raise PaymentReviewError("Позиции заказа содержат товар без идентификатора.")

        expected_by_product: dict[UUID, int] = {}
        for row in expected_items:
            assert row.product_id is not None
            expected_by_product[row.product_id] = expected_by_product.get(row.product_id, 0) + row.quantity
        reserved_by_product: dict[UUID, int] = {}
        for reservation in reservations:
            reserved_by_product[reservation.product_id] = (
                reserved_by_product.get(reservation.product_id, 0) + reservation.quantity
            )
        if len(reservations) != len(expected_by_product) or reserved_by_product != expected_by_product:
            raise PaymentReviewError("Состав и количество резервов не совпадают с позициями заказа.")
        if any(reservation.status not in {"active", "expired", "consumed"} for reservation in reservations):
            raise PaymentReviewError("Обнаружен резерв в неожиданном состоянии.")
        if any(reservation.status == "consumed" for reservation in reservations):
            raise PaymentReviewError(
                "Есть потреблённые резервы: возврат товара на склад должен быть подтверждён "
                "отдельной процедурой. Денежный возврат не восстанавливает товар автоматически."
            )

        product_ids = sorted(expected_by_product, key=str)
        product_result = await session.execute(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        )
        products = {product.id: product for product in product_result.scalars().all()}
        if len(products) != len(product_ids):
            raise PaymentReviewError("Не удалось найти все товары заказа.")

        for reservation in reservations:
            if reservation.status == "active":
                product = products[reservation.product_id]
                product.stock_quantity += reservation.quantity
                record_inventory_movement(
                    session,
                    product=product,
                    quantity_delta=reservation.quantity,
                    movement_type="payment_review_refund_restocked",
                    idempotency_key=f"reservation:{reservation.id}:refund-restocked",
                    order_id=order.id,
                    reservation_id=reservation.id,
                    admin_user_id=admin_user_id,
                    note="Восстановление активного резерва после полного возврата.",
                )
            reservation.status = "expired"

        for payment in successful:
            confirmation = confirmations_by_id[payment.id]
            payment.status = "refunded"
            session.add(
                AdminAuditLog(
                    admin_user_id=admin_user_id,
                    action="payment_review.full_refund_recorded",
                    entity_type="payment",
                    entity_id=str(payment.id),
                    details={
                        "order_id": str(order.id),
                        "external_reference": str(confirmation["external_reference"]).strip(),
                        "refund_amount": str(confirmation["refund_amount"]),
                        "refund_currency": str(confirmation["refund_currency"]).upper(),
                        "note": str(confirmation["note"]).strip(),
                        "refund_confirmed_externally": True,
                    },
                )
            )

        order.status = "cancelled"
        session.add(
            AdminAuditLog(
                admin_user_id=admin_user_id,
                action="payment_review.order_fully_refunded",
                entity_type="order",
                entity_id=str(order.id),
                details={
                    "refunded_payment_ids": [str(payment.id) for payment in successful],
                    "inventory_restored": True,
                },
            )
        )
        await session.flush()
        return order, successful
