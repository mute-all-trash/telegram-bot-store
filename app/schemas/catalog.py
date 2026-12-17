from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    description: str | None
    sort_order: int


class CategoryListResponse(BaseModel):
    items: list[CategoryRead]


class ProductRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category_id: UUID | None
    name: str
    slug: str
    description: str | None
    sku: str | None
    price: Decimal
    currency: str
    stock_quantity: int
    image_url: str | None


class ProductListResponse(BaseModel):
    items: list[ProductRead]
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
