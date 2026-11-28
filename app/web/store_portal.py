"""Local-only owner API for the seller storefront; payment execution is external."""
from __future__ import annotations

import csv
import io
import json

from aiohttp import web
from sqlalchemy import func, select

from app.models import StoreOrder
from app.services import store as service
from app.web.server import json_payload, require_csrf, require_role, state

API_VERSION = "1.0"


async def auth(request: web.Request, *, mutation: bool = False):
    role, member = await require_role(request, "owner")
    if role != "owner":
        raise web.HTTPForbidden(text="Доступ к магазину ограничен владельцем.")
    if mutation:
        require_csrf(request)
    bot = state(request).bot
    operator = member.id if member is not None else (
        getattr(bot.config, "web_local_operator_id", 0)
        or getattr(bot.get_guild(bot.config.guild_id), "owner_id", 0))
    return bot, operator


def identifier(raw: str) -> int:
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal():
        raise web.HTTPBadRequest(text="Некорректный номер заказа.")
    number = int(raw)
    if not 0 < number <= 2**63 - 1:
        raise web.HTTPBadRequest(text="Некорректный номер заказа.")
    return number


def product_public(row) -> dict:
    return {
        "id": row.id, "sku": row.sku, "title": row.title,
        "description": row.description, "category": row.category,
        "price_minor": row.price_minor, "currency": row.currency,
        "stock": row.stock, "active": row.active, "sort_order": row.sort_order,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "subcategory": row.subcategory, "variant": row.variant, "image_url": row.image_url,
        "fulfillment_hours": row.fulfillment_hours,
    }


def order_public(row) -> dict:
    return {
        "id": row.id, "user_id": str(row.user_id), "product_id": row.product_id,
        "sku": row.sku, "product_title": row.product_title,
        "quantity": row.quantity, "price_minor": row.price_minor,
        "currency": row.currency, "status": row.status,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "completed_at": row.completed_at, "expires_at": row.expires_at,
        "priority": row.priority, "assignee_id": str(row.assignee_id) if row.assignee_id else None,
        "seller_note": row.seller_note, "contact_channel_id": str(row.contact_channel_id) if row.contact_channel_id else None,
        "resolution": row.resolution, "dispute_status": row.dispute_status,
        "subtotal_minor": row.subtotal_minor if row.subtotal_minor is not None else row.price_minor,
        "discount_minor": row.discount_minor, "promo_code": row.promo_code,
        "refunded_minor": row.refunded_minor, "paid_at": row.paid_at,
        "fulfillment_hours": row.fulfillment_hours,
    }


async def products_get(request: web.Request) -> web.Response:
    bot, _ = await auth(request)
    rows = await service.products(bot.database, bot.config.guild_id)
    return web.json_response({"items": [product_public(row) for row in rows],
                              "contract": API_VERSION})


async def product_save(request: web.Request) -> web.Response:
    bot, actor = await auth(request, mutation=True)
    value = await json_payload(request)
    allowed = {"sku", "title", "description", "category", "price_minor",
               "currency", "stock", "active", "sort_order", "expected_stock", "create_only",
               "subcategory", "variant", "image_url", "fulfillment_hours"}
    if set(value) - allowed:
        raise web.HTTPUnprocessableEntity(text="Некорректные поля товара.")
    expected = value.get("expected_stock", service.UNSET)
    if expected is not service.UNSET and expected is not None and (
            type(expected) is not int or not 0 <= expected):
        raise web.HTTPUnprocessableEntity(text="Некорректный ожидаемый остаток.")
    create_only = value.get("create_only", False)
    if type(create_only) is not bool or (create_only and expected is not service.UNSET):
        raise web.HTTPUnprocessableEntity(text="Некорректный режим сохранения.")
    try:
        row = await service.save_product(bot.database, bot.config.guild_id,
            sku=value.get("sku"), title=value.get("title"),
            description=value.get("description", ""), category=value.get("category", "digital"),
            price_minor=value.get("price_minor"), currency=value.get("currency", "RUB"),
            stock=value.get("stock"), active=value.get("active", True),
            sort_order=value.get("sort_order", 0), expected_stock=expected,
            create_only=create_only, actor_id=actor or 0,
            **{k: value[k] for k in ("subcategory", "variant", "image_url", "fulfillment_hours") if k in value})
    except service.StockConflict as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
    return web.json_response({"item": product_public(row)})


async def orders_get(request: web.Request) -> web.Response:
    bot, _ = await auth(request)
    status = request.query.get("status") or None
    try:
        offset, limit = pagination(request, default=50)
        q = request.query.get("q", "")
        if len(q) > 100:
            raise ValueError("Поиск: до 100 символов.")
        rows = await service.orders(bot.database, bot.config.guild_id, status=status,
            limit=limit+1, offset=offset, q=q, priority_first=request.query.get("priority") == "1")
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({"items": [order_public(row) for row in rows[:limit]],
                              "offset": offset, "limit": limit, "has_more": len(rows) > limit,
                              "contract": API_VERSION})

async def order_detail(request: web.Request) -> web.Response:
    bot, _ = await auth(request)
    num = identifier(request.match_info["id"])
    row = await service.order_by_id(bot.database, bot.config.guild_id, num)
    if row is None:
        raise web.HTTPNotFound(text="Заказ не найден.")
    events = await service.events(bot.database, bot.config.guild_id, num)
    audit = await service.order_audit(bot.database, bot.config.guild_id, num)
    return web.json_response({"order": order_public(row),
        "audit": [{"action": event.action, "detail": json.loads(event.detail),
                   "actor_id": str(event.actor_id), "at": event.created_at} for event in audit],
        "history": [{
            "from": step.old_status, "to": step.new_status,
            "actor_id": str(step.actor_id), "at": step.created_at
        } for step in events[:50]]})


async def order_action(request: web.Request) -> web.Response:
    bot, actor = await auth(request, mutation=True)
    if not actor:
        raise web.HTTPServiceUnavailable(text="Не определён оператор для журнала действий.")
    num = identifier(request.match_info["id"])
    value = await json_payload(request)
    action = value.get("action")
    if action not in ("confirm_payment", "complete", "cancel") or set(value) != {"action"}:
        raise web.HTTPUnprocessableEntity(text="Разрешены confirm_payment, complete, cancel.")
    try:
        order = await service.transition(bot.database, bot.config.guild_id, num,
                                         actor_id=actor, action=action, staff=True)
    except ValueError as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    if order is None:
        raise web.HTTPConflict(text="Заказ не найден или переход статуса невозможен.")
    cog = bot.get_cog("Store") if hasattr(bot, "get_cog") else None
    if cog:
        await cog.sync_staff(order)
        await cog.notify_buyer(order)
    return web.json_response({"order": order_public(order)})


async def settings_get(request: web.Request) -> web.Response:
    bot, _ = await auth(request)
    return web.json_response({
        "staff_channel_id": str(await bot.database.get_setting(
            bot.config.guild_id, "store_staff_channel_id", "") or ""),
        "payment_instructions": await bot.database.get_setting(
            bot.config.guild_id, "store_payment_instructions", ""),
        "reservation_minutes": await bot.database.get_setting(
            bot.config.guild_id, "store_reservation_minutes", service.DEFAULT_RESERVATION_MINUTES),
        "contract": API_VERSION,
    })


async def settings_save(request: web.Request) -> web.Response:
    bot, actor = await auth(request, mutation=True)
    if not actor:
        raise web.HTTPServiceUnavailable(text="Не определён оператор.")
    value = await json_payload(request)
    if set(value) == {"reservation_minutes"}:
        try:
            minutes = service.validate_reservation(value["reservation_minutes"])
        except ValueError as exc:
            raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
        await bot.database.set_setting(bot.config.guild_id, "store_reservation_minutes", minutes, actor_id=actor)
        return web.json_response({"ok": True})
    if set(value) != {"staff_channel_id", "payment_instructions"}:
        raise web.HTTPUnprocessableEntity(text="Требуются канал и инструкция оплаты.")
    note, raw_id = value["payment_instructions"], value["staff_channel_id"]
    if not isinstance(note, str) or not 20 <= len(note.strip()) <= 650:
        raise web.HTTPUnprocessableEntity(text="Инструкция оплаты: от 20 до 650 символов.")
    if not isinstance(raw_id, str) or not raw_id.isascii() or not raw_id.isdecimal():
        raise web.HTTPUnprocessableEntity(text="Укажите Discord ID приватного канала.")
    channel_id = int(raw_id)
    if channel_id <= 0 or channel_id >= 2**64:
        raise web.HTTPUnprocessableEntity(text="Неверный ID Discord-канала.")
    guild = bot.get_guild(bot.config.guild_id)
    channel = guild.get_channel(channel_id) if guild else None
    import discord

    if not isinstance(channel, discord.TextChannel):
        raise web.HTTPUnprocessableEntity(text="Канал не найден в Discord. Выберите существующий текстовый канал.")
    if channel.permissions_for(guild.default_role).view_channel:
        raise web.HTTPUnprocessableEntity(text="Канал должен быть невидим для @everyone.")
    bot_member = guild.me
    permissions = channel.permissions_for(bot_member) if bot_member is not None else None
    if not permissions or not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
        raise web.HTTPUnprocessableEntity(text="У бота нет прав на чтение, отправку сообщений и embeds.")
    await bot.database.set_setting(bot.config.guild_id, "store_staff_channel_id",
                                   channel_id, actor_id=actor)
    await bot.database.set_setting(bot.config.guild_id, "store_payment_instructions",
                                   note.strip(), actor_id=actor)
    return web.json_response({"ok": True})


async def analytics(request: web.Request) -> web.Response:
    bot, _ = await auth(request)
    async with bot.database.sessions() as session:
        status_rows = (await session.execute(select(
            StoreOrder.status, func.count(StoreOrder.id)).where(
            StoreOrder.guild_id == bot.config.guild_id).group_by(StoreOrder.status))).all()
        revenue = (await session.execute(select(
            StoreOrder.currency, func.sum(StoreOrder.price_minor)).where(
            StoreOrder.guild_id == bot.config.guild_id,
            StoreOrder.status == "completed").group_by(StoreOrder.currency))).all()
        refunds = (await session.execute(select(StoreOrder.currency,
            func.sum(StoreOrder.refunded_minor)).where(StoreOrder.guild_id == bot.config.guild_id)
            .group_by(StoreOrder.currency))).all()
        net = (await session.execute(select(StoreOrder.currency,
            func.sum(StoreOrder.price_minor - StoreOrder.refunded_minor)).where(
            StoreOrder.guild_id == bot.config.guild_id, StoreOrder.status == "completed")
            .group_by(StoreOrder.currency))).all()
        popularity = (await session.execute(select(StoreOrder.sku, func.sum(StoreOrder.quantity),
            func.count(StoreOrder.id)).where(StoreOrder.guild_id == bot.config.guild_id,
            StoreOrder.status == "completed").group_by(StoreOrder.sku)
            .order_by(func.sum(StoreOrder.quantity).desc()).limit(10))).all()
        average = await session.scalar(select(func.avg(StoreOrder.completed_at - StoreOrder.paid_at)).where(
            StoreOrder.guild_id == bot.config.guild_id, StoreOrder.status == "completed",
            StoreOrder.paid_at.is_not(None)))
        expired = await session.scalar(select(func.count(StoreOrder.id)).where(
            StoreOrder.guild_id == bot.config.guild_id, StoreOrder.resolution == "expired"))
    return web.json_response({
        "counts": {name: count for name, count in status_rows},
        "completed_minor_by_currency": {code: amount for code, amount in revenue},
        "refunded_minor_by_currency": dict(refunds),
        "completed_net_minor_by_currency": dict(net),
        "popular_products": [{"sku": sku, "quantity": quantity, "orders": count} for sku, quantity, count in popularity],
        "average_fulfillment_seconds": round(average) if average is not None else None,
        "expired": expired,
        "note": "Суммы отмеченных выполненными заказов, не подтверждённая выручка платёжного провайдера.",
    })


def pagination(request, default=100):
    offset, limit = int(request.query.get("offset", "0")), int(request.query.get("limit", str(default)))
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 199:
        raise ValueError("Некорректная страница.")
    return offset, limit


def promo_public(row):
    return {k: getattr(row, k) for k in ("code", "percent", "max_uses", "uses", "active", "expires_at")}


async def promo_get(request):
    bot, _ = await auth(request)
    return web.json_response({"items": [promo_public(row) for row in await service.promos(
        bot.database, bot.config.guild_id)]})


async def promo_save(request):
    bot, _ = await auth(request, mutation=True)
    value = await json_payload(request)
    if not {"code", "percent"} <= set(value) or set(value) - {"code", "percent", "max_uses", "active", "expires_at"}:
        raise web.HTTPUnprocessableEntity(text="Некорректные поля промокода.")
    try:
        row = await service.save_promo(bot.database, bot.config.guild_id, **value)
    except (ValueError, TypeError) as exc:
        raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
    return web.json_response({"item": promo_public(row)})


async def product_bulk(request):
    bot, _ = await auth(request, mutation=True)
    value = await json_payload(request)
    if "skus" not in value or set(value) - {"skus", "active", "category", "subcategory"}:
        raise web.HTTPUnprocessableEntity(text="Некорректные поля массового изменения.")
    try:
        count = await service.bulk_products(bot.database, bot.config.guild_id, **value)
    except (ValueError, TypeError) as exc:
        raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
    return web.json_response({"updated": count})


async def movements_get(request):
    bot, _ = await auth(request)
    try:
        offset, limit = pagination(request)
        product_id = identifier(request.query["product_id"]) if "product_id" in request.query else None
        rows = await service.stock_movements(bot.database, bot.config.guild_id,
            offset=offset, limit=limit+1, product_id=product_id)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({"items": [{**{k: getattr(row, k) for k in (
        "id", "product_id", "order_id", "before_stock", "after_stock", "reason", "created_at")},
        "actor_id": str(row.actor_id)} for row in rows[:limit]], "has_more": len(rows) > limit})


async def order_manage(request):
    bot, actor = await auth(request, mutation=True)
    if not actor:
        raise web.HTTPServiceUnavailable(text="Не определён оператор.")
    value = await json_payload(request)
    if not value or set(value) - {"priority", "assignee_id", "seller_note", "dispute_status",
                                 "refund_minor", "expected_refunded_minor"}:
        raise web.HTTPUnprocessableEntity(text="Некорректные поля заказа.")
    if "assignee_id" in value and value["assignee_id"] is not None:
        value["assignee_id"] = identifier(value["assignee_id"])
        guild = bot.get_guild(bot.config.guild_id)
        if guild is None or guild.get_member(value["assignee_id"]) is None:
            raise web.HTTPUnprocessableEntity(text="Ответственный должен быть участником сервера.")
    try:
        order = await service.update_order(bot.database, bot.config.guild_id,
            identifier(request.match_info["id"]), actor_id=actor, **value)
    except service.StockConflict as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise web.HTTPUnprocessableEntity(text=str(exc)) from exc
    cog = bot.get_cog("Store") if hasattr(bot, "get_cog") else None
    if cog:
        await cog.sync_staff(order)
    return web.json_response({"order": order_public(order)})


async def order_contact(request):
    bot, actor = await auth(request, mutation=True)
    if not actor:
        raise web.HTTPServiceUnavailable(text="Не определён оператор.")
    cog = bot.get_cog("Store") if hasattr(bot, "get_cog") else None
    if not cog:
        raise web.HTTPServiceUnavailable(text="Модуль Discord недоступен.")
    import discord
    try:
        channel = await cog.contact_channel(identifier(request.match_info["id"]), actor, staff=True)
    except ValueError as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    except discord.HTTPException as exc:
        raise web.HTTPServiceUnavailable(text="Discord не смог создать канал.") from exc
    return web.json_response({"channel_id": str(channel.id)})


def csv_cell(value):
    # Prevent execution of user-controlled spreadsheet formulas.
    return "'" + value if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t","\r","\n"))) else value


async def export_orders(request):
    bot, _ = await auth(request)
    status = request.query.get("status") or None
    if status is not None and status not in service.STATES:
        raise web.HTTPBadRequest(text="Неизвестный статус.")
    # A single read snapshot gives a consistent report even during checkout.
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    fields = ("id", "sku", "product_title", "quantity", "currency", "subtotal_minor", "discount_minor",
              "price_minor", "refunded_minor", "status", "resolution", "dispute_status", "created_at", "completed_at")
    writer.writerow(fields)
    async with bot.database.sessions() as session:
        stmt = select(StoreOrder).where(StoreOrder.guild_id == bot.config.guild_id)
        if status:
            stmt = stmt.where(StoreOrder.status == status)
        rows = list((await session.scalars(stmt.order_by(StoreOrder.id.desc()).limit(10001))).all())
        for row in rows[:10000]:
            obj = order_public(row)
            writer.writerow([csv_cell(obj[k]) for k in fields])
    return web.Response(text="\ufeff" + buffer.getvalue(), content_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="store-orders.csv"',
                 "X-Export-Truncated": "true" if len(rows) > 10000 else "false", "Cache-Control": "no-store"})


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/store/products", products_get)
    app.router.add_post("/api/v1/store/products", product_save)
    app.router.add_get("/api/v1/store/orders", orders_get)
    app.router.add_get("/api/v1/store/orders/export", export_orders)
    app.router.add_get("/api/v1/store/orders/{id}", order_detail)
    app.router.add_post("/api/v1/store/orders/{id}/action", order_action)
    app.router.add_get("/api/v1/store/settings", settings_get)
    app.router.add_post("/api/v1/store/settings", settings_save)
    app.router.add_get("/api/v1/store/analytics", analytics)
    app.router.add_post("/api/v1/store/orders/{id}/manage", order_manage)
    app.router.add_post("/api/v1/store/orders/{id}/contact", order_contact)
    app.router.add_get("/api/v1/store/promos", promo_get)
    app.router.add_post("/api/v1/store/promos", promo_save)
    app.router.add_post("/api/v1/store/products/bulk", product_bulk)
    app.router.add_get("/api/v1/store/movements", movements_get)
