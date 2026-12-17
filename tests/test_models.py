from decimal import Decimal
from uuid import uuid4

from app.db.models import Category, Customer, Product


def test_customer_uses_telegram_identity() -> None:
    customer = Customer(telegram_user_id=123456789, username="buyer")
    assert customer.telegram_user_id == 123456789
    assert customer.username == "buyer"


def test_product_price_is_decimal() -> None:
    product = Product(
        category_id=uuid4(), name="Sample product", slug="sample-product",
        price=Decimal("19.90"), currency="EUR", stock_quantity=3,
    )
    assert product.price == Decimal("19.90")
    assert product.stock_quantity == 3


def test_category_slug_is_explicit() -> None:
    category = Category(name="Accessories", slug="accessories")
    assert category.slug == "accessories"
