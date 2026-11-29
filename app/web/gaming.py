"""Owner-only: игровое сообщество и управление турнирами."""
from aiohttp import web

from app.services import gaming
from app.web.moderation_v2 import endpoint, number


@endpoint()
async def overview(request, db, guild, actor, body):
    return {"groups": await gaming.groups(db, guild), "calendar": await gaming.calendar(db, guild, 90),
            "rankings": await gaming.rankings(db, guild)}


@endpoint()
async def group_history(request, db, guild, actor, body):
    return {"items": await gaming.group_history(db, guild, number(request.match_info["id"]))}


@endpoint()
async def tournaments(request, db, guild, actor, body):
    return {"items": await gaming.tournaments(db, guild)}


@endpoint(write=True)
async def create(request, db, guild, actor, body):
    if set(body) != {"title", "game", "capacity", "team_size"} or any(
            not isinstance(body[k], str) for k in ("title", "game")):
        raise ValueError("Укажите название, игру, число команд и размер команды.")
    ident = await gaming.create_tournament(db, guild, actor, body["title"], body["game"],
                                          body["capacity"], body["team_size"])
    return {"id": ident}


@endpoint(write=True)
async def action(request, db, guild, actor, body):
    ident = number(request.match_info["id"])
    kind = body.get("action")
    if kind == "start" and set(body) == {"action"}:
        await gaming.start_tournament(db, guild, ident, actor=actor)
    elif kind == "cancel" and set(body) == {"action"}:
        await gaming.cancel_tournament(db, guild, ident, actor=actor)
    elif kind == "result" and set(body) == {"action", "match", "left", "right"}:
        await gaming.report(db, guild, ident, gaming.integer(body["match"], 1, 2**31-1),
                            actor, body["left"], body["right"])
    else:
        raise web.HTTPBadRequest(text="Неизвестное действие.")
    return {"ok": True}


def register(app):
    app.router.add_get("/api/gaming/overview", overview)
    app.router.add_get("/api/gaming/groups/{id}/history", group_history)
    app.router.add_get("/api/gaming/tournaments", tournaments)
    app.router.add_post("/api/gaming/tournaments", create)
    app.router.add_post("/api/gaming/tournaments/{id}", action)
