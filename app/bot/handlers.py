from decimal import Decimal
from html import escape
from uuid import UUID

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Cart, CartItem, Category, Customer, Order, Product
from app.db.session import AsyncSessionFactory
from app.services.orders import CheckoutError, create_order_from_cart

router = Router(name="store")
PRODUCTS_PAGE_SIZE = 6


class CheckoutStates(StatesGroup):
    shipping_details = State()


async def ensure_customer_in_session(session: AsyncSession, user: User) -> UUID:
    """Create the Telegram customer and cart safely under concurrent /start updates."""
    customer_insert = (
        pg_insert(Customer)
        .values(
            telegram_user_id=user.id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
        )
        .on_conflict_do_nothing(index_elements=[Customer.telegram_user_id])
        .returning(Customer.id)
    )
    inserted_customer_id = (await session.execute(customer_insert)).scalar_one_or_none()

    if inserted_customer_id is None:
        customer_result = await session.execute(
            select(Customer.id).where(Customer.telegram_user_id == user.id)
        )
        customer_id = customer_result.scalar_one()
    else:
        customer_id = inserted_customer_id

    cart_insert = (
        pg_insert(Cart)
        .values(customer_id=customer_id)
        .on_conflict_do_nothing(index_elements=[Cart.customer_id])
    )
    await session.execute(cart_insert)
    return customer_id


async def ensure_customer(user: User) -> UUID:
    async with AsyncSessionFactory() as session:
        async with session.begin():
            return await ensure_customer_in_session(session, user)


async def _edit_callback_message(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None,
) -> None:
    target = callback.message
    if isinstance(target, Message):
        try:
            await target.edit_text(text, reply_markup=reply_markup)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
    elif isinstance(target, InaccessibleMessage) and callback.bot is not None:
        await callback.bot.send_message(target.chat.id, text, reply_markup=reply_markup)


def categories_keyboard(categories: list[Category]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for category in categories:
        builder.row(
            InlineKeyboardButton(
                text=category.name,
                callback_data=f"cat:{category.id}",
            )
        )
    builder.row(InlineKeyboardButton(text="Корзина", callback_data="cart:view"))
    return builder.as_markup()


def _category_callback_data(category_id: UUID, page: int = 0) -> str:
    return f"cat:{category_id}:{page}" if page else f"cat:{category_id}"


def _product_callback_data(product_id: UUID, page: int = 0) -> str:
    return f"product:{product_id}:{page}" if page else f"product:{product_id}"


def _parse_uuid_page(data: str, prefix: str) -> tuple[UUID, int]:
    parts = data.removeprefix(prefix).split(":")
    if len(parts) not in {1, 2}:
        raise ValueError("Invalid callback payload")
    item_id = UUID(parts[0])
    page = int(parts[1]) if len(parts) == 2 else 0
    if page < 0:
        raise ValueError("Page must not be negative")
    return item_id, page


def products_keyboard(
    products: list[Product],
    *,
    category_id: UUID | None = None,
    page: int = 0,
    has_next: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for product in products:
        builder.row(
            InlineKeyboardButton(
                text=f"{product.name} · {product.price:.2f} {product.currency}",
                callback_data=_product_callback_data(product.id, page),
            )
        )
    navigation: list[InlineKeyboardButton] = []
    if category_id is not None and page > 0:
        navigation.append(
            InlineKeyboardButton(
                text="← Назад",
                callback_data=_category_callback_data(category_id, page - 1),
            )
        )
    if category_id is not None and has_next:
        navigation.append(
            InlineKeyboardButton(
                text="Вперёд →",
                callback_data=_category_callback_data(category_id, page + 1),
            )
        )
    if navigation:
        builder.row(*navigation)
    builder.row(InlineKeyboardButton(text="Корзина", callback_data="cart:view"))
    builder.row(InlineKeyboardButton(text="← Категории", callback_data="catalog:categories"))
    return builder.as_markup()


@router.message(CommandStart())
async def start_handler(message: Message, state: FSMContext) -> None:
    await state.clear()
    if message.from_user:
        await ensure_customer(message.from_user)
    builder = InlineKeyboardBuilder()
    builder.button(text="Открыть каталог", callback_data="catalog:categories")
    builder.button(text="Моя корзина", callback_data="cart:view")
    builder.adjust(1)
    await message.answer(
        "Добро пожаловать в <b>Telegram Bot Store</b>!\n"
        "Здесь вы можете посмотреть доступные товары и собрать корзину.",
        reply_markup=builder.as_markup(),
    )


@router.message(Command("catalog"))
async def catalog_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_categories(message)


@router.message(Command("cart"))
async def cart_command(message: Message) -> None:
    if message.from_user:
        await show_cart(message, await ensure_customer(message.from_user))


async def show_categories(message: Message | CallbackQuery) -> None:
    async with AsyncSessionFactory() as session:
        result = await session.execute(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.sort_order, Category.name)
        )
        categories = list(result.scalars().all())

    text = "Выберите категорию:" if categories else "Пока нет доступных категорий."
    keyboard = categories_keyboard(categories) if categories else None

    if isinstance(message, CallbackQuery):
        await _edit_callback_message(message, text, keyboard)
        await message.answer()
    else:
        await message.answer(text, reply_markup=keyboard)


async def show_cart(message: Message | CallbackQuery, customer_id: UUID) -> None:
    async with AsyncSessionFactory() as session:
        result = await session.execute(
            select(CartItem, Product)
            .join(Cart, Cart.id == CartItem.cart_id)
            .join(Product, Product.id == CartItem.product_id)
            .where(Cart.customer_id == customer_id)
            .order_by(Product.name)
        )
        rows = result.all()

    if not rows:
        text = "Ваша корзина пока пуста."
        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="Перейти в каталог", callback_data="catalog:categories")
        markup = keyboard.as_markup()
    else:
        lines = ["<b>Ваша корзина</b>"]
        totals_by_currency: dict[str, Decimal] = {}
        keyboard = InlineKeyboardBuilder()
        for item, product in rows:
            line_total = product.price * item.quantity
            totals_by_currency[product.currency] = (
                totals_by_currency.get(product.currency, Decimal("0.00")) + line_total
            )
            lines.append(
                f"• {escape(product.name)} × {item.quantity} — "
                f"{line_total:.2f} {escape(product.currency)}"
            )
            keyboard.row(
                InlineKeyboardButton(
                    text=f"− {product.name}",
                    callback_data=f"cart:remove:{product.id}",
                )
            )
        for currency, total in sorted(totals_by_currency.items()):
            lines.append(f"\n<b>Итого: {total:.2f} {escape(currency)}</b>")
        keyboard.row(InlineKeyboardButton(text="Оформить заказ", callback_data="checkout:start"))
        keyboard.row(InlineKeyboardButton(text="Очистить корзину", callback_data="cart:clear"))
        keyboard.row(InlineKeyboardButton(text="Продолжить покупки", callback_data="catalog:categories"))
        text = "\n".join(lines)
        markup = keyboard.as_markup()

    if isinstance(message, CallbackQuery):
        await _edit_callback_message(message, text, markup)
        await message.answer()
    else:
        await message.answer(text, reply_markup=markup)


@router.callback_query(F.data == "catalog:categories")
async def categories_callback(callback: CallbackQuery) -> None:
    await show_categories(callback)


@router.callback_query(F.data == "cart:view")
async def cart_callback(callback: CallbackQuery) -> None:
    customer_id = await ensure_customer(callback.from_user)
    await show_cart(callback, customer_id)


@router.callback_query(F.data == "cart:clear")
async def clear_cart_callback(callback: CallbackQuery) -> None:
    async with AsyncSessionFactory() as session:
        cart_result = await session.execute(
            select(Cart)
            .where(Cart.customer.has(telegram_user_id=callback.from_user.id))
            .with_for_update()
        )
        cart = cart_result.scalar_one_or_none()
        if cart is not None:
            await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            await session.commit()
    await show_cart(callback, await ensure_customer(callback.from_user))


@router.callback_query(F.data.startswith("cart:remove:"))
async def remove_cart_item_callback(callback: CallbackQuery) -> None:
    if not callback.data:
        await callback.answer()
        return
    try:
        product_id = UUID(callback.data.removeprefix("cart:remove:"))
    except ValueError:
        await callback.answer("Некорректный товар.", show_alert=True)
        return

    async with AsyncSessionFactory() as session:
        # Lock the cart before touching its items, matching checkout order.
        cart_result = await session.execute(
            select(Cart)
            .where(Cart.customer.has(telegram_user_id=callback.from_user.id))
            .with_for_update()
        )
        cart = cart_result.scalar_one_or_none()
        if cart is None:
            await show_cart(callback, await ensure_customer(callback.from_user))
            return
        result = await session.execute(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.product_id == product_id,
            )
        )
        item = result.scalar_one_or_none()
        if item is not None:
            if item.quantity <= 1:
                await session.delete(item)
            else:
                item.quantity -= 1
            await session.commit()

    await show_cart(callback, await ensure_customer(callback.from_user))


@router.callback_query(F.data.startswith("cat:"))
async def category_callback(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        await callback.answer()
        return

    try:
        category_id, requested_page = _parse_uuid_page(callback.data, "cat:")
    except ValueError:
        await callback.answer("Некорректная категория.", show_alert=True)
        return

    async with AsyncSessionFactory() as session:
        category_result = await session.execute(
            select(Category).where(
                Category.id == category_id,
                Category.is_active.is_(True),
            )
        )
        category = category_result.scalar_one_or_none()
        if category is None:
            await callback.answer("Категория не найдена.", show_alert=True)
            return

        available_filter = (
            Product.category_id == category_id,
            Product.is_active.is_(True),
        )
        total = int(
            (
                await session.execute(
                    select(func.count(Product.id)).where(*available_filter)
                )
            ).scalar_one()
        )
        page_count = max(1, (total + PRODUCTS_PAGE_SIZE - 1) // PRODUCTS_PAGE_SIZE)
        page = min(requested_page, page_count - 1)
        products_result = await session.execute(
            select(Product)
            .where(*available_filter)
            .order_by(Product.name, Product.id)
            .limit(PRODUCTS_PAGE_SIZE)
            .offset(page * PRODUCTS_PAGE_SIZE)
        )
        products = list(products_result.scalars().all())

    header = f"<b>{escape(category.name)}</b>"
    if not products:
        text = f"{header}\nВ этой категории пока нет товаров."
    elif page_count > 1:
        text = f"{header}\nСтраница {page + 1} из {page_count}. Выберите товар:"
    else:
        text = f"{header}\nВыберите товар:"
    keyboard = products_keyboard(
        products,
        category_id=category.id,
        page=page,
        has_next=page + 1 < page_count,
    )
    await _edit_callback_message(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("product:"))
async def product_callback(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        await callback.answer()
        return

    try:
        product_id, page = _parse_uuid_page(callback.data, "product:")
    except ValueError:
        await callback.answer("Некорректный товар.", show_alert=True)
        return

    async with AsyncSessionFactory() as session:
        result = await session.execute(
            select(Product).where(
                Product.id == product_id,
                Product.is_active.is_(True),
            )
        )
        product = result.scalar_one_or_none()

    if product is None:
        await callback.answer("Товар не найден.", show_alert=True)
        return

    description = escape(product.description or "Описание пока не добавлено.")
    name = escape(product.name)
    stock = "В наличии" if product.stock_quantity > 0 else "Нет в наличии"
    text = (
        f"<b>{name}</b>\n\n{description}\n\n"
        f"Цена: <b>{product.price:.2f} {escape(product.currency)}</b>\n"
        f"Статус: {stock}"
    )
    builder = InlineKeyboardBuilder()
    if product.stock_quantity > 0:
        builder.row(
            InlineKeyboardButton(
                text="Добавить в корзину",
                callback_data=f"cart:add:{product.id}",
            )
        )
    builder.row(
        InlineKeyboardButton(
            text="← Назад к товарам",
            callback_data=_category_callback_data(product.category_id, page),
        )
        if product.category_id
        else InlineKeyboardButton(text="← Категории", callback_data="catalog:categories")
    )
    await _edit_callback_message(callback, text, builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("cart:add:"))
async def add_to_cart_callback(callback: CallbackQuery) -> None:
    if not callback.data:
        await callback.answer()
        return
    try:
        product_id = UUID(callback.data.removeprefix("cart:add:"))
    except ValueError:
        await callback.answer("Некорректный товар.", show_alert=True)
        return

    customer_id = await ensure_customer(callback.from_user)
    async with AsyncSessionFactory() as session:
        # Keep the lock order cart -> product consistent with checkout.
        # This serializes cart edits against checkout's cart snapshot.
        cart_result = await session.execute(
            select(Cart).where(Cart.customer_id == customer_id).with_for_update()
        )
        cart = cart_result.scalar_one()

        product_result = await session.execute(
            select(Product).where(
                Product.id == product_id,
                Product.is_active.is_(True),
            )
        )
        product = product_result.scalar_one_or_none()
        if product is None or product.stock_quantity < 1:
            await callback.answer("Товар сейчас недоступен.", show_alert=True)
            return
        item_result = await session.execute(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.product_id == product_id,
            )
        )
        item = item_result.scalar_one_or_none()

        if item is None:
            session.add(CartItem(cart_id=cart.id, product_id=product_id, quantity=1))
        elif item.quantity >= product.stock_quantity:
            await callback.answer("В корзине уже максимальное доступное количество.", show_alert=True)
            return
        else:
            item.quantity += 1

        await session.commit()

    await callback.answer("Добавлено в корзину.")



@router.message(Command("checkout"))
async def checkout_command(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    await ensure_customer(message.from_user)
    await ask_shipping_details(message, state)


@router.callback_query(F.data == "checkout:start")
async def checkout_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    await ensure_customer(callback.from_user)
    await ask_shipping_details(callback.message, state)


async def ask_shipping_details(message: Message, state: FSMContext) -> None:
    await state.set_state(CheckoutStates.shipping_details)
    await message.answer(
        "Для оформления заказа отправьте данные одним сообщением, тремя строками:\n"
        "<b>1.</b> Имя получателя\n"
        "<b>2.</b> Телефон с кодом страны\n"
        "<b>3.</b> Адрес доставки (можно в несколько строк)\n\n"
        "Например:\n"
        "Alex Example\n"
        "+37120000000\n"
        "Riga, Example street 1"
    )


@router.message(Command("cancel"), CheckoutStates.shipping_details)
async def cancel_checkout(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Оформление заказа отменено.")


@router.message(CheckoutStates.shipping_details)
async def receive_shipping_details(message: Message, state: FSMContext) -> None:
    if message.from_user is None or not message.text:
        await message.answer("Отправьте данные текстовым сообщением.")
        return

    lines = [line.strip() for line in message.text.splitlines()]
    if len(lines) < 3:
        await message.answer(
            "Не хватает данных. Нужны имя, телефон и адрес, каждый с новой строки."
        )
        return

    shipping_name, shipping_phone = lines[0], lines[1]
    shipping_address = "\n".join(lines[2:]).strip()
    if (
        not shipping_name
        or len(shipping_name) > 160
        or not shipping_phone
        or len(shipping_phone) > 32
        or not shipping_address
        or len(shipping_address) > 2000
    ):
        await message.answer("Проверьте длину имени, телефона и адреса и отправьте данные снова.")
        return

    customer_id = await ensure_customer(message.from_user)
    try:
        async with AsyncSessionFactory() as session:
            order = await create_order_from_cart(
                session,
                customer_id=customer_id,
                shipping_name=shipping_name,
                shipping_phone=shipping_phone,
                shipping_address=shipping_address,
            )
            order_number = order.order_number
            order_total = order.total
            order_currency = order.currency
    except CheckoutError as exc:
        await state.clear()
        await message.answer(escape(str(exc)))
        return

    await state.clear()
    await message.answer(
        f"Заказ <b>{escape(order_number)}</b> создан.\n"
        f"Сумма: <b>{order_total:.2f} {escape(order_currency)}</b>\n"
        "Товары зарезервированы на 15 минут.\n\n"
        f"Для оплаты отправьте команду: <code>/pay {escape(order_number)}</code>"
    )


@router.message(Command("orders"))
async def orders_command(message: Message) -> None:
    if message.from_user is None:
        return
    customer_id = await ensure_customer(message.from_user)
    async with AsyncSessionFactory() as session:
        result = await session.execute(
            select(Order)
            .where(Order.customer_id == customer_id)
            .order_by(Order.created_at.desc())
            .limit(10)
        )
        orders = list(result.scalars().all())

    if not orders:
        await message.answer("У вас пока нет заказов.")
        return

    lines = ["<b>Последние заказы</b>"]
    for order in orders:
        lines.append(
            f"• <b>{escape(order.order_number)}</b> — "
            f"{order.total:.2f} {escape(order.currency)} — {escape(order.status)}"
        )
    await message.answer("\n".join(lines))

