import logging
from uuid import UUID

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import LabeledPrice, Message, PreCheckoutQuery

from app.core.config import settings
from app.db.session import AsyncSessionFactory
from app.services.payment_events import enqueue_payment_event
from app.services.payment_providers import TelegramPaymentProvider
from app.services.payments import (
    PaymentError,
    prepare_telegram_payment,
    validate_pre_checkout,
)

router = Router(name="telegram_payments")
logger = logging.getLogger(__name__)


def _provider_charge_id(value: str | None) -> str | None:
    """Return only the provider's identifier; never substitute Telegram's ID."""
    return value or None


@router.message(Command("pay"))
async def pay_command(message: Message) -> None:
    if message.chat.type != "private":
        await message.answer("Оплата доступна только в личном чате с ботом.")
        return
    if message.from_user is None or not message.text:
        return
    if not settings.telegram_payment_provider_token:
        await message.answer(
            "Тестовый платёжный провайдер не настроен. "
            "Добавьте TELEGRAM_PAYMENT_PROVIDER_TOKEN в .env."
        )
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Использование: /pay TS-НОМЕР_ЗАКАЗА")
        return

    order_number = parts[1].strip().upper()
    try:
        async with AsyncSessionFactory() as session:
            payment, order = await prepare_telegram_payment(
                session,
                order_number=order_number,
                telegram_user_id=message.from_user.id,
                currency=settings.payment_currency.upper(),
            )
        invoice = TelegramPaymentProvider(
            settings.telegram_payment_provider_token
        ).create_invoice(
            order_number=order.order_number,
            payment_id=str(payment.id),
            amount=order.total,
            currency=order.currency,
        )
        await message.answer_invoice(
            title=invoice.title,
            description=invoice.description,
            payload=invoice.payload,
            provider_token=invoice.provider_token,
            currency=invoice.currency,
            prices=[LabeledPrice(label=invoice.price_label, amount=invoice.amount)],
        )
    except PaymentError as exc:
        await message.answer(str(exc))
    except Exception:
        logger.exception("Could not create Telegram invoice for order %s", order_number)
        await message.answer("Не удалось создать счёт. Попробуйте позже.")


@router.pre_checkout_query()
async def pre_checkout_handler(query: PreCheckoutQuery) -> None:
    try:
        payment_id = UUID(query.invoice_payload)
        async with AsyncSessionFactory() as session:
            valid = await validate_pre_checkout(
                session,
                payment_id=payment_id,
                telegram_user_id=query.from_user.id,
                currency=query.currency,
                total_amount=query.total_amount,
            )
    except (ValueError, PaymentError):
        valid = False
    except Exception:
        logger.exception("Pre-checkout validation failed")
        valid = False

    if valid:
        await query.answer(ok=True)
    else:
        await query.answer(
            ok=False,
            error_message="Заказ больше недоступен или сумма счёта не совпадает. "
            "Вернитесь в магазин и создайте новый заказ.",
        )


@router.message(F.successful_payment)
async def successful_payment_handler(message: Message) -> None:
    successful = message.successful_payment
    if successful is None or message.from_user is None:
        return

    try:
        payment_id = UUID(successful.invoice_payload)
    except ValueError:
        logger.critical(
            "Telegram payment has an invalid invoice payload; manual reconciliation required. "
            "invoice_payload=%s telegram_charge_id=%s provider_charge_id=%s telegram_user_id=%s",
            successful.invoice_payload,
            successful.telegram_payment_charge_id,
            successful.provider_payment_charge_id,
            message.from_user.id,
        )
        await message.answer(
            "Платёж получен, но магазин не смог автоматически подтвердить заказ. "
            "Не оплачивайте повторно и обратитесь к администратору с чеком Telegram."
        )
        return

    event_payload = {
        "payment_id": str(payment_id),
        "telegram_user_id": message.from_user.id,
        "currency": successful.currency,
        "total_amount": successful.total_amount,
        "telegram_charge_id": successful.telegram_payment_charge_id,
        "provider_charge_id": _provider_charge_id(successful.provider_payment_charge_id),
        "chat_id": message.chat.id,
    }
    external_id = successful.telegram_payment_charge_id or f"payment:{payment_id}"
    try:
        storage = await enqueue_payment_event(external_id=external_id, payload=event_payload)
    except Exception:
        logger.critical(
            "Telegram payment was charged but could not be stored in the database or local spool; "
            "manual reconciliation required. payment_id=%s telegram_charge_id=%s "
            "provider_charge_id=%s telegram_user_id=%s amount=%s %s",
            successful.invoice_payload,
            successful.telegram_payment_charge_id,
            successful.provider_payment_charge_id,
            message.from_user.id,
            successful.total_amount,
            successful.currency,
            exc_info=True,
        )
        await message.answer(
            "Платёж получен, но магазин не смог автоматически подтвердить заказ. "
            "Не оплачивайте повторно и обратитесь к администратору с чеком Telegram."
        )
        return

    if storage == "spooled":
        logger.warning(
            "Successful payment %s was queued in the local spool because the database is unavailable",
            successful.telegram_payment_charge_id,
        )
    await message.answer(
        "Платёж получен. Подтверждение заказа обрабатывается, результат придёт следующим сообщением."
    )
