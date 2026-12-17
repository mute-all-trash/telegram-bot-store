from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from app.services.payments import PaymentError, to_minor_units


@dataclass(frozen=True)
class InvoiceData:
    title: str
    description: str
    payload: str
    provider_token: str
    currency: str
    amount: int
    price_label: str


class PaymentProvider(Protocol):
    def create_invoice(
        self,
        *,
        order_number: str,
        payment_id: str,
        amount: Decimal,
        currency: str,
    ) -> InvoiceData: ...


class TelegramPaymentProvider:
    """Adapter that prepares an invoice for Telegram's third-party provider flow."""

    def __init__(self, provider_token: str) -> None:
        self.provider_token = provider_token

    def create_invoice(
        self,
        *,
        order_number: str,
        payment_id: str,
        amount: Decimal,
        currency: str,
    ) -> InvoiceData:
        if not self.provider_token:
            raise PaymentError("Не задан токен платёжного провайдера.")
        return InvoiceData(
            title=f"Заказ {order_number}",
            description=f"Оплата заказа {order_number} в Telegram Bot Store",
            payload=payment_id,
            provider_token=self.provider_token,
            currency=currency,
            amount=to_minor_units(amount, currency),
            price_label=f"Заказ {order_number}",
        )


class MockPaymentProvider:
    """Deterministic invoice adapter for tests; it never contacts a payment provider."""

    def create_invoice(
        self,
        *,
        order_number: str,
        payment_id: str,
        amount: Decimal,
        currency: str,
    ) -> InvoiceData:
        return InvoiceData(
            title=f"TEST: {order_number}",
            description="Mock payment invoice for automated tests",
            payload=payment_id,
            provider_token="",
            currency=currency,
            amount=to_minor_units(amount, currency),
            price_label=f"TEST {order_number}",
        )
