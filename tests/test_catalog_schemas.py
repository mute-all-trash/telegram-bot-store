from decimal import Decimal
from uuid import uuid4

from app.db.models import Product
from app.schemas.catalog import ProductRead


def test_product_read_schema_serializes_orm_model() -> None:
    product = Product(
        id=uuid4(),
        category_id=None,
        name="Desk lamp",
        slug="desk-lamp",
        description=None,
        sku="LAMP-001",
        price=Decimal("24.90"),
        currency="EUR",
        stock_quantity=7,
        image_url=None,
    )

    result = ProductRead.model_validate(product)

    assert result.name == "Desk lamp"
    assert result.price == Decimal("24.90")
    assert result.stock_quantity == 7
