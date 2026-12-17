from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas.admin import (
    AdminUserUpdate,
    CategoryUpdate,
    PasswordChange,
    PaymentReviewDecision,
    PaymentReviewResolution,
    ProductCreate,
    ProductUpdate,
)


def test_category_update_rejects_explicit_nulls_for_required_fields() -> None:
    for field in ("name", "slug", "is_active", "sort_order"):
        with pytest.raises(ValidationError):
            CategoryUpdate.model_validate({field: None})

    payload = CategoryUpdate.model_validate({"description": None}).model_dump(exclude_unset=True)
    assert payload == {"description": None}


def test_product_update_rejects_explicit_nulls_for_required_fields() -> None:
    for field in ("name", "slug", "price", "currency", "stock_quantity", "is_active"):
        with pytest.raises(ValidationError):
            ProductUpdate.model_validate({field: None})

    payload = ProductUpdate.model_validate(
        {"category_id": None, "description": None, "sku": None, "image_url": None}
    ).model_dump(exclude_unset=True)
    assert payload == {
        "category_id": None,
        "description": None,
        "sku": None,
        "image_url": None,
    }


def test_product_create_accepts_only_supported_currencies() -> None:
    product = ProductCreate(
        name="Desk lamp",
        slug="desk-lamp",
        price=Decimal("19.90"),
        currency="eur",
    )
    assert product.currency == "EUR"

    with pytest.raises(ValidationError):
        ProductCreate(
            name="Desk lamp",
            slug="desk-lamp",
            price=Decimal("19.90"),
            currency="USD",
        )


def test_product_update_validates_currency() -> None:
    assert ProductUpdate.model_validate({"currency": "eur"}).currency == "EUR"
    with pytest.raises(ValidationError):
        ProductUpdate.model_validate({"currency": "usd"})


def test_admin_user_update_requires_a_field_without_nulls() -> None:
    with pytest.raises(ValidationError):
        AdminUserUpdate()
    with pytest.raises(ValidationError):
        AdminUserUpdate.model_validate({"role": None})
    with pytest.raises(ValidationError):
        AdminUserUpdate.model_validate({"role": "owner"})

    payload = AdminUserUpdate.model_validate({"is_active": False}).model_dump(exclude_unset=True)
    assert payload == {"is_active": False}


def test_password_change_rejects_reusing_current_password() -> None:
    with pytest.raises(ValidationError):
        PasswordChange(current_password="same-password", new_password="same-password")

    payload = PasswordChange(
        current_password="old-password",
        new_password="a-new-long-password",
    )
    assert payload.new_password == "a-new-long-password"


def test_payment_review_decision_requires_non_blank_reason() -> None:
    with pytest.raises(ValidationError):
        PaymentReviewDecision(decision="maybe", reason="manual check")
    with pytest.raises(ValidationError):
        PaymentReviewDecision(decision="approve", reason="   ")

    payload = PaymentReviewDecision(decision="reject", reason="  duplicate charge  ")
    assert payload.reason == "duplicate charge"


def test_payment_review_resolution_requires_note_length_after_stripping() -> None:
    with pytest.raises(ValidationError):
        PaymentReviewResolution(
            action="fulfill",
            external_reference="provider-check-123",
            note="  a  ",
        )

    payload = PaymentReviewResolution(
        action="refund_confirmed",
        external_reference="  provider-check-123  ",
        note="  checked provider cabinet  ",
    )
    assert payload.external_reference == "provider-check-123"
    assert payload.note == "checked provider cabinet"
