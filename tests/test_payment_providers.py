from decimal import Decimal

import pytest

from app.services.payment_providers import MockPaymentProvider, TelegramPaymentProvider
from app.services.payments import PaymentError, to_minor_units


def test_mock_provider_builds_invoice_without_external_token() -> None:
    invoice = MockPaymentProvider().create_invoice(
        order_number="TS-ABC123",
        payment_id="payment-uuid",
        amount=Decimal("39.80"),
        currency="EUR",
    )

    assert invoice.title == "TEST: TS-ABC123"
    assert invoice.payload == "payment-uuid"
    assert invoice.provider_token == ""
    assert invoice.currency == "EUR"
    assert invoice.amount == 3980


def test_telegram_provider_requires_provider_token() -> None:
    try:
        TelegramPaymentProvider("").create_invoice(
            order_number="TS-ABC123",
            payment_id="payment-uuid",
            amount=Decimal("39.80"),
            currency="EUR",
        )
    except PaymentError as exc:
        assert "токен" in str(exc).lower()
    else:
        raise AssertionError("Expected missing provider token to be rejected")


def test_telegram_provider_converts_decimal_to_minor_units() -> None:
    invoice = TelegramPaymentProvider("test-provider-token").create_invoice(
        order_number="TS-ABC123",
        payment_id="payment-uuid",
        amount=Decimal("39.80"),
        currency="EUR",
    )

    assert invoice.amount == 3980
    assert invoice.provider_token == "test-provider-token"


def test_to_minor_units_rounds_half_up() -> None:
    assert to_minor_units(Decimal("19.999"), "EUR") == 2000
    assert to_minor_units(Decimal("19.994"), "EUR") == 1999


def test_to_minor_units_rejects_unsupported_currency() -> None:
    with pytest.raises(PaymentError):
        to_minor_units(Decimal("19.90"), "USD")
