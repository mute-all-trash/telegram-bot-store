from decimal import Decimal
from uuid import uuid4

from app.bot.handlers import categories_keyboard, products_keyboard
from app.db.models import Category, Product


def test_categories_keyboard_contains_category_callback() -> None:
    category = Category(id=uuid4(), name="Accessories", slug="accessories")
    markup = categories_keyboard([category])

    assert markup.inline_keyboard[0][0].callback_data == f"cat:{category.id}"


def test_products_keyboard_contains_product_and_back_buttons() -> None:
    product = Product(
        id=uuid4(), name="Desk lamp", slug="desk-lamp",
        price=Decimal("10.00"), currency="EUR", stock_quantity=2,
    )
    markup = products_keyboard([product])

    assert markup.inline_keyboard[0][0].callback_data == f"product:{product.id}"
    assert markup.inline_keyboard[-1][0].callback_data == "catalog:categories"


def test_products_keyboard_builds_page_navigation() -> None:
    category_id = uuid4()
    product = Product(
        id=uuid4(), name="Desk lamp", slug="desk-lamp",
        price=Decimal("10.00"), currency="EUR", stock_quantity=2,
    )
    markup = products_keyboard(
        [product], category_id=category_id, page=1, has_next=True
    )

    assert markup.inline_keyboard[0][0].callback_data == f"product:{product.id}:1"
    navigation = markup.inline_keyboard[1]
    assert [button.callback_data for button in navigation] == [
        f"cat:{category_id}",
        f"cat:{category_id}:2",
    ]
