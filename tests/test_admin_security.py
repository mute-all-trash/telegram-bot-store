import base64
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.schemas.admin import AdminLogin, AdminUserCreate, PaymentCheckoutRelease
from app.security.admin_auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hash_verifies_only_matching_password() -> None:
    encoded = hash_password("correct-horse-battery")
    assert encoded.startswith("pbkdf2_sha256$")
    assert verify_password("correct-horse-battery", encoded)
    assert not verify_password("incorrect-password", encoded)


def test_access_token_round_trip() -> None:
    admin_id = uuid4()
    token, lifetime = create_access_token(admin_id, 4)

    assert lifetime > 0
    assert decode_access_token(token) == (admin_id, 4)


def test_access_token_rejects_tampering() -> None:
    token, _ = create_access_token(uuid4())
    header_part, payload_part, signature_part = token.split(".")
    flipped = ("A" if signature_part[0] != "A" else "B") + signature_part[1:]
    tampered = f"{header_part}.{payload_part}.{flipped}"

    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(tampered)

    assert exc_info.value.status_code == 401


def test_access_token_rejects_json_claims_that_are_not_objects() -> None:
    def encode(value: object) -> str:
        return base64.urlsafe_b64encode(
            json.dumps(value, separators=(",", ":")).encode()
        ).rstrip(b"=").decode()

    valid_header = encode({"alg": "HS256", "typ": "JWT"})
    tokens = [
        f"{valid_header}.{encode([])}.invalid",
        f"{valid_header}.{encode('admin')}.invalid",
        f"{valid_header}.{encode(None)}.invalid",
        f"{encode([])}.{encode({'typ': 'admin'})}.invalid",
    ]

    for token in tokens:
        with pytest.raises(HTTPException) as exc_info:
            decode_access_token(token)
        assert exc_info.value.status_code == 401


def test_admin_schemas_validate_email_and_privilege_boundary() -> None:
    assert AdminLogin(email="admin@example.com", password="x").email == "admin@example.com"
    with pytest.raises(ValueError):
        AdminLogin(email="not-an-email", password="x")
    with pytest.raises(ValueError):
        AdminUserCreate(
            email="owner@example.com",
            full_name="Owner",
            password="long-enough-password",
            role="owner",
        )



def test_payment_checkout_release_requires_audit_reference_and_note() -> None:
    payload = PaymentCheckoutRelease(
        external_reference="provider-check-123",
        note="Проверено: списание и операция в обработке отсутствуют.",
    )
    assert payload.external_reference == "provider-check-123"
    with pytest.raises(ValueError):
        PaymentCheckoutRelease(
            external_reference="   ",
            note="Проверено отсутствие списания.",
        )
    with pytest.raises(ValueError):
        PaymentCheckoutRelease(
            external_reference="provider-check-123",
            note="коротко",
        )
