from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminAuditLog,
    AdminUser,
    Category,
    Customer,
    InventoryMovement,
    InventoryReservation,
    Order,
    OrderItem,
    Payment,
    PaymentEvent,
    Product,
    StockMovement,
)
from app.db.session import get_session
from app.schemas.admin import (
    AdminCategoryRead,
    AdminProductListResponse,
    AdminProductRead,
    AdminUserCreate,
    AdminUserRead,
    AdminUserUpdate,
    AuditLogRead,
    CategoryCreate,
    CategoryUpdate,
    InventoryLedgerIntegrityItem,
    InventoryLedgerIntegrityReport,
    InventoryMovementRead,
    InventoryReconciliationRead,
    InventoryReconciliationReport,
    OrderDetailRead,
    OrderItemRead,
    OrderRead,
    OrderStatusUpdate,
    PaymentCheckoutRelease,
    PaymentCheckoutReleaseResult,
    PaymentEventRead,
    PaymentRead,
    PaymentReviewFullRefundResolution,
    PaymentReviewFullRefundResult,
    PaymentReviewMultipleResolution,
    PaymentReviewMultipleResult,
    PaymentReviewPaymentItem,
    PaymentReviewPaymentsRead,
    PaymentReviewRead,
    PaymentReviewResolution,
    PaymentReviewResult,
    ProductCreate,
    ProductUpdate,
    ReservationRead,
    StockMovementRead,
)
from app.security.admin_auth import get_current_admin, hash_password, require_roles
from app.services.inventory import record_inventory_movement, record_stock_movement
from app.services.inventory_reconciliation import (
    get_inventory_ledger_integrity,
    get_inventory_reconciliation,
)
from app.services.payment_events import reset_payment_event_for_retry
from app.services.payment_reconciliation import (
    PaymentReviewError,
    refund_all_successful_payments,
    resolve_multiple_successful_payments,
    resolve_payment_review,
)
from app.services.payments import PaymentError, release_stale_telegram_checkout

router = APIRouter(prefix="/admin", tags=["admin"])


def _audit_value(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return str(value)


def _changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        key: {"from": _audit_value(before.get(key)), "to": _audit_value(value)}
        for key, value in after.items()
    }


def _audit(
    session: AsyncSession,
    admin: AdminUser,
    *,
    action: str,
    entity_type: str,
    entity_id: UUID | str | None,
    details: dict[str, Any] | None = None,
) -> None:
    session.add(
        AdminAuditLog(
            admin_user_id=admin.id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            details=details or {},
        )
    )


def _order_read(order: Order, customer: Customer) -> OrderRead:
    return OrderRead(
        id=order.id,
        order_number=order.order_number,
        status=order.status,
        currency=order.currency,
        subtotal=order.subtotal,
        total=order.total,
        shipping_name=order.shipping_name,
        shipping_phone=order.shipping_phone,
        shipping_address=order.shipping_address,
        created_at=order.created_at,
        customer_telegram_user_id=customer.telegram_user_id,
        customer_username=customer.username,
    )


async def _build_order_detail(
    session: AsyncSession,
    order: Order,
    customer: Customer,
) -> OrderDetailRead:
    items_result = await session.execute(
        select(OrderItem)
        .where(OrderItem.order_id == order.id)
        .order_by(OrderItem.product_name, OrderItem.id)
    )
    payments_result = await session.execute(
        select(Payment)
        .where(Payment.order_id == order.id)
        .order_by(Payment.created_at, Payment.id)
    )
    reservations_result = await session.execute(
        select(InventoryReservation)
        .where(InventoryReservation.order_id == order.id)
        .order_by(InventoryReservation.id)
    )
    base = _order_read(order, customer)
    return OrderDetailRead(
        **base.model_dump(),
        items=[OrderItemRead.model_validate(item) for item in items_result.scalars().all()],
        payments=[PaymentRead.model_validate(payment) for payment in payments_result.scalars().all()],
        reservations=[
            ReservationRead.model_validate(reservation)
            for reservation in reservations_result.scalars().all()
        ],
    )


async def _order_items(session: AsyncSession, order_id: UUID) -> list[OrderItem]:
    result = await session.execute(
        select(OrderItem)
        .where(OrderItem.order_id == order_id)
        .order_by(OrderItem.product_id, OrderItem.id)
    )
    return list(result.scalars().all())


@router.get("/categories", response_model=list[AdminCategoryRead])
async def list_admin_categories(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(get_current_admin),
) -> list[AdminCategoryRead]:
    result = await session.execute(select(Category).order_by(Category.sort_order, Category.name))
    return [AdminCategoryRead.model_validate(row) for row in result.scalars().all()]


@router.post("/categories", response_model=AdminCategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryCreate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> AdminCategoryRead:
    category = Category(**payload.model_dump())
    try:
        async with session.begin():
            session.add(category)
            await session.flush()
            _audit(
                session,
                admin,
                action="category.created",
                entity_type="category",
                entity_id=category.id,
                details={"slug": category.slug},
            )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Category slug already exists") from exc
    return AdminCategoryRead.model_validate(category)


@router.patch("/categories/{category_id}", response_model=AdminCategoryRead)
async def update_category(
    category_id: UUID,
    payload: CategoryUpdate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> AdminCategoryRead:
    try:
        async with session.begin():
            category = await session.get(Category, category_id, with_for_update=True)
            if category is None:
                raise HTTPException(status_code=404, detail="Category not found")
            changes = payload.model_dump(exclude_unset=True)
            before = {key: getattr(category, key) for key in changes}
            for key, value in changes.items():
                setattr(category, key, value)
            _audit(
                session,
                admin,
                action="category.updated",
                entity_type="category",
                entity_id=category.id,
                details={"changes": _changes(before, changes)},
            )
            await session.flush()
            await session.refresh(category)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Category slug already exists") from exc
    return AdminCategoryRead.model_validate(category)


@router.get("/products", response_model=AdminProductListResponse)
async def list_admin_products(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(get_current_admin),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> AdminProductListResponse:
    query = select(Product)
    count_query = select(Product.id)
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(Product.name.ilike(pattern))
        count_query = count_query.where(Product.name.ilike(pattern))
    total_result = await session.execute(select(func.count()).select_from(count_query.subquery()))
    products_result = await session.execute(
        query.order_by(Product.created_at.desc()).limit(limit).offset(offset)
    )
    items = [AdminProductRead.model_validate(row) for row in products_result.scalars().all()]
    return AdminProductListResponse(
        items=items,
        total=int(total_result.scalar_one()),
        limit=limit,
        offset=offset,
    )


@router.post("/products", response_model=AdminProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: ProductCreate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> AdminProductRead:
    values = payload.model_dump()
    product = Product(**values)
    try:
        async with session.begin():
            if values["category_id"] is not None and (
                await session.get(Category, values["category_id"]) is None
            ):
                raise HTTPException(status_code=422, detail="Category does not exist")
            session.add(product)
            await session.flush()
            record_stock_movement(
                session,
                product_id=product.id,
                delta=product.stock_quantity,
                reason="admin_product_created",
                admin_user_id=admin.id,
                note="Initial stock",
            )
            if product.stock_quantity:
                record_inventory_movement(
                    session,
                    product=product,
                    quantity_delta=product.stock_quantity,
                    movement_type="opening_balance",
                    idempotency_key=f"product:{product.id}:opening",
                    admin_user_id=admin.id,
                    note="Начальный остаток при создании товара.",
                )
            _audit(
                session,
                admin,
                action="product.created",
                entity_type="product",
                entity_id=product.id,
                details={
                    "slug": product.slug,
                    "initial_stock": product.stock_quantity,
                },
            )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Product slug or SKU already exists") from exc
    return AdminProductRead.model_validate(product)


@router.patch("/products/{product_id}", response_model=AdminProductRead)
async def update_product(
    product_id: UUID,
    payload: ProductUpdate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> AdminProductRead:
    try:
        async with session.begin():
            product = await session.get(Product, product_id, with_for_update=True)
            if product is None:
                raise HTTPException(status_code=404, detail="Product not found")
            changes = payload.model_dump(exclude_unset=True)
            if "stock_quantity" in changes and changes["stock_quantity"] is None:
                raise HTTPException(status_code=422, detail="stock_quantity cannot be null")
            if changes.get("category_id") is not None and (
                await session.get(Category, changes["category_id"]) is None
            ):
                raise HTTPException(status_code=422, detail="Category does not exist")
            before = {key: getattr(product, key) for key in changes}
            previous_stock = product.stock_quantity
            for key, value in changes.items():
                setattr(product, key, value)
            if product.stock_quantity != previous_stock:
                stock_delta = product.stock_quantity - previous_stock
                record_stock_movement(
                    session,
                    product_id=product.id,
                    delta=stock_delta,
                    reason="admin_stock_adjusted",
                    admin_user_id=admin.id,
                    note="Stock changed via admin product update",
                )
                record_inventory_movement(
                    session,
                    product=product,
                    quantity_delta=stock_delta,
                    movement_type="admin_adjustment",
                    idempotency_key=f"admin-adjustment:{uuid4()}",
                    admin_user_id=admin.id,
                    note="Изменение остатка через редактирование товара.",
                )
            _audit(
                session,
                admin,
                action="product.updated",
                entity_type="product",
                entity_id=product.id,
                details={"changes": _changes(before, changes)},
            )
            await session.flush()
            await session.refresh(product)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Product slug or SKU already exists") from exc
    return AdminProductRead.model_validate(product)


@router.get("/products/{product_id}/inventory-movements", response_model=list[InventoryMovementRead])
async def list_product_inventory_movements(
    product_id: UUID,
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[InventoryMovementRead]:
    if await session.get(Product, product_id) is None:
        raise HTTPException(status_code=404, detail="Product not found")
    result = await session.execute(
        select(InventoryMovement)
        .where(InventoryMovement.product_id == product_id)
        .order_by(InventoryMovement.movement_number.desc())
        .limit(limit)
        .offset(offset)
    )
    return [InventoryMovementRead.model_validate(row) for row in result.scalars().all()]


@router.get(
    "/inventory/reconciliation",
    response_model=InventoryReconciliationReport,
)
async def get_inventory_reconciliation_report(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> InventoryReconciliationReport:
    total_products, mismatch_count, rows = await get_inventory_reconciliation(
        session,
        limit=limit,
        offset=offset,
    )
    return InventoryReconciliationReport(
        total_products=total_products,
        mismatch_count=mismatch_count,
        items=[InventoryReconciliationRead(**row) for row in rows],
        limit=limit,
        offset=offset,
    )


@router.get(
    "/inventory/ledger-integrity",
    response_model=InventoryLedgerIntegrityReport,
)
async def get_inventory_ledger_integrity_report(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> InventoryLedgerIntegrityReport:
    total_movements, mismatch_count, rows = await get_inventory_ledger_integrity(
        session,
        limit=limit,
        offset=offset,
    )
    return InventoryLedgerIntegrityReport(
        total_movements=total_movements,
        mismatch_count=mismatch_count,
        items=[InventoryLedgerIntegrityItem(**row) for row in rows],
        limit=limit,
        offset=offset,
    )


@router.get("/orders", response_model=list[OrderRead])
async def list_admin_orders(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(get_current_admin),
    order_status: str | None = Query(default=None, alias="status", max_length=24),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[OrderRead]:
    query = (
        select(Order, Customer)
        .join(Customer, Customer.id == Order.customer_id)
        .order_by(Order.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if order_status:
        query = query.where(Order.status == order_status)
    result = await session.execute(query)
    return [_order_read(order, customer) for order, customer in result.all()]


@router.get("/orders/{order_id}", response_model=OrderDetailRead)
async def get_admin_order(
    order_id: UUID,
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(get_current_admin),
) -> OrderDetailRead:
    result = await session.execute(
        select(Order, Customer)
        .join(Customer, Customer.id == Order.customer_id)
        .where(Order.id == order_id)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Order not found")
    order, customer = row
    return await _build_order_detail(session, order, customer)


@router.patch("/orders/{order_id}/status", response_model=OrderRead)
async def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(get_current_admin),
) -> OrderRead:
    transitions = {
        "paid": {"processing"},
        "processing": {"shipped"},
        "shipped": {"delivered"},
    }
    async with session.begin():
        order = await session.get(Order, order_id, with_for_update=True)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if payload.status not in transitions.get(order.status, set()):
            raise HTTPException(
                status_code=409,
                detail=f"Transition from {order.status} to {payload.status} is not allowed",
            )
        old_status = order.status
        order.status = payload.status
        customer = await session.get(Customer, order.customer_id)
        if customer is None:
            raise HTTPException(status_code=409, detail="Order customer is missing")
        _audit(
            session,
            admin,
            action="order.status_changed",
            entity_type="order",
            entity_id=order.id,
            details={"from": old_status, "to": order.status},
        )
        await session.flush()
    return _order_read(order, customer)


@router.get("/orders/{order_id}/payment-review", response_model=PaymentReviewRead)
async def get_payment_review(
    order_id: UUID,
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentReviewRead:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status != "payment_review":
        raise HTTPException(status_code=409, detail="Order is not awaiting payment review")
    result = await session.execute(
        select(Payment)
        .where(Payment.order_id == order_id)
        .order_by(Payment.created_at.desc())
    )
    all_payments = list(result.scalars().all())
    if any(payment.status in {"pending", "processing"} for payment in all_payments):
        raise HTTPException(
            status_code=409,
            detail="Order has unsettled payment attempts; verify them with the provider first",
        )
    payments = [payment for payment in all_payments if payment.status == "succeeded"]
    if len(payments) != 1:
        raise HTTPException(status_code=409, detail="Expected exactly one successful payment")
    payment = payments[0]
    return PaymentReviewRead(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.status,
        payment_id=payment.id,
        payment_status=payment.status,
        provider=payment.provider,
        amount=payment.amount,
        currency=payment.currency,
        provider_payment_id=payment.provider_payment_id,
        telegram_payment_charge_id=payment.telegram_payment_charge_id,
    )


@router.post("/orders/{order_id}/payment-review", response_model=PaymentReviewResult)
async def resolve_order_payment_review(
    order_id: UUID,
    payload: PaymentReviewResolution,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentReviewResult:
    try:
        order, payment = await resolve_payment_review(
            session,
            order_id=order_id,
            admin_user_id=admin.id,
            action=payload.action,
            external_reference=payload.external_reference,
            note=payload.note,
        )
    except PaymentReviewError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PaymentReviewResult(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.status,
        payment_id=payment.id,
        payment_status=payment.status,
        resolution=payload.action,
    )





@router.get(
    "/orders/{order_id}/payment-review/payments",
    response_model=PaymentReviewPaymentsRead,
)
async def list_payment_review_payments(
    order_id: UUID,
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentReviewPaymentsRead:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status != "payment_review":
        raise HTTPException(status_code=409, detail="Order is not awaiting payment review")
    result = await session.execute(
        select(Payment)
        .where(Payment.order_id == order_id)
        .order_by(Payment.created_at, Payment.id)
    )
    payments = list(result.scalars().all())
    return PaymentReviewPaymentsRead(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.status,
        payments=[
            PaymentReviewPaymentItem(
                payment_id=payment.id,
                payment_status=payment.status,
                provider=payment.provider,
                amount=payment.amount,
                currency=payment.currency,
                provider_payment_id=payment.provider_payment_id,
                telegram_payment_charge_id=payment.telegram_payment_charge_id,
            )
            for payment in payments
        ],
    )


@router.post(
    "/orders/{order_id}/payment-review/settle-multiple",
    response_model=PaymentReviewMultipleResult,
)
async def settle_multiple_order_payments(
    order_id: UUID,
    payload: PaymentReviewMultipleResolution,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentReviewMultipleResult:
    try:
        order, retained, refunded = await resolve_multiple_successful_payments(
            session,
            order_id=order_id,
            admin_user_id=admin.id,
            fulfil_payment_id=payload.fulfil_payment_id,
            refund_confirmations=[
                item.model_dump() for item in payload.refund_confirmations
            ],
        )
    except (PaymentReviewError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PaymentReviewMultipleResult(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.status,
        retained_payment_id=retained.id,
        retained_payment_status=retained.status,
        refunded_payment_ids=[payment.id for payment in refunded],
    )



@router.post(
    "/orders/{order_id}/payment-review/refund-all",
    response_model=PaymentReviewFullRefundResult,
)
async def refund_all_order_payments(
    order_id: UUID,
    payload: PaymentReviewFullRefundResolution,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentReviewFullRefundResult:
    try:
        order, refunded = await refund_all_successful_payments(
            session,
            order_id=order_id,
            admin_user_id=admin.id,
            refund_confirmations=[item.model_dump() for item in payload.refund_confirmations],
        )
    except (PaymentReviewError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PaymentReviewFullRefundResult(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.status,
        refunded_payment_ids=[payment.id for payment in refunded],
        refunded_payment_count=len(refunded),
    )


@router.post(
    "/orders/{order_id}/payment-checkout/release",
    response_model=PaymentCheckoutReleaseResult,
)
async def release_order_payment_checkout(
    order_id: UUID,
    payload: PaymentCheckoutRelease,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentCheckoutReleaseResult:
    """Release a Telegram checkout after external confirmation that no charge exists."""
    try:
        payment, order = await release_stale_telegram_checkout(
            session,
            order_id=order_id,
            admin_user_id=admin.id,
            external_reference=payload.external_reference,
            note=payload.note,
        )
    except PaymentError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return PaymentCheckoutReleaseResult(
        order_id=order.id,
        payment_id=payment.id,
        payment_status=payment.status,
        order_status=order.status,
    )


@router.get("/users", response_model=list[AdminUserRead])
async def list_admin_users(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner")),
) -> list[AdminUserRead]:
    result = await session.execute(select(AdminUser).order_by(AdminUser.created_at))
    return [AdminUserRead.model_validate(row) for row in result.scalars().all()]


@router.post("/users", response_model=AdminUserRead, status_code=status.HTTP_201_CREATED)
async def create_admin_user(
    payload: AdminUserCreate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner")),
) -> AdminUserRead:
    user = AdminUser(
        email=payload.email.strip().lower(),
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    try:
        async with session.begin():
            session.add(user)
            await session.flush()
            _audit(
                session,
                admin,
                action="admin_user.created",
                entity_type="admin_user",
                entity_id=user.id,
                details={"role": user.role},
            )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Admin email already exists") from exc
    return AdminUserRead.model_validate(user)


@router.patch("/users/{user_id}", response_model=AdminUserRead)
async def update_admin_user(
    user_id: UUID,
    payload: AdminUserUpdate,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner")),
) -> AdminUserRead:
    async with session.begin():
        user = await session.get(AdminUser, user_id, with_for_update=True)
        if user is None:
            raise HTTPException(status_code=404, detail="Admin user not found")
        if user.role == "owner":
            raise HTTPException(
                status_code=403,
                detail="Owner account cannot be modified through this endpoint",
            )
        changes = payload.model_dump(exclude_unset=True)
        before = {key: getattr(user, key) for key in changes}
        for key, value in changes.items():
            setattr(user, key, value)
        user.token_version += 1
        _audit(
            session,
            admin,
            action="admin_user.updated",
            entity_type="admin_user",
            entity_id=user.id,
            details={"changes": _changes(before, changes)},
        )
        await session.flush()
    return AdminUserRead.model_validate(user)


@router.get("/products/{product_id}/stock-movements", response_model=list[StockMovementRead])
async def list_product_stock_movements(
    product_id: UUID,
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(get_current_admin),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[StockMovementRead]:
    if await session.get(Product, product_id) is None:
        raise HTTPException(status_code=404, detail="Product not found")
    result = await session.execute(
        select(StockMovement)
        .where(StockMovement.product_id == product_id)
        .order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [StockMovementRead.model_validate(row) for row in result.scalars().all()]


@router.get("/payment-events", response_model=list[PaymentEventRead])
async def list_payment_events(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
    event_status: str | None = Query(
        default=None,
        alias="status",
        pattern="^(pending|processing|processed|failed)$",
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[PaymentEventRead]:
    query = (
        select(PaymentEvent)
        .order_by(PaymentEvent.created_at.desc(), PaymentEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if event_status:
        query = query.where(PaymentEvent.status == event_status)
    result = await session.execute(query)
    return [PaymentEventRead.model_validate(row) for row in result.scalars().all()]


@router.post("/payment-events/{event_id}/retry", response_model=PaymentEventRead)
async def retry_payment_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(require_roles("owner", "admin")),
) -> PaymentEventRead:
    async with session.begin():
        existing = await session.get(PaymentEvent, event_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Payment event not found")
        if existing.status != "failed":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Only failed payment events can be retried manually; "
                    f"current status is {existing.status}"
                ),
            )
        previous_status = existing.status
        event = await reset_payment_event_for_retry(session, event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="Payment event not found")
        _audit(
            session,
            admin,
            action="payment_event.retry_requested",
            entity_type="payment_event",
            entity_id=event.id,
            details={
                "external_id": event.external_id,
                "previous_status": previous_status,
            },
        )
        await session.flush()
        await session.refresh(event)
    return PaymentEventRead.model_validate(event)


@router.get("/audit-logs", response_model=list[AuditLogRead])
async def list_audit_logs(
    session: AsyncSession = Depends(get_session),
    _: AdminUser = Depends(require_roles("owner", "admin")),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[AuditLogRead]:
    result = await session.execute(
        select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(limit).offset(offset)
    )
    return [AuditLogRead.model_validate(row) for row in result.scalars().all()]
