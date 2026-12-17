import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from aiogram.types import User
from sqlalchemy import select

from app.bot.handlers import ensure_customer_in_session
from app.db.models import (
    AdminAuditLog,
    AdminUser,
    Cart,
    CartItem,
    Customer,
    InventoryMovement,
    InventoryReservation,
    Order,
    Payment,
    Product,
    StockMovement,
)
from app.services.inventory import record_inventory_movement
from app.services.inventory_reconciliation import (
    get_inventory_ledger_integrity,
    get_inventory_reconciliation,
)
from app.services.orders import CheckoutError, create_order_from_cart, expire_inventory_reservations
from app.services.payment_reconciliation import (
    PaymentReviewError,
    refund_all_successful_payments,
    resolve_multiple_successful_payments,
    resolve_payment_review,
)
from app.services.payments import (
    PaymentError,
    prepare_telegram_payment,
    record_successful_telegram_payment,
    release_stale_telegram_checkout,
    to_minor_units,
    validate_pre_checkout,
)


async def seed_cart(session_factory, *, stock: int = 5, quantity: int = 2):
    async with session_factory() as session:
        async with session.begin():
            customer = Customer(telegram_user_id=987654321, first_name="Test")
            product = Product(
                name="Desk lamp",
                slug=f"desk-lamp-{uuid4().hex[:8]}",
                price=Decimal("19.90"),
                currency="EUR",
                stock_quantity=stock,
            )
            session.add_all([customer, product])
            await session.flush()
            cart = Cart(customer_id=customer.id)
            session.add(cart)
            await session.flush()
            session.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=quantity))
            await session.flush()
            return customer.id, product.id


@pytest.mark.asyncio
async def test_checkout_reserves_stock_and_expiry_releases_it(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory)

    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        assert order.status == "awaiting_payment"
        assert order.total == Decimal("39.80")

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        reservations = list(
            (await session.execute(select(InventoryReservation))).scalars().all()
        )
        assert product is not None
        assert product.stock_quantity == 3
        assert len(reservations) == 1
        assert reservations[0].status == "active"
        movements = list(
            (await session.execute(select(StockMovement))).scalars().all()
        )
        assert [(row.reason, row.delta) for row in movements] == [
            ("checkout_reserved", -2)
        ]
        ledger_movements = list(
            (await session.execute(select(InventoryMovement))).scalars().all()
        )
        assert len(ledger_movements) == 1
        assert ledger_movements[0].movement_type == "order_reserved"
        assert ledger_movements[0].quantity_delta == -2
        assert ledger_movements[0].quantity_after == 3

    async with session_factory() as session:
        released = await expire_inventory_reservations(
            session,
            now=datetime.now(UTC) + timedelta(minutes=16),
        )
        assert released == 1

    async with session_factory() as session:
        released_again = await expire_inventory_reservations(
            session,
            now=datetime.now(UTC) + timedelta(minutes=17),
        )
        assert released_again == 0

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        order = await session.get(Order, order_id)
        reservation = (await session.execute(select(InventoryReservation))).scalar_one()
        assert product is not None
        assert product.stock_quantity == 5
        assert order is not None
        assert order.status == "expired"
        assert reservation.status == "expired"
        movements = list(
            (await session.execute(select(StockMovement))).scalars().all()
        )
        assert sorted((row.reason, row.delta) for row in movements) == [
            ("checkout_reserved", -2),
            ("reservation_expired", 2),
        ]
        ledger_movements = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.order_id == order_id)
                    .order_by(InventoryMovement.created_at, InventoryMovement.id)
                )
            ).scalars().all()
        )
        assert [item.movement_type for item in ledger_movements] == [
            "order_reserved",
            "reservation_released",
        ]
        assert [item.quantity_delta for item in ledger_movements] == [-2, 2]
        assert [item.quantity_after for item in ledger_movements] == [3, 5]
        assert len({item.idempotency_key for item in ledger_movements}) == 2


@pytest.mark.asyncio
async def test_checkout_rejects_insufficient_stock_without_mutating_cart(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=1, quantity=2)

    async with session_factory() as session:
        with pytest.raises(CheckoutError, match="Недостаточно товара"):
            await create_order_from_cart(
                session,
                customer_id=customer_id,
                shipping_name="Alex Example",
                shipping_phone="+37120000000",
                shipping_address="Riga, Example street 1",
            )

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        cart_item = (await session.execute(select(CartItem))).scalar_one()
        orders = list((await session.execute(select(Order))).scalars().all())
        assert product is not None
        assert product.stock_quantity == 1
        assert cart_item.quantity == 2
        assert orders == []


@pytest.mark.asyncio
async def test_telegram_payment_is_confirmed_once(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        assert payment.status == "pending"
        assert await validate_pre_checkout(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=to_minor_units(order.total, "EUR"),
        )
        payment_after_checkout = await session.get(Payment, payment_id)
        assert payment_after_checkout is not None
        assert payment_after_checkout.status == "processing"
        assert not await validate_pre_checkout(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=to_minor_units(order.total, "EUR"),
        )

    async with session_factory() as session:
        with pytest.raises(PaymentError, match="уже обработан"):
            await prepare_telegram_payment(
                session,
                order_number=order_number,
                telegram_user_id=987654321,
                currency="EUR",
            )

    async with session_factory() as session:
        outcome = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=3980,
            telegram_charge_id="telegram-charge-1",
            provider_charge_id="provider-charge-1",
        )
        assert outcome == "paid"

    async with session_factory() as session:
        outcome = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=3980,
            telegram_charge_id="telegram-charge-1",
            provider_charge_id="provider-charge-1",
        )
        assert outcome == "duplicate"
        payment = await session.get(Payment, payment_id)
        order_result = await session.execute(select(Order).where(Order.order_number == order_number))
        order = order_result.scalar_one()
        assert payment is not None
        assert payment.status == "succeeded"
        assert order.status == "paid"


@pytest.mark.asyncio
async def test_late_telegram_payment_goes_to_manual_review(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async with session_factory() as session:
        released = await expire_inventory_reservations(
            session,
            now=datetime.now(UTC) + timedelta(minutes=16),
        )
        assert released == 1

    async with session_factory() as session:
        outcome = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id="telegram-charge-late",
            provider_charge_id="provider-charge-late",
        )
        assert outcome == "manual_review"

    async with session_factory() as session:
        order_result = await session.execute(select(Order).where(Order.order_number == order_number))
        order = order_result.scalar_one()
        assert order.status == "payment_review"

@pytest.mark.asyncio
async def test_partial_reservation_is_rejected_and_successful_charge_needs_review(
    session_factory,
) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        async with session.begin():
            cart = (
                await session.execute(select(Cart).where(Cart.customer_id == customer_id))
            ).scalar_one()
            second_product = Product(
                name="USB cable",
                slug=f"usb-cable-{uuid4().hex[:8]}",
                price=Decimal("10.00"),
                currency="EUR",
                stock_quantity=4,
            )
            session.add(second_product)
            await session.flush()
            session.add(CartItem(cart_id=cart.id, product_id=second_product.id, quantity=1))

    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    # Simulate the expiry worker having released only one line of a multi-item order.
    async with session_factory() as session:
        async with session.begin():
            order = (
                await session.execute(select(Order).where(Order.order_number == order_number))
            ).scalar_one()
            reservation = (
                await session.execute(
                    select(InventoryReservation)
                    .where(InventoryReservation.order_id == order.id)
                    .order_by(InventoryReservation.id)
                )
            ).scalars().first()
            assert reservation is not None
            product = await session.get(Product, reservation.product_id)
            assert product is not None
            product.stock_quantity += reservation.quantity
            reservation.status = "expired"

    async with session_factory() as session:
        assert not await validate_pre_checkout(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    async with session_factory() as session:
        outcome = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id="telegram-charge-partial",
            provider_charge_id="provider-charge-partial",
        )
        assert outcome == "manual_review"

    async with session_factory() as session:
        order = (
            await session.execute(select(Order).where(Order.order_number == order_number))
        ).scalar_one()
        payment = await session.get(Payment, payment_id)
        assert order.status == "payment_review"
        assert payment is not None
        assert payment.status == "succeeded"



@pytest.mark.asyncio
async def test_concurrent_start_creates_one_customer_and_cart(session_factory) -> None:
    user = User(id=123456789, is_bot=False, first_name="Concurrent")

    async def ensure_once() -> UUID:
        async with session_factory() as session:
            async with session.begin():
                return await ensure_customer_in_session(session, user)

    customer_ids = await asyncio.gather(ensure_once(), ensure_once())
    assert customer_ids[0] == customer_ids[1]

    async with session_factory() as session:
        customers = list((await session.execute(
            select(Customer).where(Customer.telegram_user_id == user.id)
        )).scalars().all())
        carts = list((await session.execute(
            select(Cart).where(Cart.customer_id == customer_ids[0])
        )).scalars().all())
        assert len(customers) == 1
        assert len(carts) == 1


@pytest.mark.asyncio
async def test_concurrent_checkout_creates_only_one_order_for_cart(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=5, quantity=2)

    async def checkout_once():
        async with session_factory() as session:
            try:
                order = await create_order_from_cart(
                    session,
                    customer_id=customer_id,
                    shipping_name="Alex Example",
                    shipping_phone="+37120000000",
                    shipping_address="Riga, Example street 1",
                )
                return order.id
            except CheckoutError:
                return None

    results = await asyncio.gather(checkout_once(), checkout_once())
    assert sum(result is not None for result in results) == 1

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        orders = list((await session.execute(select(Order))).scalars().all())
        reservations = list(
            (await session.execute(select(InventoryReservation))).scalars().all()
        )
        assert product is not None
        assert product.stock_quantity == 3
        assert len(orders) == 1
        assert len(reservations) == 1
        assert reservations[0].quantity == 2


async def create_payment_review_case(session_factory):
    customer_id, product_id = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id, order_number = order.id, order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async with session_factory() as session:
        assert await expire_inventory_reservations(
            session, now=datetime.now(UTC) + timedelta(minutes=16)
        ) == 1

    async with session_factory() as session:
        assert await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id=f"late-{uuid4().hex}",
            provider_charge_id=None,
        ) == "manual_review"

    async with session_factory() as session:
        admin = AdminUser(
            email=f"admin-{uuid4().hex[:8]}@example.com",
            password_hash="test-hash",
            full_name="Test Admin",
            role="admin",
            is_active=True,
        )
        session.add(admin)
        await session.commit()
        admin_id = admin.id

    return order_id, payment_id, product_id, admin_id


@pytest.mark.asyncio
async def test_payment_review_fulfilment_reacquires_released_stock(session_factory) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        order, payment = await resolve_payment_review(
            session, order_id=order_id, admin_user_id=admin_id, action="fulfill",
            external_reference="provider-case-fulfil-001",
            note="Stock checked and available for fulfilment.",
        )
        assert order.status == "paid"
        assert payment.id == payment_id and payment.status == "succeeded"

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        reservation = (await session.execute(select(InventoryReservation))).scalar_one()
        assert product is not None and product.stock_quantity == 3
        assert order is not None and order.status == "paid"
        assert payment is not None and payment.status == "succeeded"
        assert reservation.status == "consumed"
        movements = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.order_id == order_id)
                    .order_by(InventoryMovement.created_at, InventoryMovement.id)
                )
            ).scalars().all()
        )
        assert [item.movement_type for item in movements] == [
            "order_reserved",
            "reservation_released",
            "payment_review_reacquired",
        ]
        assert [item.quantity_delta for item in movements] == [-2, 2, -2]
        assert [item.quantity_after for item in movements] == [3, 5, 3]


@pytest.mark.asyncio
async def test_payment_review_refund_records_external_refund_and_keeps_stock(
    session_factory,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        order, payment = await resolve_payment_review(
            session, order_id=order_id, admin_user_id=admin_id, action="refund_confirmed",
            external_reference="provider-refund-001",
            note="Refund was completed manually in provider dashboard.",
        )
        assert order.status == "cancelled"
        assert payment.id == payment_id and payment.status == "refunded"

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        reservation = (await session.execute(select(InventoryReservation))).scalar_one()
        assert product is not None and product.stock_quantity == 5
        assert reservation.status == "expired"


@pytest.mark.asyncio
async def test_payment_review_fulfilment_rejects_insufficient_restock(
    session_factory,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        async with session.begin():
            product = await session.get(Product, product_id, with_for_update=True)
            assert product is not None
            product.stock_quantity = 1

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="Недостаточно остатка"):
            await resolve_payment_review(
                session, order_id=order_id, admin_user_id=admin_id, action="fulfill",
                external_reference="provider-case-insufficient-001",
                note="Attempted fulfilment after checking inventory.",
            )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        product = await session.get(Product, product_id)
        assert order is not None and order.status == "payment_review"
        assert payment is not None and payment.status == "succeeded"
        assert product is not None and product.stock_quantity == 1


@pytest.mark.asyncio
async def test_payment_review_fulfilment_rejects_reservation_quantity_mismatch(
    session_factory,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        async with session.begin():
            reservation = (
                await session.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id
                    )
                )
            ).scalar_one()
            reservation.quantity = 1

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="количество резервов"):
            await resolve_payment_review(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                action="fulfill",
                external_reference="provider-case-wrong-quantity",
                note="Reservation quantity mismatch must block fulfilment.",
            )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        product = await session.get(Product, product_id)
        reservation = (
            await session.execute(
                select(InventoryReservation).where(
                    InventoryReservation.order_id == order_id
                )
            )
        ).scalar_one()
        assert order is not None and order.status == "payment_review"
        assert payment is not None and payment.status == "succeeded"
        assert product is not None and product.stock_quantity == 5
        assert reservation.status == "expired" and reservation.quantity == 1


@pytest.mark.asyncio
async def test_payment_review_fulfilment_rejects_reservation_for_wrong_product(
    session_factory,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        async with session.begin():
            other_product = Product(
                name="Replacement item",
                slug=f"replacement-{uuid4().hex[:8]}",
                price=Decimal("9.90"),
                currency="EUR",
                stock_quantity=10,
            )
            session.add(other_product)
            await session.flush()
            reservation = (
                await session.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id
                    )
                )
            ).scalar_one()
            reservation.product_id = other_product.id
            other_product_id = other_product.id

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="не совпадают"):
            await resolve_payment_review(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                action="fulfill",
                external_reference="provider-case-wrong-product",
                note="Reservation product mismatch must block fulfilment.",
            )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        product = await session.get(Product, product_id)
        other_product = await session.get(Product, other_product_id)
        assert order is not None and order.status == "payment_review"
        assert payment is not None and payment.status == "succeeded"
        assert product is not None and product.stock_quantity == 5
        assert other_product is not None and other_product.stock_quantity == 10


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [("amount", Decimal("0.01")), ("currency", "USD")],
)
@pytest.mark.asyncio
async def test_payment_review_rejects_payment_amount_or_currency_mismatch(
    session_factory, field: str, invalid_value,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        async with session.begin():
            payment = await session.get(Payment, payment_id, with_for_update=True)
            assert payment is not None
            setattr(payment, field, invalid_value)

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="Сумма или валюта"):
            await resolve_payment_review(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                action="fulfill",
                external_reference="provider-case-financial-mismatch",
                note="Financial mismatch must block manual reconciliation.",
            )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        product = await session.get(Product, product_id)
        assert order is not None and order.status == "payment_review"
        assert payment is not None and payment.status == "succeeded"
        assert product is not None and product.stock_quantity == 5


@pytest.mark.asyncio
async def test_refunded_payment_replay_stays_refunded_and_does_not_reopen_order(
    session_factory,
) -> None:
    order_id, payment_id, product_id, admin_id = await create_payment_review_case(
        session_factory
    )
    async with session_factory() as session:
        await resolve_payment_review(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            action="refund_confirmed",
            external_reference="provider-refund-replay-001",
            note="Refund was completed before replaying the Telegram update.",
        )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        assert order is not None and payment is not None
        currency = payment.currency
        total_amount = to_minor_units(order.total, order.currency)
        telegram_charge_id = payment.telegram_payment_charge_id
        provider_charge_id = payment.provider_payment_id

    async with session_factory() as session:
        result = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency=currency,
            total_amount=total_amount,
            telegram_charge_id=telegram_charge_id,
            provider_charge_id=provider_charge_id,
        )
        assert result == "duplicate"

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        product = await session.get(Product, product_id)
        assert order is not None and order.status == "cancelled"
        assert payment is not None and payment.status == "refunded"
        assert product is not None and product.stock_quantity == 5



@pytest.mark.asyncio
async def test_admin_releases_verified_stale_checkout_and_allows_new_attempt(
    session_factory,
) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        order_number = order.order_number

    async with session_factory() as session:
        first_payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        first_payment_id = first_payment.id
        amount = to_minor_units(order.total, "EUR")
        assert await validate_pre_checkout(
            session,
            payment_id=first_payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    admin_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )

    async with session_factory() as session:
        async with session.begin():
            payment = await session.get(Payment, first_payment_id)
            assert payment is not None
            payment.telegram_payment_charge_id = "already-charged"
    async with session_factory() as session:
        with pytest.raises(PaymentError, match="идентификатором списания"):
            await release_stale_telegram_checkout(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                external_reference="provider-check-2026-001",
                note="Проверено в кабинете провайдера: списания и операции в обработке отсутствуют.",
            )
    async with session_factory() as session:
        async with session.begin():
            payment = await session.get(Payment, first_payment_id)
            assert payment is not None
            payment.telegram_payment_charge_id = None

    async with session_factory() as session:
        released_payment, order = await release_stale_telegram_checkout(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            external_reference="provider-check-2026-001",
            note="Проверено в кабинете провайдера: списания и операции в обработке отсутствуют.",
        )
        assert released_payment.id == first_payment_id
        assert released_payment.status == "failed"
        assert order.status == "awaiting_payment"

    async with session_factory() as session:
        assert not await validate_pre_checkout(
            session,
            payment_id=first_payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    async with session_factory() as session:
        second_payment, _ = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        assert second_payment.id != first_payment_id
        assert second_payment.status == "pending"

    async with session_factory() as session:
        audit = (
            await session.execute(
                select(AdminAuditLog).where(
                    AdminAuditLog.action == "payment.checkout_released"
                )
            )
        ).scalar_one()
        assert audit.admin_user_id == admin_id
        assert audit.entity_id == str(first_payment_id)
        assert audit.details["external_reference"] == "provider-check-2026-001"


@pytest.mark.asyncio
async def test_admin_releases_stale_checkout_after_order_expired(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        assert await validate_pre_checkout(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=to_minor_units(order.total, "EUR"),
        )

    async with session_factory() as session:
        released = await expire_inventory_reservations(
            session,
            now=datetime.now(UTC) + timedelta(minutes=16),
        )
        assert released == 1

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        assert order is not None and order.status == "expired"

    admin_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )

    async with session_factory() as session:
        released_payment, order = await release_stale_telegram_checkout(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            external_reference="provider-check-2026-002",
            note="Проверено в кабинете провайдера: списания и операции в обработке отсутствуют.",
        )
        assert released_payment.id == payment_id
        assert released_payment.status == "failed"
        assert order.status == "expired"

    async with session_factory() as session:
        with pytest.raises(PaymentError, match="больше не ожидает оплаты"):
            await prepare_telegram_payment(
                session,
                order_number=order_number,
                telegram_user_id=987654321,
                currency="EUR",
            )

    async with session_factory() as session:
        audit = (
            await session.execute(
                select(AdminAuditLog).where(
                    AdminAuditLog.action == "payment.checkout_released"
                )
            )
        ).scalar_one()
        assert audit.admin_user_id == admin_id
        assert audit.entity_id == str(payment_id)
        assert audit.details["external_reference"] == "provider-check-2026-002"


@pytest.mark.asyncio
async def test_concurrent_prepare_telegram_payment_reuses_one_pending_attempt(
    session_factory,
) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async def prepare_once():
        async with session_factory() as session:
            payment, _ = await prepare_telegram_payment(
                session,
                order_number=order_number,
                telegram_user_id=987654321,
                currency="EUR",
            )
            return payment.id

    first_id, second_id = await asyncio.gather(prepare_once(), prepare_once())
    assert first_id == second_id

    async with session_factory() as session:
        payments = list(
            (
                await session.execute(
                    select(Payment).where(Payment.order_id == order.id)
                )
            ).scalars().all()
        )
        assert len(payments) == 1
        assert payments[0].status == "pending"


@pytest.mark.asyncio
async def test_concurrent_pre_checkout_accepts_only_one_attempt(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async def validate_once():
        async with session_factory() as session:
            return await validate_pre_checkout(
                session,
                payment_id=payment_id,
                telegram_user_id=987654321,
                currency="EUR",
                total_amount=amount,
            )

    first, second = await asyncio.gather(validate_once(), validate_once())
    assert sorted([first, second]) == [False, True]

    async with session_factory() as session:
        payment = await session.get(Payment, payment_id)
        assert payment is not None
        assert payment.status == "processing"


@pytest.mark.asyncio
async def test_concurrent_successful_payment_replay_is_idempotent(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async def record_once():
        async with session_factory() as session:
            return await record_successful_telegram_payment(
                session,
                payment_id=payment_id,
                telegram_user_id=987654321,
                currency="EUR",
                total_amount=amount,
                telegram_charge_id="concurrent-telegram-charge",
                provider_charge_id=None,
            )

    results = await asyncio.gather(record_once(), record_once())
    assert sorted(results) == ["duplicate", "paid"]

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        reservations = list(
            (
                await session.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id
                    )
                )
            ).scalars().all()
        )
        assert order is not None and order.status == "paid"
        assert payment is not None and payment.status == "succeeded"
        assert len(reservations) == 1
        assert reservations[0].status == "consumed"



@pytest.mark.asyncio
async def test_payment_review_blocks_fulfilment_while_another_checkout_is_processing(
    session_factory,
) -> None:
    customer_id, product_id = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        order_number = order.order_number

    async with session_factory() as session:
        first_payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        first_payment_id = first_payment.id
        amount = to_minor_units(order.total, "EUR")
        assert await validate_pre_checkout(
            session,
            payment_id=first_payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    admin_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )

    async with session_factory() as session:
        await release_stale_telegram_checkout(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            external_reference="provider-check-before-retry",
            note="Проверено у провайдера: первая попытка не списана и не обрабатывается.",
        )

    async with session_factory() as session:
        second_payment, _ = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        second_payment_id = second_payment.id
        assert second_payment_id != first_payment_id
        assert await validate_pre_checkout(
            session,
            payment_id=second_payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    async with session_factory() as session:
        result = await record_successful_telegram_payment(
            session,
            payment_id=first_payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id="late-charge-from-released-attempt",
            provider_charge_id=None,
        )
        assert result == "manual_review"

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="остаются платежи"):
            await resolve_payment_review(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                action="fulfill",
                external_reference="provider-review",
                note="Нельзя подтверждать выполнение, пока вторая попытка оплаты обрабатывается.",
            )

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        first_payment = await session.get(Payment, first_payment_id)
        second_payment = await session.get(Payment, second_payment_id)
        product = await session.get(Product, product_id)
        assert order is not None and order.status == "payment_review"
        assert first_payment is not None and first_payment.status == "succeeded"
        assert second_payment is not None and second_payment.status == "processing"
        assert product is not None and product.stock_quantity == 3



@pytest.mark.asyncio
async def test_multiple_successful_payments_require_external_refund_for_every_extra_charge(
    session_factory,
) -> None:
    customer_id, product_id = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        amount = order.total
        product_before = await session.get(Product, product_id)
        stock_before = product_before.stock_quantity

    admin_id = uuid4()
    retained_id = uuid4()
    extra_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )
            session.add_all(
                [
                    Payment(
                        id=retained_id,
                        order_id=order_id,
                        provider="telegram",
                        status="succeeded",
                        amount=amount,
                        currency="EUR",
                        idempotency_key=f"multi-retained-{uuid4().hex}",
                        telegram_payment_charge_id=f"multi-charge-{uuid4().hex}",
                    ),
                    Payment(
                        id=extra_id,
                        order_id=order_id,
                        provider="telegram",
                        status="succeeded",
                        amount=amount,
                        currency="EUR",
                        idempotency_key=f"multi-extra-{uuid4().hex}",
                        telegram_payment_charge_id=f"multi-charge-{uuid4().hex}",
                    ),
                ]
            )
            order = await session.get(Order, order_id)
            assert order is not None
            order.status = "payment_review"

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="каждого дополнительного платежа"):
            await resolve_multiple_successful_payments(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                fulfil_payment_id=retained_id,
                refund_confirmations=[],
            )

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="сумма и валюта возврата"):
            await resolve_multiple_successful_payments(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                fulfil_payment_id=retained_id,
                refund_confirmations=[
                    {
                        "payment_id": extra_id,
                        "refund_amount": amount - Decimal("0.01"),
                        "refund_currency": "EUR",
                        "external_reference": "provider-refund-duplicate-001",
                        "note": "Сумма возврата не совпадает с полной суммой списания.",
                    }
                ],
            )

    # Expire the original reservation so the reconciliation must reacquire stock.
    async with session_factory() as session:
        async with session.begin():
            reservation = (
                await session.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id
                    )
                )
            ).scalar_one()
            reservation.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    async with session_factory() as session:
        released = await expire_inventory_reservations(session, now=datetime.now(UTC))
        assert released == 1

    async with session_factory() as session:
        order, retained, refunded = await resolve_multiple_successful_payments(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            fulfil_payment_id=retained_id,
            refund_confirmations=[
                {
                    "payment_id": extra_id,
                    "refund_amount": amount,
                    "refund_currency": "EUR",
                    "external_reference": "provider-refund-duplicate-001",
                    "note": "Дополнительное списание возвращено в кабинете провайдера.",
                }
            ],
        )
        assert order.status == "paid"
        assert retained.id == retained_id
        assert retained.status == "succeeded"
        assert [payment.id for payment in refunded] == [extra_id]
        assert refunded[0].status == "refunded"

    async with session_factory() as session:
        order = await session.get(Order, order_id)
        retained = await session.get(Payment, retained_id)
        extra = await session.get(Payment, extra_id)
        product = await session.get(Product, product_id)
        reservations = list(
            (
                await session.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id
                    )
                )
            ).scalars().all()
        )
        audits = list(
            (
                await session.execute(
                    select(AdminAuditLog).where(
                        AdminAuditLog.entity_type == "payment",
                        AdminAuditLog.entity_id == str(extra_id),
                    )
                )
            ).scalars().all()
        )
        assert order is not None and order.status == "paid"
        assert retained is not None and retained.status == "succeeded"
        assert extra is not None and extra.status == "refunded"
        assert product is not None and product.stock_quantity == stock_before
        movement_rows = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.order_id == order_id)
                    .order_by(InventoryMovement.movement_number)
                )
            ).scalars().all()
        )
        assert [row.movement_type for row in movement_rows] == [
            "order_reserved",
            "reservation_released",
            "payment_review_reacquired",
        ]
        assert [row.quantity_delta for row in movement_rows] == [-2, 2, -2]
        assert [row.quantity_after for row in movement_rows] == [3, 5, 3]
        assert reservations and all(item.status == "consumed" for item in reservations)
        assert any(
            audit.action == "payment_review.additional_payment_refund_recorded"
            for audit in audits
        )


@pytest.mark.asyncio
async def test_payment_confirmation_racing_reservation_expiry_is_serialized(
    session_factory,
) -> None:
    customer_id, product_id = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async def confirm_payment() -> str:
        async with session_factory() as session:
            return await record_successful_telegram_payment(
                session,
                payment_id=payment_id,
                telegram_user_id=987654321,
                currency="EUR",
                total_amount=amount,
                telegram_charge_id="telegram-charge-expiry-race",
                provider_charge_id="provider-charge-expiry-race",
            )

    async def expire_reservation() -> int:
        async with session_factory() as session:
            return await expire_inventory_reservations(
                session,
                now=datetime.now(UTC) + timedelta(minutes=16),
            )

    payment_outcome, released = await asyncio.gather(
        confirm_payment(),
        expire_reservation(),
    )

    async with session_factory() as session:
        order = (
            await session.execute(select(Order).where(Order.order_number == order_number))
        ).scalar_one()
        payment = await session.get(Payment, payment_id)
        reservation = (await session.execute(select(InventoryReservation))).scalar_one()
        product = await session.get(Product, product_id)

        assert payment is not None and payment.status == "succeeded"
        assert product is not None
        if payment_outcome == "paid":
            assert released == 0
            assert order.status == "paid"
            assert reservation.status == "consumed"
            assert product.stock_quantity == 3
        else:
            assert payment_outcome == "manual_review"
            assert released == 1
            assert order.status == "payment_review"
            assert reservation.status == "expired"
            assert product.stock_quantity == 5


@pytest.mark.asyncio
async def test_replayed_successful_payment_is_idempotent(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    charge_id = f"telegram-replay-{uuid4().hex}"
    async with session_factory() as session:
        first_result = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id=charge_id,
            provider_charge_id=None,
        )
        assert first_result == "paid"

    async with session_factory() as session:
        replay_result = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id=charge_id,
            provider_charge_id=None,
        )
        assert replay_result == "duplicate"

    async with session_factory() as session:
        order = (
            await session.execute(select(Order).where(Order.order_number == order_number))
        ).scalar_one()
        payment = await session.get(Payment, payment_id)
        reservation = (
            await session.execute(
                select(InventoryReservation).where(InventoryReservation.order_id == order.id)
            )
        ).scalar_one()
        product = await session.get(Product, product_id)

        assert order.status == "paid"
        assert payment is not None and payment.status == "succeeded"
        assert payment.telegram_payment_charge_id == charge_id
        assert payment.provider_payment_id is None
        assert reservation.status == "consumed"
        assert product is not None and product.stock_quantity == 3


@pytest.mark.asyncio
async def test_full_refund_requires_every_successful_payment_and_restores_stock_once(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=5, quantity=2)
    admin_id = uuid4()
    first_payment_id = uuid4()
    second_payment_id = uuid4()
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        amount = order.total
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )
            session.add_all(
                [
                    Payment(
                        id=first_payment_id,
                        order_id=order_id,
                        provider="telegram",
                        status="succeeded",
                        amount=amount,
                        currency="EUR",
                        idempotency_key=f"full-refund-first-{uuid4().hex}",
                        telegram_payment_charge_id=f"full-refund-charge-{uuid4().hex}",
                    ),
                    Payment(
                        id=second_payment_id,
                        order_id=order_id,
                        provider="telegram",
                        status="succeeded",
                        amount=amount,
                        currency="EUR",
                        idempotency_key=f"full-refund-second-{uuid4().hex}",
                        telegram_payment_charge_id=f"full-refund-charge-{uuid4().hex}",
                    ),
                ]
            )
            order.status = "payment_review"

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="каждого успешного списания"):
            await refund_all_successful_payments(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                refund_confirmations=[
                    {
                        "payment_id": first_payment_id,
                        "refund_amount": amount,
                        "refund_currency": "EUR",
                        "external_reference": "provider-full-refund-001",
                        "note": "Первое списание возвращено у провайдера.",
                    }
                ],
            )

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        assert product is not None and product.stock_quantity == 3
        order = await session.get(Order, order_id)
        assert order is not None and order.status == "payment_review"

    confirmations = [
        {
            "payment_id": first_payment_id,
            "refund_amount": amount,
            "refund_currency": "EUR",
            "external_reference": "provider-full-refund-001",
            "note": "Первое списание возвращено у провайдера.",
        },
        {
            "payment_id": second_payment_id,
            "refund_amount": amount,
            "refund_currency": "EUR",
            "external_reference": "provider-full-refund-002",
            "note": "Второе списание возвращено у провайдера.",
        },
    ]
    async with session_factory() as session:
        order, refunded = await refund_all_successful_payments(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            refund_confirmations=confirmations,
        )
        assert order.status == "cancelled"
        assert {payment.id for payment in refunded} == {first_payment_id, second_payment_id}
        assert all(payment.status == "refunded" for payment in refunded)

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        payments = list(
            (
                await session.execute(select(Payment).where(Payment.order_id == order_id))
            ).scalars().all()
        )
        order = await session.get(Order, order_id)
        reservations = list(
            (
                await session.execute(
                    select(InventoryReservation).where(InventoryReservation.order_id == order_id)
                )
            ).scalars().all()
        )
        audits = list(
            (
                await session.execute(
                    select(AdminAuditLog).where(
                        AdminAuditLog.entity_type == "payment",
                        AdminAuditLog.action == "payment_review.full_refund_recorded",
                    )
                )
            ).scalars().all()
        )
        assert product is not None and product.stock_quantity == 5
        assert {payment.id for payment in payments} == {first_payment_id, second_payment_id}
        assert all(payment.status == "refunded" for payment in payments)
        assert order is not None and order.status == "cancelled"
        assert reservations and all(item.status == "expired" for item in reservations)
        assert len(audits) == 2
        movements = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.order_id == order_id)
                    .order_by(InventoryMovement.created_at, InventoryMovement.id)
                )
            ).scalars().all()
        )
        assert [item.movement_type for item in movements] == [
            "order_reserved",
            "payment_review_refund_restocked",
        ]
        assert [item.quantity_delta for item in movements] == [-2, 2]
        assert [item.quantity_after for item in movements] == [3, 5]

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="только для заказа на ручной проверке"):
            await refund_all_successful_payments(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                refund_confirmations=confirmations,
            )

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        assert product is not None and product.stock_quantity == 5


@pytest.mark.asyncio
async def test_full_refund_rejects_consumed_reservations_without_inventing_stock(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=5, quantity=2)
    admin_id = uuid4()
    payment_id = uuid4()
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        amount = order.total
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )
            session.add(
                Payment(
                    id=payment_id,
                    order_id=order_id,
                    provider="telegram",
                    status="succeeded",
                    amount=amount,
                    currency="EUR",
                    idempotency_key=f"consumed-refund-{uuid4().hex}",
                    telegram_payment_charge_id=f"consumed-refund-charge-{uuid4().hex}",
                )
            )
            reservation = (
                await session.execute(
                    select(InventoryReservation).where(InventoryReservation.order_id == order_id)
                )
            ).scalar_one()
            reservation.status = "consumed"
            order.status = "payment_review"

    async with session_factory() as session:
        with pytest.raises(PaymentReviewError, match="потреблённые резервы"):
            await refund_all_successful_payments(
                session,
                order_id=order_id,
                admin_user_id=admin_id,
                refund_confirmations=[
                    {
                        "payment_id": payment_id,
                        "refund_amount": amount,
                        "refund_currency": "EUR",
                        "external_reference": "provider-consumed-refund-001",
                        "note": "Денежный возврат выполнен у провайдера.",
                    }
                ],
            )

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        payment = await session.get(Payment, payment_id)
        order = await session.get(Order, order_id)
        reservation = (
            await session.execute(
                select(InventoryReservation).where(InventoryReservation.order_id == order_id)
            )
        ).scalar_one()
        assert product is not None and product.stock_quantity == 3
        assert payment is not None and payment.status == "succeeded"
        assert order is not None and order.status == "payment_review"
        assert reservation.status == "consumed"


@pytest.mark.asyncio
async def test_concurrent_full_refund_requests_restore_inventory_once(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=5, quantity=2)
    admin_id = uuid4()
    payment_id = uuid4()
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id
        amount = order.total
        async with session.begin():
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )
            session.add(
                Payment(
                    id=payment_id,
                    order_id=order_id,
                    provider="telegram",
                    status="succeeded",
                    amount=amount,
                    currency="EUR",
                    idempotency_key=f"concurrent-full-refund-{uuid4().hex}",
                    telegram_payment_charge_id=f"concurrent-full-refund-charge-{uuid4().hex}",
                )
            )
            order.status = "payment_review"

    confirmation = [
        {
            "payment_id": payment_id,
            "refund_amount": amount,
            "refund_currency": "EUR",
            "external_reference": "provider-concurrent-refund-001",
            "note": "Возврат подтверждён во внешнем кабинете.",
        }
    ]

    async def attempt_refund():
        async with session_factory() as session:
            try:
                await refund_all_successful_payments(
                    session,
                    order_id=order_id,
                    admin_user_id=admin_id,
                    refund_confirmations=confirmation,
                )
                return "success"
            except PaymentReviewError:
                return "rejected"

    results = await asyncio.gather(attempt_refund(), attempt_refund())
    assert sorted(results) == ["rejected", "success"]

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        payment = await session.get(Payment, payment_id)
        order = await session.get(Order, order_id)
        audit_rows = list(
            (
                await session.execute(
                    select(AdminAuditLog).where(
                        AdminAuditLog.entity_type == "payment",
                        AdminAuditLog.entity_id == str(payment_id),
                        AdminAuditLog.action == "payment_review.full_refund_recorded",
                    )
                )
            ).scalars().all()
        )
        assert product is not None and product.stock_quantity == 5
        assert payment is not None and payment.status == "refunded"
        assert order is not None and order.status == "cancelled"
        assert len(audit_rows) == 1


@pytest.mark.asyncio
async def test_full_refund_restores_only_live_reservations_after_partial_expiry(session_factory) -> None:
    async with session_factory() as session:
        async with session.begin():
            customer = Customer(telegram_user_id=987654322, first_name="Partial expiry")
            first = Product(
                name="First item",
                slug=f"first-item-{uuid4().hex[:8]}",
                price=Decimal("10.00"),
                currency="EUR",
                stock_quantity=5,
            )
            second = Product(
                name="Second item",
                slug=f"second-item-{uuid4().hex[:8]}",
                price=Decimal("15.00"),
                currency="EUR",
                stock_quantity=5,
            )
            session.add_all([customer, first, second])
            await session.flush()
            cart = Cart(customer_id=customer.id)
            session.add(cart)
            await session.flush()
            session.add_all(
                [
                    CartItem(cart_id=cart.id, product_id=first.id, quantity=1),
                    CartItem(cart_id=cart.id, product_id=second.id, quantity=1),
                ]
            )
            await session.flush()
            customer_id, first_id, second_id = customer.id, first.id, second.id

    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id, amount = order.id, order.total

    payment_id = uuid4()
    admin_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            reservations = list(
                (
                    await session.execute(
                        select(InventoryReservation)
                        .where(InventoryReservation.order_id == order_id)
                        .order_by(InventoryReservation.product_id)
                    )
                ).scalars().all()
            )
            assert len(reservations) == 2
            reservations[0].expires_at = datetime.now(UTC) - timedelta(minutes=1)
            session.add(
                AdminUser(
                    id=admin_id,
                    email=f"owner-{uuid4().hex[:8]}@example.com",
                    full_name="Test Owner",
                    password_hash="test-hash",
                    role="owner",
                    is_active=True,
                )
            )
            session.add(
                Payment(
                    id=payment_id,
                    order_id=order_id,
                    provider="telegram",
                    status="succeeded",
                    amount=amount,
                    currency="EUR",
                    idempotency_key=f"partial-expiry-refund-{uuid4().hex}",
                    telegram_payment_charge_id=f"partial-expiry-charge-{uuid4().hex}",
                )
            )

    async with session_factory() as session:
        released = await expire_inventory_reservations(session, now=datetime.now(UTC))
        assert released == 1

    async with session_factory() as session:
        async with session.begin():
            order = await session.get(Order, order_id)
            reservations = list(
                (
                    await session.execute(
                        select(InventoryReservation)
                        .where(InventoryReservation.order_id == order_id)
                        .order_by(InventoryReservation.product_id)
                    )
                ).scalars().all()
            )
            first_product = await session.get(Product, first_id)
            second_product = await session.get(Product, second_id)
            assert order is not None and order.status == "awaiting_payment"
            assert sorted(item.status for item in reservations) == ["active", "expired"]
            assert first_product is not None and second_product is not None
            assert first_product.stock_quantity + second_product.stock_quantity == 9
            order.status = "payment_review"

    async with session_factory() as session:
        order, refunded = await refund_all_successful_payments(
            session,
            order_id=order_id,
            admin_user_id=admin_id,
            refund_confirmations=[
                {
                    "payment_id": payment_id,
                    "refund_amount": amount,
                    "refund_currency": "EUR",
                    "external_reference": "provider-partial-expiry-refund",
                    "note": "Полный возврат подтверждён у провайдера.",
                }
            ],
        )
        assert order.status == "cancelled"
        assert len(refunded) == 1

    async with session_factory() as session:
        first_product = await session.get(Product, first_id)
        second_product = await session.get(Product, second_id)
        reservations = list(
            (
                await session.execute(
                    select(InventoryReservation).where(InventoryReservation.order_id == order_id)
                )
            ).scalars().all()
        )
        assert first_product is not None and first_product.stock_quantity == 5
        assert second_product is not None and second_product.stock_quantity == 5
        assert len(reservations) == 2
        assert all(item.status == "expired" for item in reservations)


@pytest.mark.asyncio
async def test_inventory_movement_records_admin_adjustment_and_balance_snapshot(session_factory) -> None:
    _, product_id = await seed_cart(session_factory, stock=5, quantity=1)
    admin_id = uuid4()
    async with session_factory() as session:
        async with session.begin():
            admin = AdminUser(
                id=admin_id,
                email=f"inventory-admin-{uuid4().hex[:8]}@example.com",
                password_hash="test-hash",
                full_name="Inventory Admin",
                role="admin",
                is_active=True,
            )
            product = await session.get(Product, product_id, with_for_update=True)
            assert product is not None
            session.add(admin)
            product.stock_quantity = 8
            record_inventory_movement(
                session,
                product=product,
                quantity_delta=3,
                movement_type="admin_adjustment",
                idempotency_key=f"test-admin-adjustment:{uuid4()}",
                admin_user_id=admin_id,
                note="Пополнение для проверки журнала.",
            )

    async with session_factory() as session:
        movement = (
            await session.execute(
                select(InventoryMovement).where(
                    InventoryMovement.movement_type == "admin_adjustment"
                )
            )
        ).scalar_one()
        product = await session.get(Product, product_id)
        assert product is not None and product.stock_quantity == 8
        assert movement.product_id == product_id
        assert movement.admin_user_id == admin_id
        assert movement.quantity_delta == 3
        assert movement.quantity_after == 8




@pytest.mark.asyncio
async def test_inventory_movement_number_orders_same_transaction_changes(session_factory) -> None:
    async with session_factory() as session:
        async with session.begin():
            product = Product(
                name="Sequential stock",
                slug=f"sequential-stock-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=3,
            )
            session.add(product)
            await session.flush()

            product.stock_quantity = 4
            record_inventory_movement(
                session,
                product=product,
                quantity_delta=1,
                movement_type="admin_adjustment",
                idempotency_key=f"test-sequence:{uuid4()}",
            )
            product.stock_quantity = 6
            record_inventory_movement(
                session,
                product=product,
                quantity_delta=2,
                movement_type="admin_adjustment",
                idempotency_key=f"test-sequence:{uuid4()}",
            )
            await session.flush()
            product_id = product.id

    async with session_factory() as session:
        movements = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.product_id == product_id)
                    .order_by(InventoryMovement.movement_number)
                )
            ).scalars().all()
        )

    assert [movement.movement_number for movement in movements] == sorted(
        movement.movement_number for movement in movements
    )
    assert [movement.quantity_after for movement in movements] == [4, 6]


@pytest.mark.asyncio
async def test_inventory_reconciliation_reports_only_balance_mismatches(session_factory) -> None:
    async with session_factory() as session:
        async with session.begin():
            matching_zero = Product(
                name="Matching zero",
                slug=f"matching-zero-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=0,
            )
            missing_ledger = Product(
                name="Missing ledger",
                slug=f"missing-ledger-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=7,
            )
            matching_ledger = Product(
                name="Matching ledger",
                slug=f"matching-ledger-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=5,
            )
            divergent_ledger = Product(
                name="Divergent ledger",
                slug=f"divergent-ledger-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=6,
            )
            session.add_all([matching_zero, missing_ledger, matching_ledger, divergent_ledger])
            await session.flush()
            session.add_all([
                InventoryMovement(
                    product_id=matching_ledger.id,
                    movement_type="opening_balance",
                    quantity_delta=5,
                    quantity_after=5,
                    idempotency_key=f"test-reconcile:{uuid4()}",
                ),
                InventoryMovement(
                    product_id=divergent_ledger.id,
                    movement_type="opening_balance",
                    quantity_delta=4,
                    quantity_after=4,
                    idempotency_key=f"test-reconcile:{uuid4()}",
                ),
            ])

    async with session_factory() as session:
        total_products, mismatch_count, rows = await get_inventory_reconciliation(
            session,
            limit=100,
            offset=0,
        )

    assert total_products == 4
    assert mismatch_count == 2
    by_name = {row["product_name"]: row for row in rows}
    assert by_name["Missing ledger"]["current_quantity"] == 7
    assert by_name["Missing ledger"]["ledger_quantity"] == 0
    assert by_name["Missing ledger"]["difference"] == 7
    assert by_name["Divergent ledger"]["current_quantity"] == 6
    assert by_name["Divergent ledger"]["ledger_quantity"] == 4
    assert by_name["Divergent ledger"]["difference"] == 2
    assert "Matching zero" not in by_name
    assert "Matching ledger" not in by_name



@pytest.mark.asyncio
async def test_inventory_ledger_integrity_detects_broken_intermediate_movement(
    session_factory,
) -> None:
    async with session_factory() as session:
        async with session.begin():
            valid_product = Product(
                name="Valid ledger chain",
                slug=f"valid-ledger-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=7,
            )
            broken_product = Product(
                name="Broken ledger chain",
                slug=f"broken-ledger-{uuid4().hex[:8]}",
                price=Decimal("1.00"),
                currency="EUR",
                stock_quantity=99,
            )
            session.add_all([valid_product, broken_product])
            await session.flush()
            session.add_all([
                InventoryMovement(
                    product_id=valid_product.id,
                    movement_type="opening_balance",
                    quantity_delta=10,
                    quantity_after=10,
                    idempotency_key=f"test-chain:{uuid4()}",
                ),
                InventoryMovement(
                    product_id=valid_product.id,
                    movement_type="order_reserved",
                    quantity_delta=-3,
                    quantity_after=7,
                    idempotency_key=f"test-chain:{uuid4()}",
                ),
                InventoryMovement(
                    product_id=broken_product.id,
                    movement_type="opening_balance",
                    quantity_delta=8,
                    quantity_after=8,
                    idempotency_key=f"test-chain:{uuid4()}",
                ),
                InventoryMovement(
                    product_id=broken_product.id,
                    movement_type="admin_adjustment",
                    quantity_delta=2,
                    quantity_after=99,
                    idempotency_key=f"test-chain:{uuid4()}",
                ),
            ])

    async with session_factory() as session:
        total_movements, mismatch_count, rows = await get_inventory_ledger_integrity(
            session,
            limit=100,
            offset=0,
        )

    assert total_movements == 4
    assert mismatch_count == 1
    mismatch = rows[0]
    assert mismatch["product_name"] == "Broken ledger chain"
    assert mismatch["previous_quantity"] == 8
    assert mismatch["quantity_delta"] == 2
    assert mismatch["expected_quantity"] == 10
    assert mismatch["actual_quantity"] == 99


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ["wrong_product", "wrong_quantity"])
async def test_payment_rejects_reservation_product_or_quantity_mismatch(
    session_factory, corruption: str
) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        payment, order = await prepare_telegram_payment(
            session,
            order_number=order_number,
            telegram_user_id=987654321,
            currency="EUR",
        )
        payment_id = payment.id
        amount = to_minor_units(order.total, "EUR")

    async with session_factory() as session:
        async with session.begin():
            reservation = (await session.execute(select(InventoryReservation))).scalar_one()
            if corruption == "wrong_quantity":
                reservation.quantity += 1
            else:
                unrelated_product = Product(
                    name="Unrelated item",
                    slug=f"unrelated-{uuid4().hex[:8]}",
                    price=Decimal("5.00"),
                    currency="EUR",
                    stock_quantity=10,
                )
                session.add(unrelated_product)
                await session.flush()
                reservation.product_id = unrelated_product.id

    async with session_factory() as session:
        assert not await validate_pre_checkout(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
        )

    async with session_factory() as session:
        outcome = await record_successful_telegram_payment(
            session,
            payment_id=payment_id,
            telegram_user_id=987654321,
            currency="EUR",
            total_amount=amount,
            telegram_charge_id=f"mismatch-{corruption}-{uuid4().hex}",
            provider_charge_id=None,
        )
        assert outcome == "manual_review"

    async with session_factory() as session:
        order = (await session.execute(
            select(Order).where(Order.order_number == order_number)
        )).scalar_one()
        payment = await session.get(Payment, payment_id)
        assert order.status == "payment_review"
        assert payment is not None and payment.status == "succeeded"


@pytest.mark.asyncio
async def test_prepare_payment_rejects_reservation_for_wrong_product(session_factory) -> None:
    customer_id, _ = await seed_cart(session_factory)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_number = order.order_number

    async with session_factory() as session:
        async with session.begin():
            reservation = (await session.execute(select(InventoryReservation))).scalar_one()
            unrelated_product = Product(
                name="Unrelated item",
                slug=f"unrelated-{uuid4().hex[:8]}",
                price=Decimal("5.00"),
                currency="EUR",
                stock_quantity=10,
            )
            session.add(unrelated_product)
            await session.flush()
            reservation.product_id = unrelated_product.id

    async with session_factory() as session:
        with pytest.raises(PaymentError, match="Резерв товара истёк или неполон"):
            await prepare_telegram_payment(
                session,
                order_number=order_number,
                telegram_user_id=987654321,
                currency="EUR",
            )


@pytest.mark.asyncio
async def test_concurrent_expiry_releases_reservation_and_stock_once(session_factory) -> None:
    customer_id, product_id = await seed_cart(session_factory, stock=5, quantity=2)
    async with session_factory() as session:
        order = await create_order_from_cart(
            session,
            customer_id=customer_id,
            shipping_name="Alex Example",
            shipping_phone="+37120000000",
            shipping_address="Riga, Example street 1",
        )
        order_id = order.id

    expiry_time = datetime.now(UTC) + timedelta(minutes=16)

    async def expire_once() -> int:
        async with session_factory() as session:
            return await expire_inventory_reservations(session, now=expiry_time)

    released_counts = await asyncio.gather(expire_once(), expire_once())

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        order = await session.get(Order, order_id)
        reservation = (await session.execute(select(InventoryReservation))).scalar_one()
        movements = list(
            (
                await session.execute(
                    select(InventoryMovement)
                    .where(InventoryMovement.reservation_id == reservation.id)
                    .order_by(InventoryMovement.movement_number)
                )
            ).scalars().all()
        )

    assert sum(released_counts) == 1
    assert sorted(released_counts) == [0, 1]
    assert product is not None and product.stock_quantity == 5
    assert order is not None and order.status == "expired"
    assert reservation.status == "expired"
    assert [movement.movement_type for movement in movements] == [
        "order_reserved",
        "reservation_released",
    ]
    assert [movement.quantity_delta for movement in movements] == [-2, 2]
    assert [movement.quantity_after for movement in movements] == [3, 5]


@pytest.mark.asyncio
async def test_concurrent_checkouts_cannot_oversell_shared_product(session_factory) -> None:
    async with session_factory() as session:
        async with session.begin():
            product = Product(
                name="Limited stock item",
                slug=f"limited-stock-{uuid4().hex[:8]}",
                price=Decimal("10.00"),
                currency="EUR",
                stock_quantity=3,
            )
            customers = [
                Customer(telegram_user_id=987654321, first_name="First"),
                Customer(telegram_user_id=987654322, first_name="Second"),
            ]
            session.add(product)
            session.add_all(customers)
            await session.flush()
            for customer in customers:
                cart = Cart(customer_id=customer.id)
                session.add(cart)
                await session.flush()
                session.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=2))
            product_id = product.id
            customer_ids = [customer.id for customer in customers]

    async def checkout(customer_id):
        async with session_factory() as session:
            return await create_order_from_cart(
                session,
                customer_id=customer_id,
                shipping_name="Test Customer",
                shipping_phone="+37120000000",
                shipping_address="Riga, Example street 1",
            )

    outcomes = await asyncio.gather(
        *(checkout(customer_id) for customer_id in customer_ids),
        return_exceptions=True,
    )

    successful_orders = [outcome for outcome in outcomes if isinstance(outcome, Order)]
    failures = [outcome for outcome in outcomes if isinstance(outcome, CheckoutError)]
    assert len(successful_orders) == 1
    assert len(failures) == 1

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        orders = list((await session.execute(select(Order))).scalars().all())
        reservations = list(
            (await session.execute(select(InventoryReservation))).scalars().all()
        )
        movements = list(
            (await session.execute(select(InventoryMovement))).scalars().all()
        )

    assert product is not None and product.stock_quantity == 1
    assert len(orders) == 1
    assert len(reservations) == 1
    assert reservations[0].status == "active"
    assert reservations[0].quantity == 2
    assert [(movement.movement_type, movement.quantity_delta, movement.quantity_after)
            for movement in movements] == [("order_reserved", -2, 1)]
