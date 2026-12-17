from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Category, Product
from app.db.session import get_session
from app.schemas.catalog import (
    CategoryListResponse,
    CategoryRead,
    ProductListResponse,
    ProductRead,
)

router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("/categories", response_model=CategoryListResponse)
async def list_categories(
    session: AsyncSession = Depends(get_session),
) -> CategoryListResponse:
    result = await session.execute(
        select(Category)
        .where(Category.is_active.is_(True))
        .order_by(Category.sort_order, Category.name)
    )
    items = list(result.scalars().all())
    return CategoryListResponse(items=[CategoryRead.model_validate(item) for item in items])


@router.get("/products", response_model=ProductListResponse)
async def list_products(
    session: AsyncSession = Depends(get_session),
    category_id: UUID | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ProductListResponse:
    filters: list[ColumnElement[bool]] = [Product.is_active.is_(True)]
    if category_id is not None:
        filters.append(Product.category_id == category_id)
    if search:
        filters.append(Product.name.ilike(f"%{search.strip()}%"))

    total_result = await session.execute(select(func.count(Product.id)).where(*filters))
    total = int(total_result.scalar_one())
    products_result = await session.execute(
        select(Product)
        .where(*filters)
        .order_by(Product.name)
        .limit(limit)
        .offset(offset)
    )
    items = [ProductRead.model_validate(item) for item in products_result.scalars().all()]
    return ProductListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/products/{product_id}", response_model=ProductRead)
async def get_product(
    product_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> ProductRead:
    result = await session.execute(
        select(Product).where(Product.id == product_id, Product.is_active.is_(True))
    )
    product = result.scalar_one_or_none()
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductRead.model_validate(product)
