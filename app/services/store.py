"""Real-currency order intake: server-side prices, atomic stock and auditable states.

No card data, payment secrets, Nitro codes or Discord credentials live here.
A buyer's "paid" button is a report, not a verified financial transaction.
"""
from __future__ import annotations

import json
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from sqlalchemy import String, case, cast, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import (
    GuildSetting,
    StoreOrder,
    StoreOrderAudit,
    StoreOrderEvent,
    StorePanel,
    StoreProduct,
    StorePromo,
    StoreStockMovement,
)

SKU = re.compile(r"[a-z0-9][a-z0-9_-]{1,39}\Z")
CURRENCIES = {"RUB": "₽", "EUR": "€", "USD": "$"}
CATEGORIES = {"nitro_gift", "server_boost", "digital", "service", "other"}
OPEN_STATES = ("awaiting_payment", "payment_reported", "processing")
STATES = (*OPEN_STATES, "completed", "cancelled")
UNSET = object()
DEFAULT_RESERVATION_MINUTES = 60
PROMO = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,31}\Z")


class StockConflict(ValueError):
    """Остаток изменился после открытия карточки товара."""


NEXT = {
    "report_payment": (("awaiting_payment",), "payment_reported"),
    "confirm_payment": (("awaiting_payment", "payment_reported"), "processing"),
    "complete": (("processing",), "completed"),
    "cancel": (OPEN_STATES, "cancelled"),
}


def parse_price(value: str) -> int:
    """Convert 12.50 to integer 1250; reject floats, exponent and negatives."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,7}(?:[.,][0-9]{1,2})?", value):
        raise ValueError("Цена: например 399 или 399.50, без знака валюты.")
    try:
        price = Decimal(value.replace(",", "."))
        minor = int(price * 100)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Некорректная цена.") from exc
    if not 1 <= minor <= 999_999_999:
        raise ValueError("Цена должна быть больше нуля и не превышать 9 999 999,99.")
    return minor


def format_money(minor: int, currency: str) -> str:
    units, cents = divmod(minor, 100)
    return f"{units:,}".replace(",", " ") + f",{cents:02d} " + CURRENCIES.get(currency, currency)


def validate_product(*, sku: str, title: str, description: str,
                     category: str, price_minor: int, currency: str,
                     stock: int | None, active: bool, sort_order: int = 0) -> dict:
    if not isinstance(sku, str) or not SKU.fullmatch(sku):
        raise ValueError("Артикул: 2–40 строчных латинских символов, цифр, - или _.")
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 90:
        raise ValueError("Название: от 3 до 90 символов.")
    if not isinstance(description, str) or len(description.strip()) > 600:
        raise ValueError("Описание: максимум 600 символов.")
    if category not in CATEGORIES:
        raise ValueError("Категория товара не поддерживается.")
    if currency not in CURRENCIES:
        raise ValueError("Валюта: RUB, EUR или USD.")
    if type(price_minor) is not int or not 1 <= price_minor <= 999_999_999:
        raise ValueError("Цена должна быть указана в минимальных единицах валюты.")
    if stock is not None and (type(stock) is not int or not 0 <= stock <= 1_000_000):
        raise ValueError("Остаток: от 0 до 1 000 000 либо безлимит.")
    if type(active) is not bool or type(sort_order) is not int or not -999 <= sort_order <= 999:
        raise ValueError("Неверные настройки карточки.")
    return dict(sku=sku, title=title.strip(), description=description.strip(),
                category=category, price_minor=price_minor, currency=currency,
                stock=stock, active=active, sort_order=sort_order)


async def save_product(db, guild_id: int, *, sku: str, title: str,
                       description: str = "", category: str = "digital",
                       price_minor: int, currency: str = "RUB",
                       stock: int | None = None, active: bool = True,
                       sort_order: int = 0, expected_stock=UNSET,
                       create_only: bool = False, actor_id: int = 0,
                       subcategory=UNSET, variant=UNSET, image_url=UNSET,
                       fulfillment_hours=UNSET) -> StoreProduct:
    validated = validate_product(sku=sku, title=title, description=description,
        category=category, price_minor=price_minor, currency=currency, stock=stock,
        active=active, sort_order=sort_order)
    extras = validate_catalog_fields(subcategory=subcategory, variant=variant,
                                    image_url=image_url, fulfillment_hours=fulfillment_hours)
    validated.update(extras)
    now = int(time.time())
    async with db.session() as session:
        # Obtain SQLite's single-writer lease before reading stock for an edit.
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.scalar(select(StoreProduct).where(
            StoreProduct.guild_id == guild_id, StoreProduct.sku == sku))
        if row is None:
            if expected_stock is not UNSET:
                raise StockConflict("Товар изменился. Обновите каталог.")
            count = await session.scalar(select(func.count()).select_from(StoreProduct).where(
                StoreProduct.guild_id == guild_id))
            if count >= 200:
                raise ValueError("Лимит каталога: не более 200 товаров.")
            row = StoreProduct(guild_id=guild_id, **validated,
                               created_at=now, updated_at=now)
            session.add(row)
            await session.flush()
            _movement(session, row, None, row.stock, "create", actor_id, now)
        else:
            if create_only:
                raise StockConflict("Такой артикул уже существует.")
            await _check_stock_change(session, row, stock, expected_stock)
            if row.stock != stock:
                _movement(session, row, row.stock, stock, "edit", actor_id, now)
            for key, value in validated.items():
                setattr(row, key, value)
            row.updated_at = now
        await session.flush()
        return row


async def _check_stock_change(session, row, stock, expected_stock=UNSET) -> None:
    if expected_stock is not UNSET and row.stock != expected_stock:
        raise StockConflict("Остаток изменился. Обновите каталог перед сохранением.")
    if (row.stock is None) != (stock is None):
        open_count = await session.scalar(select(func.count()).select_from(StoreOrder).where(
            StoreOrder.guild_id == row.guild_id, StoreOrder.product_id == row.id,
            StoreOrder.status.in_(OPEN_STATES)))
        if open_count:
            raise StockConflict("Нельзя менять режим остатка, пока есть незавершённые заказы.")


async def change_product(db, guild_id: int, sku: str, *, stock=UNSET, active=UNSET, actor_id: int = 0) -> StoreProduct:
    """Изменение отдельного поля не перезаписывает цену или резерв из старой карточки."""
    if stock is not UNSET and stock is not None and (
            type(stock) is not int or not 0 <= stock <= 1_000_000):
        raise ValueError("Остаток: от 0 до 1 000 000 либо безлимит.")
    if active is not UNSET and type(active) is not bool:
        raise ValueError("Некорректный статус товара.")
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.scalar(select(StoreProduct).where(
            StoreProduct.guild_id == guild_id, StoreProduct.sku == sku))
        if row is None:
            raise ValueError("Товар не найден.")
        if stock is not UNSET:
            await _check_stock_change(session, row, stock)
            if row.stock != stock:
                _movement(session, row, row.stock, stock, "edit", actor_id, int(time.time()))
            row.stock = stock
        if active is not UNSET:
            row.active = active
        row.updated_at = int(time.time())
        await session.flush()
        return row


def _same_checkout(order, user_id: int, product_id: int, quantity: int, promo_code: str = "") -> None:
    if (order.user_id, order.product_id, order.quantity, order.promo_code) != (user_id, product_id, quantity, promo_code):
        raise ValueError("Повторный запрос не соответствует исходному заказу.")


async def products(db, guild_id: int, *, public: bool = False, limit: int = 200) -> list[StoreProduct]:
    async with db.sessions() as session:
        query = select(StoreProduct).where(StoreProduct.guild_id == guild_id)
        if public:
            query = query.where(StoreProduct.active.is_(True),
                                or_(StoreProduct.stock.is_(None), StoreProduct.stock > 0))
        return list((await session.scalars(query.order_by(
            StoreProduct.sort_order, StoreProduct.id).limit(min(max(limit, 1), 200)))).all())


async def product_by_id(db, guild_id: int, product_id: int) -> StoreProduct | None:
    async with db.sessions() as session:
        return await session.scalar(select(StoreProduct).where(
            StoreProduct.id == product_id, StoreProduct.guild_id == guild_id))


async def product_by_sku(db, guild_id: int, sku: str) -> StoreProduct | None:
    async with db.sessions() as session:
        return await session.scalar(select(StoreProduct).where(
            StoreProduct.guild_id == guild_id, StoreProduct.sku == sku))


async def order_by_id(db, guild_id: int, order_id: int) -> StoreOrder | None:
    async with db.sessions() as session:
        return await session.scalar(select(StoreOrder).where(
            StoreOrder.id == order_id, StoreOrder.guild_id == guild_id))


async def make_order(db, guild_id: int, user_id: int, product_id: int,
                     interaction_id: int, *, quantity: int = 1,
                     expected_price: int | None = None,
                     expected_currency: str | None = None, promo_code: str = "",
                     expected_total: int | None = None) -> tuple[StoreOrder, bool]:
    """Use conditional UPDATE to reserve stock and a unique interaction for idempotency.

    Returns (order, created), so a retried Discord interaction never oversells.
    """
    if any(type(v) is not int or v <= 0 for v in (guild_id, user_id, product_id, interaction_id)):
        raise ValueError("Неверный идентификатор.")
    if type(quantity) is not int or not 1 <= quantity <= 10:
        raise ValueError("За один заказ можно купить от 1 до 10 единиц.")
    promo_code = normalize_promo(promo_code, allow_empty=True)
    try:
        async with db.session() as session:
            # Avoid WAL snapshot-upgrade races when two buyers take the final unit.
            # busy_timeout is configured by Database; other writers wait.
            await session.execute(text("BEGIN IMMEDIATE"))
            prior = await session.scalar(select(StoreOrder).where(
                StoreOrder.guild_id == guild_id, StoreOrder.interaction_id == interaction_id))
            if prior is not None:
                _same_checkout(prior, user_id, product_id, quantity, promo_code)
                return prior, False
            now = int(time.time())
            # Release this buyer's overdue holds before applying the open-order limit.
            await _expire_rows(session, guild_id, now, user_id=user_id)
            # SQLite serializes writers; the stock UPDATE is conditional in the same transaction.
            count = await session.scalar(select(func.count()).select_from(StoreOrder).where(
                StoreOrder.guild_id == guild_id, StoreOrder.user_id == user_id,
                StoreOrder.status.in_(OPEN_STATES)))
            if count >= 3:
                raise ValueError("Не более трёх незавершённых заказов. Дождитесь ответа продавца.")
            item = await session.scalar(select(StoreProduct).where(
                StoreProduct.id == product_id, StoreProduct.guild_id == guild_id))
            if item is None or not item.active:
                raise ValueError("Товар больше недоступен.")
            if (expected_price is not None and item.price_minor != expected_price) or (
                    expected_currency is not None and item.currency != expected_currency):
                raise ValueError("Цена или валюта товара изменилась. Откройте каталог и подтвердите новую стоимость.")
            subtotal = item.price_minor * quantity
            if subtotal > 999_999_999:
                raise ValueError("Сумма заказа превышает допустимый лимит.")
            promo = await _valid_promo(session, guild_id, promo_code, now)
            discount = min(subtotal - 1, subtotal * promo.percent // 100) if promo else 0
            total = subtotal - discount
            if expected_total is not None and total != expected_total:
                raise ValueError("Скидка изменилась. Подтвердите новую стоимость.")
            before_stock = item.stock
            if promo:
                promo.uses += 1
            result = await session.execute(update(StoreProduct).where(
                StoreProduct.id == product_id, StoreProduct.guild_id == guild_id,
                StoreProduct.active.is_(True),
                or_(StoreProduct.stock.is_(None), StoreProduct.stock >= quantity),
            ).values(stock=case(
                (StoreProduct.stock.is_(None), None),
                else_=StoreProduct.stock - quantity,
            )).execution_options(synchronize_session=False))
            if result.rowcount != 1:
                raise ValueError("Товар закончился. Обновите каталог.")
            minutes = await _reservation_minutes(session, guild_id)
            order = StoreOrder(
                guild_id=guild_id, user_id=user_id, product_id=product_id,
                interaction_id=interaction_id, sku=item.sku, product_title=item.title,
                quantity=quantity, price_minor=total, currency=item.currency,
                status="awaiting_payment", created_at=now, updated_at=now,
                expires_at=now + minutes * 60, subtotal_minor=subtotal, discount_minor=discount,
                promo_code=promo_code, fulfillment_hours=item.fulfillment_hours)
            session.add(order)
            await session.flush()
            _movement(session, item, before_stock,
                      None if before_stock is None else before_stock - quantity,
                      "reserve", user_id, now, order.id)
            session.add(StoreOrderEvent(order_id=order.id, actor_id=user_id,
                old_status="", new_status=order.status, created_at=now))
            return order, True
    except IntegrityError:
        # Unique interaction_id protection also covers races and process retries.
        async with db.sessions() as session:
            previous = await session.scalar(select(StoreOrder).where(
                StoreOrder.guild_id == guild_id, StoreOrder.interaction_id == interaction_id))
            if previous is not None:
                _same_checkout(previous, user_id, product_id, quantity, promo_code)
                return previous, False
        raise


async def transition(db, guild_id: int, order_id: int, *, actor_id: int,
                     action: str, staff: bool = False,
                     owner_id: int | None = None) -> StoreOrder | None:
    if action not in NEXT or actor_id <= 0:
        raise ValueError("Неизвестное действие над заказом.")
    if action not in ("report_payment", "cancel") and not staff:
        raise PermissionError("Изменить статус может только продавец.")
    before, after = NEXT[action]
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.scalar(select(StoreOrder).where(
            StoreOrder.id == order_id, StoreOrder.guild_id == guild_id))
        if row is None:
            return None
        if not staff and (row.user_id != actor_id or owner_id != actor_id):
            raise PermissionError("Это заказ другого участника.")
        if row.status not in before:
            return None
        if not staff and action == "cancel" and row.status == "processing":
            raise PermissionError("Оплата уже проверена. Для отмены обратитесь к продавцу.")
        now = int(time.time())
        # The same writer lock arbitrates expiration versus payment report.
        if row.status == "awaiting_payment" and row.expires_at is not None and row.expires_at <= now:
            await _cancel(session, row, 0, now, "expired")
            return None
        if after == "cancelled":
            await _cancel(session, row, actor_id, now, "cancelled")
            return row
        if after == "completed" and row.dispute_status == "open":
            raise ValueError("Сначала разрешите спор по заказу.")
        result = await session.execute(update(StoreOrder).where(
            StoreOrder.id == order_id, StoreOrder.guild_id == guild_id,
            StoreOrder.status == row.status,
        ).values(status=after, updated_at=now,
                 completed_at=now if after == "completed" else None,
                 paid_at=now if after == "processing" else row.paid_at)
         .execution_options(synchronize_session=False))
        if result.rowcount != 1:
            return None
        session.add(StoreOrderEvent(order_id=order_id, actor_id=actor_id,
            old_status=row.status, new_status=after, created_at=now))
    return await order_by_id(db, guild_id, order_id)


async def orders(db, guild_id: int, *, user_id: int | None = None,
                 status: str | None = None, limit: int = 50, offset: int = 0, q: str = "", priority_first: bool = False) -> list[StoreOrder]:
    if status is not None and status not in STATES:
        raise ValueError("Неизвестный статус заказа.")
    async with db.sessions() as session:
        stmt = select(StoreOrder).where(StoreOrder.guild_id == guild_id)
        if user_id is not None:
            stmt = stmt.where(StoreOrder.user_id == user_id)
        if status is not None:
            stmt = stmt.where(StoreOrder.status == status)
        if q:
            stmt = stmt.where(or_(StoreOrder.sku.contains(q, autoescape=True),
                StoreOrder.product_title.contains(q, autoescape=True),
                cast(StoreOrder.id, String) == q.lstrip("#"), cast(StoreOrder.user_id, String) == q))
        ordering = (StoreOrder.priority.desc(), StoreOrder.id.desc()) if priority_first else (StoreOrder.id.desc(),)
        return list((await session.scalars(stmt.order_by(*ordering).offset(max(0, offset))
            .limit(max(1, min(limit, 200))))).all())


async def open_orders(db, guild_id: int, *, missing_card: bool = False,
                      after_id: int = 0, limit: int = 200) -> list[StoreOrder]:
    """Постраничное восстановление только активных заказов, включая старые."""
    async with db.sessions() as session:
        stmt = select(StoreOrder).where(StoreOrder.guild_id == guild_id,
            StoreOrder.status.in_(OPEN_STATES), StoreOrder.id > after_id)
        if missing_card:
            stmt = stmt.where(StoreOrder.staff_message_id.is_(None))
        return list((await session.scalars(stmt.order_by(StoreOrder.id).limit(limit))).all())


async def events(db, guild_id: int, order_id: int) -> list[StoreOrderEvent]:
    if await order_by_id(db, guild_id, order_id) is None:
        return []
    async with db.sessions() as session:
        return list((await session.scalars(select(StoreOrderEvent).where(
            StoreOrderEvent.order_id == order_id).order_by(StoreOrderEvent.id).limit(50))).all())


async def set_staff_message(db, guild_id: int, order_id: int,
                            channel_id: int, message_id: int) -> bool:
    async with db.session() as session:
        result = await session.execute(update(StoreOrder).where(
            StoreOrder.guild_id == guild_id, StoreOrder.id == order_id,
            StoreOrder.staff_message_id.is_(None),
        ).values(staff_channel_id=channel_id, staff_message_id=message_id))
        return result.rowcount == 1


async def clear_staff_message(db, guild_id: int, order_id: int, message_id: int) -> bool:
    async with db.session() as session:
        result = await session.execute(update(StoreOrder).where(
            StoreOrder.guild_id == guild_id, StoreOrder.id == order_id,
            StoreOrder.staff_message_id == message_id,
        ).values(staff_channel_id=None, staff_message_id=None))
        return result.rowcount == 1


async def register_panel(db, guild_id: int, channel_id: int, message_id: int,
                         created_by: int) -> None:
    async with db.session() as session:
        session.add(StorePanel(guild_id=guild_id, channel_id=channel_id,
            message_id=message_id, created_by=created_by, created_at=int(time.time())))


def validate_catalog_fields(**values):
    out = {}
    for key, value in values.items():
        if value is UNSET:
            continue
        if key == "fulfillment_hours":
            if value is not None and (type(value) is not int or not 1 <= value <= 8760):
                raise ValueError("Срок выполнения: 1–8760 часов либо не задан.")
        else:
            limit = 500 if key == "image_url" else 60
            if not isinstance(value, str) or len(value.strip()) > limit:
                raise ValueError(f"Поле {key}: максимум {limit} символов.")
            value = value.strip()
            if key == "image_url" and value:
                url = urlsplit(value)
                if (url.scheme != "https" or not url.hostname or url.username or url.password
                        or any(char.isspace() for char in value)):
                    raise ValueError("Изображение: публичная HTTPS-ссылка без учётных данных.")
        out[key] = value
    return out


def _movement(session, product, previous, current, reason, actor, now, order_id=None):
    session.add(StoreStockMovement(guild_id=product.guild_id, product_id=product.id,
        order_id=order_id, actor_id=actor, before_stock=previous, after_stock=current,
        reason=reason, created_at=now))


def _audit(session, order, actor, action, detail, now):
    session.add(StoreOrderAudit(order_id=order.id, actor_id=actor, action=action,
        detail=json.dumps(detail, ensure_ascii=False), created_at=now))


def validate_reservation(minutes):
    if type(minutes) is not int or not 5 <= minutes <= 10080:
        raise ValueError("Резерв: 5–10080 минут (до 7 дней).")
    return minutes


async def _reservation_minutes(session, guild_id):
    raw = await session.scalar(select(GuildSetting.value_json).where(
        GuildSetting.guild_id == guild_id, GuildSetting.key == "store_reservation_minutes"))
    return validate_reservation(json.loads(raw)) if raw is not None else DEFAULT_RESERVATION_MINUTES


async def _cancel(session, row, actor_id, now, reason):
    old_status = row.status
    row.status, row.resolution = "cancelled", reason
    row.completed_at = row.updated_at = now
    product = await session.scalar(select(StoreProduct).where(
        StoreProduct.id == row.product_id, StoreProduct.guild_id == row.guild_id))
    if product is not None:
        before = product.stock
        if before is not None:
            product.stock += row.quantity
        _movement(session, product, before, product.stock, reason, actor_id, now, row.id)
    # Promo use is counted at successful checkout (not returned on cancellation).
    session.add(StoreOrderEvent(order_id=row.id, actor_id=actor_id,
        old_status=old_status, new_status="cancelled", created_at=now))
    _audit(session, row, actor_id, reason, {"previous_status": old_status}, now)


async def _expire_rows(session, guild_id, now, *, user_id=None, limit=100):
    stmt = select(StoreOrder).where(StoreOrder.guild_id == guild_id,
        StoreOrder.status == "awaiting_payment", StoreOrder.expires_at <= now)
    if user_id is not None:
        stmt = stmt.where(StoreOrder.user_id == user_id)
    rows = list((await session.scalars(stmt.order_by(StoreOrder.id).limit(limit))).all())
    for row in rows:
        await _cancel(session, row, 0, now, "expired")
    # Checkout must see all releases before reserving again.
    await session.flush()
    return rows


async def expire_due(db, guild_id, *, now=None, limit=100):
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        return await _expire_rows(session, guild_id, int(time.time()) if now is None else now,
                                  limit=min(200, max(1, limit)))


def normalize_promo(code, *, allow_empty=False):
    if not isinstance(code, str):
        raise ValueError("Некорректный промокод.")
    code = code.strip().upper()
    if allow_empty and not code:
        return ""
    if not PROMO.fullmatch(code):
        raise ValueError("Промокод: 2–32 латинских символа, цифры, - или _.")
    return code


async def _valid_promo(session, guild_id, code, now):
    if not code:
        return None
    promo = await session.scalar(select(StorePromo).where(
        StorePromo.guild_id == guild_id, StorePromo.code == code))
    if (promo is None or not promo.active or (promo.expires_at is not None and promo.expires_at <= now)
            or (promo.max_uses is not None and promo.uses >= promo.max_uses)):
        raise ValueError("Промокод недействителен или лимит исчерпан.")
    return promo


async def quote(db, guild_id, item, quantity, code=""):
    if type(quantity) is not int or not 1 <= quantity <= 10:
        raise ValueError("Количество: 1–10.")
    code = normalize_promo(code, allow_empty=True)
    subtotal = item.price_minor * quantity
    if not 1 <= subtotal <= 999_999_999:
        raise ValueError("Сумма заказа превышает допустимый лимит.")
    async with db.sessions() as session:
        promo = await _valid_promo(session, guild_id, code, int(time.time()))
    discount = min(subtotal - 1, subtotal * promo.percent // 100) if promo else 0
    return subtotal - discount, discount, code


async def save_promo(db, guild_id, *, code, percent, max_uses=None, active=True, expires_at=None):
    code = normalize_promo(code)
    if type(percent) is not int or not 1 <= percent <= 99:
        raise ValueError("Скидка: целое число 1–99%.")
    if max_uses is not None and (type(max_uses) is not int or not 1 <= max_uses <= 1_000_000):
        raise ValueError("Лимит применений: 1–1000000 либо безлимит.")
    if type(active) is not bool or (expires_at is not None and (
            type(expires_at) is not int or not 1 <= expires_at <= 253402300799)):
        raise ValueError("Неверный статус или срок промокода.")
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.scalar(select(StorePromo).where(
            StorePromo.guild_id == guild_id, StorePromo.code == code))
        if row is None:
            count = await session.scalar(select(func.count()).select_from(StorePromo).where(
                StorePromo.guild_id == guild_id))
            if count >= 200:
                raise ValueError("Лимит 200 промокодов.")
            row = StorePromo(guild_id=guild_id, code=code, uses=0)
            session.add(row)
        row.percent, row.max_uses, row.active, row.expires_at = percent, max_uses, active, expires_at
        await session.flush()
        return row


async def promos(db, guild_id):
    async with db.sessions() as session:
        return list((await session.scalars(select(StorePromo).where(
            StorePromo.guild_id == guild_id).order_by(StorePromo.code))).all())


async def bulk_products(db, guild_id, skus, *, active=UNSET, category=UNSET, subcategory=UNSET):
    if not isinstance(skus, list) or not 1 <= len(skus) <= 200 or any(
            not isinstance(sku, str) or not SKU.fullmatch(sku) for sku in skus):
        raise ValueError("Выберите от 1 до 200 товаров.")
    if active is not UNSET and type(active) is not bool:
        raise ValueError("Некорректная видимость.")
    if category is not UNSET and category not in CATEGORIES:
        raise ValueError("Некорректная категория.")
    fields = validate_catalog_fields(subcategory=subcategory)
    fields.update({k: v for k, v in {"active": active, "category": category}.items() if v is not UNSET})
    if not fields:
        raise ValueError("Не выбраны изменения.")
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        rows = list((await session.scalars(select(StoreProduct).where(
            StoreProduct.guild_id == guild_id, StoreProduct.sku.in_(set(skus))))).all())
        if len(rows) != len(set(skus)):
            raise ValueError("В списке есть неизвестные товары. Обновите каталог.")
        for row in rows:
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = int(time.time())
        return len(rows)


async def update_order(db, guild_id, order_id, *, actor_id, priority=UNSET,
                       assignee_id=UNSET, seller_note=UNSET, dispute_status=UNSET,
                       refund_minor=UNSET, expected_refunded_minor=UNSET):
    if type(actor_id) is not int or actor_id <= 0:
        raise ValueError("Не определён оператор.")
    if priority is not UNSET and (type(priority) is not int or priority not in (0, 1, 2)):
        raise ValueError("Приоритет: 0 обычный, 1 высокий, 2 срочный.")
    if assignee_id is not UNSET and assignee_id is not None and (
            type(assignee_id) is not int or not 0 < assignee_id < 2**63):
        raise ValueError("Неверный ID ответственного.")
    if seller_note is not UNSET and (not isinstance(seller_note, str) or len(seller_note) > 1000):
        raise ValueError("Заметка: до 1000 символов.")
    if dispute_status is not UNSET and dispute_status not in ("open", "resolved"):
        raise ValueError("Спор: open или resolved.")
    if refund_minor is not UNSET and (type(refund_minor) is not int or refund_minor <= 0
                                    or type(expected_refunded_minor) is not int):
        raise ValueError("Возврат: положительная сумма и ожидаемая сумма уже учтённых возвратов.")
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.scalar(select(StoreOrder).where(
            StoreOrder.guild_id == guild_id, StoreOrder.id == order_id))
        if row is None:
            raise ValueError("Заказ не найден.")
        fields = {k: v for k, v in {"priority": priority, "assignee_id": assignee_id,
                  "seller_note": seller_note, "dispute_status": dispute_status}.items() if v is not UNSET}
        if dispute_status == "resolved" and row.dispute_status != "open":
            raise ValueError("Нет открытого спора.")
        now = int(time.time())
        for key, value in fields.items():
            if getattr(row, key) != value:
                _audit(session, row, actor_id, key, {"from": getattr(row, key), "to": value}, now)
                setattr(row, key, value)
        if refund_minor is not UNSET:
            if row.refunded_minor != expected_refunded_minor:
                raise StockConflict("Сумма возвратов изменилась. Обновите заказ.")
            if row.paid_at is None and row.status not in ("processing", "completed"):
                # Older cancelled paid orders still have a confirmation event.
                paid = await session.scalar(select(StoreOrderEvent.id).where(
                    StoreOrderEvent.order_id == row.id, StoreOrderEvent.new_status == "processing").limit(1))
                if paid is None:
                    raise ValueError("Возврат возможен только после ручного подтверждения оплаты.")
            if row.refunded_minor + refund_minor > row.price_minor:
                raise ValueError("Возврат превышает сумму заказа.")
            row.refunded_minor += refund_minor
            _audit(session, row, actor_id, "refund_recorded", {"minor": refund_minor,
                   "total_refunded_minor": row.refunded_minor, "currency": row.currency}, now)
        row.updated_at = now
        await session.flush()
        return row


async def order_audit(db, guild_id, order_id):
    if await order_by_id(db, guild_id, order_id) is None:
        return []
    async with db.sessions() as session:
        return list((await session.scalars(select(StoreOrderAudit).where(
            StoreOrderAudit.order_id == order_id).order_by(StoreOrderAudit.id.desc()).limit(200))).all())


async def stock_movements(db, guild_id, *, product_id=None, offset=0, limit=100):
    async with db.sessions() as session:
        stmt = select(StoreStockMovement).where(StoreStockMovement.guild_id == guild_id)
        if product_id is not None:
            stmt = stmt.where(StoreStockMovement.product_id == product_id)
        return list((await session.scalars(stmt.order_by(StoreStockMovement.id.desc())
            .offset(max(0, offset)).limit(max(1, min(limit, 200))))).all())


async def set_contact_channel(db, guild_id, order_id, channel_id, *, expected=None):
    async with db.session() as session:
        result = await session.execute(update(StoreOrder).where(StoreOrder.guild_id == guild_id,
            StoreOrder.id == order_id, StoreOrder.contact_channel_id == expected)
            .values(contact_channel_id=channel_id))
        return result.rowcount == 1


async def pending_expirations(db, guild_id, limit=25, after_id=0):
    async with db.sessions() as session:
        return list((await session.scalars(select(StoreOrder).where(
            StoreOrder.guild_id == guild_id, StoreOrder.id > after_id, StoreOrder.resolution == "expired",
            StoreOrder.expiry_notified.is_(False)).order_by(StoreOrder.id).limit(limit))).all())


async def ack_expiration(db, guild_id, order_id):
    async with db.session() as session:
        await session.execute(update(StoreOrder).where(StoreOrder.guild_id == guild_id,
            StoreOrder.id == order_id, StoreOrder.resolution == "expired").values(expiry_notified=True))
