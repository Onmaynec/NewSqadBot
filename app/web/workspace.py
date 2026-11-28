"""Obsidian Workspace 2.0: owner-only cross-module queries and saved views.

Only compact record metadata is returned here; detailed actions continue through
their original, authorized and CSRF-protected module endpoints.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from aiohttp import web
from sqlalchemy import String, case, cast, func, literal, or_, select, text, union_all
from sqlalchemy.exc import IntegrityError

from app.models import Application, ModerationCase, StoreOrder, Ticket, TicketCategory, WorkspaceView
from app.services.store import OPEN_STATES
from app.web.server import json_payload
from app.web.staff_center import OPEN_APPLICATION, OPEN_TICKET, local_operator_id, owner

KINDS = ("application", "ticket", "complaint", "moderation", "order")
LINKS = {"application": "Заявки", "ticket": "Тикеты", "complaint": "Тикеты",
         "moderation": "Модерация", "order": "Магазин заказов", "member": "Список участников"}
PRIORITIES = ("low", "normal", "high", "urgent")
DEFAULT_FILTERS = {"kind": "all", "assignment": "all", "q": "", "priority": "all",
                   "scope": "open", "sort": "priority"}
FILTER_OPTIONS = {"kind": {"all", *KINDS}, "assignment": {"all", "mine", "unassigned", "assigned"},
                  "priority": {"all", *PRIORITIES}, "scope": {"open", "all"},
                  "sort": {"priority", "newest", "oldest"}}


def checked_filters(data):
    if not isinstance(data, dict) or set(data) - DEFAULT_FILTERS.keys():
        raise web.HTTPBadRequest(text="Неверные поля фильтра.")
    result = {**DEFAULT_FILTERS, **data}
    for key, options in FILTER_OPTIONS.items():
        if not isinstance(result[key], str) or result[key] not in options:
            raise web.HTTPBadRequest(text=f"Недопустимый фильтр: {key}.")
    q = result["q"]
    if not isinstance(q, str) or len(q) > 80 or any(ord(char) < 32 for char in q):
        raise web.HTTPBadRequest(text="Поиск: до 80 символов.")
    result["q"] = q.strip()
    return result


def pagination(request, default=50):
    page = request.query.get("page", "1")
    size = request.query.get("limit", str(default))
    if not re.fullmatch(r"[1-9][0-9]{0,4}", page) or not re.fullmatch(r"[1-9][0-9]{0,2}", size):
        raise web.HTTPBadRequest(text="Недопустимый номер страницы.")
    page, size = int(page), int(size)
    if page > 10000 or size > 100:
        raise web.HTTPBadRequest(text="Страница должна содержать до 100 записей.")
    return page, size


def items_query(guild_id, open_only=True):
    def cols(kind, model, title, assigned, at, details, priority, form_key=None):
        return select(
            kind.label("kind"), model.id.label("id"), title.label("title"),
            model.status.label("status"), assigned.label("assigned_to"),
            model.user_id.label("user_id"), at.label("created_at"),
            details.label("details"), priority.label("priority"),
            (form_key if form_key is not None else literal(None)).label("form_key"),
        ).where(model.guild_id == guild_id)

    app = cols(literal("application"), Application, Application.name, Application.reviewer_id,
               Application.created_at, Application.username, literal("normal"), Application.form_key)
    ticket = cols(case((TicketCategory.key == "complaint", "complaint"), else_="ticket"),
        Ticket, Ticket.subject, Ticket.assignee_id, Ticket.updated_at,
        TicketCategory.title, Ticket.priority).join(
        TicketCategory, (TicketCategory.id == Ticket.category_id) & (TicketCategory.guild_id == guild_id))
    moderation = cols(literal("moderation"), ModerationCase, ModerationCase.kind,
        ModerationCase.moderator_id, ModerationCase.created_at, literal("Дело модерации"), literal("normal"))
    order = cols(literal("order"), StoreOrder, StoreOrder.product_title, StoreOrder.assignee_id,
        StoreOrder.updated_at, StoreOrder.sku,
        case((StoreOrder.priority == 2, "urgent"), (StoreOrder.priority == 1, "high"), else_="normal"))
    if open_only:
        app = app.where(Application.status.in_(OPEN_APPLICATION))
        ticket = ticket.where(Ticket.status.in_(OPEN_TICKET))
        moderation = moderation.where(ModerationCase.status.in_(("pending", "active")))
        order = order.where(or_(StoreOrder.status.in_(OPEN_STATES), StoreOrder.dispute_status == "open"))
    return union_all(app, ticket, moderation, order).subquery("records")


def search_condition(rows, q):
    q = q.casefold()
    if q.startswith("#") and q[1:].isascii() and q[1:].isdecimal():
        return cast(rows.c.id, String) == q[1:]
    return or_(*(func.instr(func.nsq_casefold(col), q) > 0 for col in
                 (rows.c.title, rows.c.details, cast(rows.c.id, String), cast(rows.c.user_id, String))))


def public(row):
    item = dict(row)
    item["link"] = LINKS[item["kind"]]
    item["user_id"] = str(item["user_id"])
    item["assigned_to"] = str(item["assigned_to"]) if item["assigned_to"] else None
    return item


async def inbox(request):
    bot, member = await owner(request)
    operator = local_operator_id(bot, member)
    page, size = pagination(request)
    filters = checked_filters({key: request.query[key] for key in DEFAULT_FILTERS if key in request.query})
    rows = items_query(bot.config.guild_id, filters["scope"] == "open")
    cond = []
    if filters["kind"] != "all":
        cond.append(rows.c.kind == filters["kind"])
    if filters["assignment"] == "mine":
        cond.append(rows.c.assigned_to == operator if operator else literal(False))
    elif filters["assignment"] == "unassigned":
        cond.append(rows.c.assigned_to.is_(None))
    elif filters["assignment"] == "assigned":
        cond.append(rows.c.assigned_to.is_not(None))
    if filters["priority"] != "all":
        cond.append(rows.c.priority == filters["priority"])
    if filters["q"]:
        cond.append(search_condition(rows, filters["q"]))
    # Stable tie-breaker also when IDs overlap across modules.
    recent = (rows.c.created_at.desc(), rows.c.kind, rows.c.id.desc())
    ranking = case((rows.c.priority == "urgent", 4), (rows.c.priority == "high", 3),
                   (rows.c.priority == "normal", 2), else_=1)
    ordering = ((ranking.desc(), *recent) if filters["sort"] == "priority" else
                (rows.c.created_at, rows.c.kind, rows.c.id) if filters["sort"] == "oldest" else recent)
    async with bot.database.sessions() as session:
        # Both page and count use the same SQLite read snapshot.
        await session.execute(text("BEGIN"))
        counts_rows = (await session.execute(select(rows.c.kind, func.count()).where(*cond)
                                            .group_by(rows.c.kind))).all()
        matches = (await session.execute(select(rows).where(*cond).order_by(*ordering)
                                         .offset((page - 1) * size).limit(size))).mappings().all()
    counts = {kind: 0 for kind in KINDS}
    counts.update(dict(counts_rows))
    total = sum(counts.values())
    return web.json_response({"items": [public(row) for row in matches], "total": total,
                              "counts": counts, "operator_id": str(operator) if operator else None,
                              "page": page, "page_size": size, "has_next": page * size < total})


async def cached_members(guild, query, *, page=1, size=20):
    if guild is None:
        return [], 0
    query = query.casefold()
    start = (page - 1) * size
    result, count = [], 0
    # No Discord REST enumeration; periodically yield on large guild caches.
    for index, member in enumerate(tuple(guild.members)):
        if index and index % 512 == 0:
            await asyncio.sleep(0)
        if getattr(member, "bot", False):
            continue
        if (query and query not in str(member.id) and query not in member.display_name.casefold()
                and query not in str(getattr(member, "name", "")).casefold()):
            continue
        if start <= count < start + size:
            result.append(member)
        count += 1
    return result, count


def member_public(member):
    joined_at = getattr(member, "joined_at", None)
    avatar = getattr(getattr(member, "display_avatar", None), "url", None)
    return {"id": str(member.id), "name": member.display_name,
            "avatar_url": str(avatar) if avatar else None,
            "joined_at": int(joined_at.timestamp()) if joined_at else None,
            "roles": [str(role.id) for role in getattr(member, "roles", ()) if not role.is_default()]}


async def global_search(request):
    bot, _ = await owner(request)
    query = checked_filters({"q": request.query.get("q", "")})["q"]
    if len(query) < 2 and not (query.isascii() and query.isdecimal()):
        return web.json_response({"items": [], "members": [], "query": query})
    rows = items_query(bot.config.guild_id, False)
    async with bot.database.sessions() as session:
        # Per-module limit avoids one busy module crowding out all other hits.
        results = []
        for kind in KINDS:
            found = (await session.execute(select(rows).where(rows.c.kind == kind,
                search_condition(rows, query)).order_by(rows.c.created_at.desc(), rows.c.id.desc())
                .limit(6))).mappings().all()
            results.extend(public(row) for row in found)
    guild = bot.get_guild(bot.config.guild_id)
    members, count = await cached_members(guild, query, size=8)
    return web.json_response({"query": query, "items": results,
        "members": [member_public(m) for m in members], "member_total": count})


def snowflake(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
        raise web.HTTPBadRequest(text="Некорректный Discord ID.")
    return int(value)


async def member_detail(request):
    bot, _ = await owner(request)
    uid = snowflake(request.match_info["id"])
    guild = bot.get_guild(bot.config.guild_id)
    member = guild.get_member(uid) if guild else None
    if member and getattr(member, "bot", False):
        raise web.HTTPNotFound(text="Участник не найден.")
    rows = items_query(bot.config.guild_id, False)
    async with bot.database.sessions() as session:
        found = (await session.execute(select(rows).where(rows.c.user_id == uid)
            .order_by(rows.c.created_at.desc(), rows.c.kind, rows.c.id.desc()).limit(20))).mappings().all()
        counts = dict((await session.execute(select(rows.c.kind, func.count()).where(
            rows.c.user_id == uid).group_by(rows.c.kind))).all())
    if member is None and not found:
        raise web.HTTPNotFound(text="Участник вне кэша и локальной истории.")
    return web.json_response({"member": member_public(member) if member else {"id": str(uid),
        "name": "Участник вне кэша Discord", "roles": [], "joined_at": None, "avatar_url": None},
        "cached": member is not None, "counts": {k: counts.get(k, 0) for k in KINDS},
        "items": [public(row) for row in found]})


def view_public(row):
    return {"id": row.id, "title": row.title, "filters": json.loads(row.filters_json),
            "updated_at": row.updated_at}


async def view_owner(request, mutation=False):
    bot, member = await owner(request, mutation=mutation)
    actor = local_operator_id(bot, member)
    if not actor:
        raise web.HTTPServiceUnavailable(text="Локальный оператор не определён.")
    return bot, actor


async def views(request):
    bot, actor = await view_owner(request)
    async with bot.database.sessions() as session:
        rows = (await session.scalars(select(WorkspaceView).where(
            WorkspaceView.guild_id == bot.config.guild_id, WorkspaceView.operator_id == actor)
            .order_by(WorkspaceView.title, WorkspaceView.id))).all()
    return web.json_response({"items": [view_public(row) for row in rows]})


async def save_view(request):
    bot, actor = await view_owner(request, mutation=True)
    body = await json_payload(request)
    if set(body) - {"id", "title", "filters"} or not {"title", "filters"} <= set(body):
        raise web.HTTPBadRequest(text="Недопустимые поля представления.")
    title = body["title"]
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80 or any(ord(c) < 32 for c in title):
        raise web.HTTPBadRequest(text="Имя: 1–80 символов.")
    filters = checked_filters(body["filters"])
    identifier = body.get("id")
    if identifier is not None and (type(identifier) is not int or not 0 < identifier <= 2**31-1):
        raise web.HTTPBadRequest(text="Неверный ID представления.")
    try:
        async with bot.database.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            cond = (WorkspaceView.guild_id == bot.config.guild_id, WorkspaceView.operator_id == actor)
            if identifier is None:
                count = await session.scalar(select(func.count()).select_from(WorkspaceView).where(*cond))
                if count >= 30:
                    raise web.HTTPConflict(text="Не более 30 сохранённых представлений.")
                row = WorkspaceView(guild_id=bot.config.guild_id, operator_id=actor)
                session.add(row)
            else:
                row = await session.scalar(select(WorkspaceView).where(*cond, WorkspaceView.id == identifier))
                if row is None:
                    raise web.HTTPNotFound(text="Представление не найдено.")
            row.title = title.strip()
            row.filters_json = json.dumps(filters, ensure_ascii=False)
            row.updated_at = int(time.time())
            await session.flush()
            result = view_public(row)
    except IntegrityError as exc:
        raise web.HTTPConflict(text="Представление с таким именем уже есть.") from exc
    return web.json_response({"item": result})


async def remove_view(request):
    bot, actor = await view_owner(request, mutation=True)
    identifier = snowflake(request.match_info["id"])
    async with bot.database.session() as session:
        row = await session.scalar(select(WorkspaceView).where(
            WorkspaceView.guild_id == bot.config.guild_id, WorkspaceView.operator_id == actor,
            WorkspaceView.id == identifier))
        if row is None:
            raise web.HTTPNotFound(text="Представление не найдено.")
        await session.delete(row)
    return web.json_response({"ok": True})


async def ticket_summary(request):
    bot, _ = await owner(request)
    identifier = snowflake(request.match_info["id"])
    async with bot.database.sessions() as session:
        row = await session.scalar(select(Ticket).where(
            Ticket.guild_id == bot.config.guild_id, Ticket.id == identifier))
    if row is None:
        raise web.HTTPNotFound(text="Обращение не найдено.")
    from app.web.portal import public_ticket
    return web.json_response({"ticket": public_ticket(row)})


def register(app):
    app.router.add_get("/api/workspace/search", global_search)
    app.router.add_get("/api/workspace/members/{id}", member_detail)
    app.router.add_get("/api/workspace/tickets/{id}", ticket_summary)
    app.router.add_get("/api/workspace/views", views)
    app.router.add_post("/api/workspace/views", save_view)
    app.router.add_delete("/api/workspace/views/{id}", remove_view)
