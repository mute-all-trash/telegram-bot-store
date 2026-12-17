from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.currencies import SUPPORTED_CURRENCIES
from app.schemas.catalog import CategoryRead, ProductRead


class AdminLogin(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@ ]+@[^@ ]+[.][^@ ]+$")
    password: str = Field(min_length=1, max_length=256)


class AdminUserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    admin: AdminUserRead


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)

    @model_validator(mode="after")
    def ensure_new_password_differs(self) -> "PasswordChange":
        if self.current_password == self.new_password:
            raise ValueError("New password must differ from the current password")
        return self


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=140, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str | None = Field(default=None, max_length=5000)
    is_active: bool = True
    sort_order: int = Field(default=0, ge=0)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(
        default=None, min_length=1, max_length=140, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
    )
    description: str | None = Field(default=None, max_length=5000)
    is_active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0)

    @field_validator("name", "slug", "is_active", "sort_order", mode="before")
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class AdminCategoryRead(CategoryRead):
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProductCreate(BaseModel):
    category_id: UUID | None = None
    name: str = Field(min_length=1, max_length=180)
    slug: str = Field(min_length=1, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str | None = Field(default=None, max_length=10000)
    sku: str | None = Field(default=None, max_length=64)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    stock_quantity: int = Field(default=0, ge=0)
    is_active: bool = True
    image_url: str | None = Field(default=None, max_length=2048)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_CURRENCIES:
            supported = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(f"Unsupported currency. Supported currencies: {supported}")
        return normalized


class ProductUpdate(BaseModel):
    category_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=180)
    slug: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
    )
    description: str | None = Field(default=None, max_length=10000)
    sku: str | None = Field(default=None, max_length=64)
    price: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    stock_quantity: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    image_url: str | None = Field(default=None, max_length=2048)

    @field_validator(
        "name", "slug", "price", "currency", "stock_quantity", "is_active", mode="before"
    )
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_CURRENCIES:
            supported = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(f"Unsupported currency. Supported currencies: {supported}")
        return normalized


class AdminProductRead(ProductRead):
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AdminProductListResponse(BaseModel):
    items: list[AdminProductRead]
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)


class OrderItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID | None
    product_name: str
    sku: str | None
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    provider: str
    status: str
    amount: Decimal
    currency: str
    provider_payment_id: str | None
    telegram_payment_charge_id: str | None
    created_at: datetime
    updated_at: datetime


class ReservationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    quantity: int
    status: str
    expires_at: datetime


class OrderRead(BaseModel):
    id: UUID
    order_number: str
    status: str
    currency: str
    subtotal: Decimal
    total: Decimal
    shipping_name: str | None
    shipping_phone: str | None
    shipping_address: str | None
    created_at: datetime
    customer_telegram_user_id: int
    customer_username: str | None


class OrderDetailRead(OrderRead):
    items: list[OrderItemRead]
    payments: list[PaymentRead]
    reservations: list[ReservationRead]


class OrderStatusUpdate(BaseModel):
    status: str = Field(pattern=r"^(processing|shipped|delivered)$")


class PaymentReviewDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def require_non_blank_reason(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("Reason must contain at least 3 non-whitespace characters")
        return stripped


class AdminUserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@ ]+@[^@ ]+[.][^@ ]+$")
    full_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=256)
    role: str = Field(pattern=r"^(admin|manager)$")


class AdminUserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern=r"^(admin|manager)$")
    is_active: bool | None = None

    @field_validator("role", "is_active", mode="before")
    @classmethod
    def reject_null_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "AdminUserUpdate":
        if not (self.model_fields_set & {"role", "is_active"}):
            raise ValueError("At least one of role or is_active must be provided")
        return self


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    admin_user_id: UUID | None
    action: str
    entity_type: str
    entity_id: str | None
    details: dict[str, Any]
    created_at: datetime


class PaymentEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source: str
    external_id: str
    status: str
    attempts: int
    available_at: datetime
    last_error: str | None
    payload: dict[str, Any]
    processed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class StockMovementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    delta: int
    reason: str
    order_id: UUID | None
    reservation_id: UUID | None
    admin_user_id: UUID | None
    note: str | None
    created_at: datetime



class PaymentReviewRead(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    payment_id: UUID
    payment_status: str
    provider: str
    amount: Decimal
    currency: str
    provider_payment_id: str | None
    telegram_payment_charge_id: str | None


class PaymentReviewResolution(BaseModel):
    action: Literal["fulfill", "refund_confirmed"]
    external_reference: str = Field(min_length=1, max_length=255)
    note: str = Field(min_length=5, max_length=2000)

    @field_validator("external_reference", "note")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Field must not be blank")
        return value

    @field_validator("note")
    @classmethod
    def require_note_length(cls, value: str) -> str:
        if len(value) < 5:
            raise ValueError("Note must contain at least 5 non-whitespace characters")
        return value


class PaymentReviewResult(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    payment_id: UUID
    payment_status: str
    resolution: str


class PaymentCheckoutRelease(BaseModel):
    external_reference: str = Field(min_length=1, max_length=255)
    note: str = Field(min_length=10, max_length=2000)

    @field_validator("external_reference")
    @classmethod
    def strip_external_reference(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("External reference must not be blank")
        return value

    @field_validator("note")
    @classmethod
    def strip_note(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 10:
            raise ValueError("Note must contain at least 10 non-whitespace characters")
        return value


class PaymentCheckoutReleaseResult(BaseModel):
    order_id: UUID
    payment_id: UUID
    payment_status: str
    order_status: str


class PaymentReviewPaymentItem(BaseModel):
    payment_id: UUID
    payment_status: str
    provider: str
    amount: Decimal
    currency: str
    provider_payment_id: str | None
    telegram_payment_charge_id: str | None


class PaymentReviewPaymentsRead(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    payments: list[PaymentReviewPaymentItem]


class PaymentRefundConfirmation(BaseModel):
    payment_id: UUID
    refund_amount: Decimal = Field(gt=0)
    refund_currency: str = Field(min_length=3, max_length=3)
    external_reference: str = Field(min_length=1, max_length=255)
    note: str = Field(min_length=5, max_length=2000)

    @field_validator("external_reference")
    @classmethod
    def strip_refund_reference(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("External reference must not be blank")
        return value

    @field_validator("note")
    @classmethod
    def strip_refund_note(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 5:
            raise ValueError("Note must contain at least 5 non-whitespace characters")
        return value


class PaymentReviewMultipleResolution(BaseModel):
    fulfil_payment_id: UUID
    refund_confirmations: list[PaymentRefundConfirmation] = Field(min_length=1, max_length=20)



class PaymentReviewFullRefundResolution(BaseModel):
    refund_confirmations: list[PaymentRefundConfirmation] = Field(min_length=1, max_length=20)


class PaymentReviewFullRefundResult(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    refunded_payment_ids: list[UUID]
    refunded_payment_count: int


class PaymentReviewMultipleResult(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    retained_payment_id: UUID
    retained_payment_status: str
    refunded_payment_ids: list[UUID]


class InventoryMovementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    movement_number: int
    product_id: UUID
    order_id: UUID | None
    reservation_id: UUID | None
    admin_user_id: UUID | None
    movement_type: str
    quantity_delta: int
    quantity_after: int
    note: str | None
    created_at: datetime



class InventoryReconciliationRead(BaseModel):
    product_id: UUID
    product_name: str
    current_quantity: int
    ledger_quantity: int
    difference: int


class InventoryReconciliationReport(BaseModel):
    total_products: int
    mismatch_count: int
    items: list[InventoryReconciliationRead]
    limit: int
    offset: int


class InventoryLedgerIntegrityItem(BaseModel):
    movement_id: UUID
    movement_number: int
    product_id: UUID
    product_name: str
    movement_type: str
    quantity_delta: int
    previous_quantity: int
    expected_quantity: int
    actual_quantity: int


class InventoryLedgerIntegrityReport(BaseModel):
    total_movements: int
    mismatch_count: int
    items: list[InventoryLedgerIntegrityItem]
    limit: int
    offset: int
