"""Локальные owner-only API модерации и сценариев; все записи с CSRF."""
from __future__ import annotations

from functools import wraps

from aiohttp import web

from app.services import automation
from app.services import moderation_v2 as mod
from app.web.server import json_payload
from app.web.staff_center import local_operator_id, owner


def endpoint(*, write=False):
    def decorate(fn):
        @wraps(fn)
        async def handler(request):
            bot, member = await owner(request, mutation=write)
            actor = local_operator_id(bot, member)
            if write and not actor:
                raise web.HTTPForbidden(text="Настройте ID локального оператора.")
            try:
                body = await json_payload(request) if write else {}
                result = await fn(request, bot.database, bot.config.guild_id, actor, body)
                return web.json_response(result)
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from exc
        return handler
    return decorate


def number(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise ValueError("Некорректный номер записи.")
    return mod.integer(int(value), 1, 2**31-1)


def cursor(request):
    value = request.query.get("before")
    return number(value) if value is not None else 2**63-1


@endpoint()
async def get_policy(request, db, guild, actor, body):
    return {"policy": await mod.policy(db, guild)}


@endpoint(write=True)
async def save_policy(request, db, guild, actor, body):
    cfg = mod.policy_check(body)
    await db.set_setting(guild, "moderation_v2_policy", cfg, actor_id=actor)
    return {"policy": cfg}


@endpoint()
async def violations(request, db, guild, actor, body):
    raw = request.query.get("user")
    uid = automation.identifier(raw) if raw else None
    data = await mod.violation_list(db, guild, uid, before=cursor(request))
    data["score"] = await mod.score(db, guild, uid) if uid else None
    return data


@endpoint(write=True)
async def create_violation(request, db, guild, actor, body):
    return {"item": await mod.create_violation(db, guild, actor, automation.identifier(body.get("user_id")), body)}


@endpoint(write=True)
async def update_violation(request, db, guild, actor, body):
    ident = number(request.match_info["id"])
    if body.get("action") == "void":
        await mod.void_violation(db, guild, actor, ident, body.get("reason"))
    elif body.get("action") == "link":
        await mod.link_case(db, guild, actor, ident, body.get("case_id"))
    else:
        raise ValueError("Неизвестное действие.")
    return {"ok": True}


@endpoint()
async def appeals(request, db, guild, actor, body):
    return await mod.appeal_list(db, guild, status=request.query.get("status", "all"), before=cursor(request))


@endpoint(write=True)
async def create_appeal(request, db, guild, actor, body):
    return {"item": await mod.submit_appeal(db, guild, actor,
            mod.integer(body.get("case_id"), 1, 2**31-1), body.get("reason"), staff=True)}


@endpoint()
async def appeal_detail(request, db, guild, actor, body):
    return {"item": await mod.appeal_detail(db, guild, number(request.match_info["id"]))}


@endpoint(write=True)
async def appeal_review(request, db, guild, actor, body):
    status = body.get("status")
    if not isinstance(status, str):
        raise ValueError("Неизвестный статус.")
    return {"item": await mod.review_appeal(db, guild, actor, number(request.match_info["id"]),
                                           status, body.get("note"))}


@endpoint()
async def rules(request, db, guild, actor, body):
    return {"items": await automation.list_rules(db, guild), "operator_id": str(actor or "")}


@endpoint(write=True)
async def create_rule(request, db, guild, actor, body):
    return {"item": await automation.save_rule(db, guild, actor, body.get("title"), body.get("config"))}


@endpoint(write=True)
async def update_rule(request, db, guild, actor, body):
    ident = number(request.match_info["id"])
    if "enabled" in body:
        return {"item": await automation.toggle(db, guild, actor, ident, body["enabled"])}
    return {"item": await automation.save_rule(db, guild, actor, body.get("title"), body.get("config"), ident=ident)}


@endpoint(write=True)
async def preview(request, db, guild, actor, body):
    return await automation.preview(db, guild, body.get("config"), body.get("source_id"))


@endpoint()
async def runs(request, db, guild, actor, body):
    return await automation.history(db, guild, number(request.match_info["id"]), before=cursor(request))


def register(app):
    base = "/api/moderation-v2"
    app.router.add_get(base + "/policy", get_policy)
    app.router.add_post(base + "/policy", save_policy)
    app.router.add_get(base + "/violations", violations)
    app.router.add_post(base + "/violations", create_violation)
    app.router.add_post(base + "/violations/{id}", update_violation)
    app.router.add_get(base + "/appeals", appeals)
    app.router.add_post(base + "/appeals", create_appeal)
    app.router.add_get(base + "/appeals/{id}", appeal_detail)
    app.router.add_post(base + "/appeals/{id}", appeal_review)
    app.router.add_get("/api/automation/rules", rules)
    app.router.add_post("/api/automation/rules", create_rule)
    app.router.add_post("/api/automation/preview", preview)
    app.router.add_post("/api/automation/rules/{id}", update_rule)
    app.router.add_get("/api/automation/rules/{id}/runs", runs)
