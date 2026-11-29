"""Игровое сообщество: изолированные по серверу транзакции и неизменяемые результаты."""
from __future__ import annotations

import json
import time

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.sqlite import insert

from app.models import (
    CommunityEvent,
    EventOccurrence,
    GameProfile,
    GamingGroup,
    GamingMembership,
    GamingPartyVisit,
    GamingSession,
    PartyListing,
    Tournament,
    TournamentEntry,
    TournamentMatch,
)
from app.services.events import clean_text
from app.services.moderation_v2 import audit, integer, locked

MAX_ROSTER = 25


def key(value: str) -> str:
    return value.casefold()


async def save_profile(db, guild, user, game, rank, role, activity, visible=False):
    game, rank, role, activity = [clean_text(v, n) for v, n in
                                  zip((game, rank, role, activity), (80, 60, 60, 80), strict=True)]
    if type(visible) is not bool:
        raise ValueError("Укажите видимость.")
    values = dict(game=game, rank=rank, role=role, activity=activity,
                  visible=visible, updated_at=int(time.time()))
    async with db.session() as s:
        cmd = insert(GameProfile).values(guild_id=guild, user_id=user, game_key=key(game), **values)
        await s.execute(cmd.on_conflict_do_update(index_elements=["guild_id", "user_id", "game_key"], set_=values))


async def profiles(db, guild, *, game=None, rank=None, role=None, activity=None, user=None, limit=25):
    q = select(GameProfile).where(GameProfile.guild_id == guild)
    q = q.where(GameProfile.visible.is_(True)) if user is None else q.where(GameProfile.user_id == user)
    if game:
        q = q.where(GameProfile.game_key == key(clean_text(game, 80)))
    for v, col, cap in ((rank, GameProfile.rank, 60), (role, GameProfile.role, 60), (activity, GameProfile.activity, 80)):
        if v:
            q = q.where(func.nsq_casefold(col) == key(clean_text(v, cap)))
    async with db.sessions() as s:
        return list((await s.scalars(q.order_by(GameProfile.updated_at.desc(), GameProfile.id).limit(limit))).all())


async def hide_profile(db, guild, user, game):
    async with db.session() as s:
        await locked(s)
        row = await s.scalar(select(GameProfile).where(GameProfile.guild_id == guild,
                            GameProfile.user_id == user, GameProfile.game_key == key(clean_text(game, 80))))
        if row is None:
            raise ValueError("Профиль не найден.")
        row.visible = False


async def group_in(s, guild, group_id, *, active=True):
    row = await s.scalar(select(GamingGroup).where(GamingGroup.id == group_id, GamingGroup.guild_id == guild))
    if row is None or (active and row.archived_at is not None):
        raise ValueError("Состав не найден или архивирован.")
    return row


def captain(group, actor):
    if group.captain_id != actor:
        raise ValueError("Действие доступно капитану.")


async def membership(s, group, user):
    return await s.scalar(select(GamingMembership).where(
        GamingMembership.group_id == group, GamingMembership.user_id == user))


async def roster(s, group):
    return list((await s.scalars(select(GamingMembership.user_id).where(
        GamingMembership.group_id == group, GamingMembership.status == "member")
        .order_by(GamingMembership.joined_at, GamingMembership.id))).all())


async def create_group(db, guild, actor, name, game, kind):
    name, game = clean_text(name, 80), clean_text(game, 80)
    if kind not in ("group", "clan"):
        raise ValueError("Тип: group или clan.")
    now = int(time.time())
    async with db.session() as s:
        await locked(s)
        if await s.scalar(select(GamingGroup.id).where(GamingGroup.guild_id == guild, GamingGroup.name_key == key(name))):
            raise ValueError("Название уже занято.")
        row = GamingGroup(guild_id=guild, name=name, name_key=key(name), game=game,
                          game_key=key(game), kind=kind, captain_id=actor, created_at=now)
        s.add(row)
        await s.flush()
        s.add(GamingMembership(group_id=row.id, user_id=actor, status="member", invited_at=now, joined_at=now))
        return row.id


async def invite(db, guild, group_id, actor, user):
    async with db.session() as s:
        await locked(s)
        row = await group_in(s, guild, group_id)
        captain(row, actor)
        m = await membership(s, group_id, user)
        if m and (m.status == "member" or (m.status == "invited" and m.invited_at + 7*86400 >= int(time.time()))):
            raise ValueError("Участник уже в составе или приглашён.")
        if len(await roster(s, group_id)) >= MAX_ROSTER:
            raise ValueError("Состав заполнен.")
        if m is None:
            m = GamingMembership(group_id=group_id, user_id=user)
            s.add(m)
        m.status, m.invited_at, m.joined_at = "invited", int(time.time()), None


async def accept(db, guild, group_id, actor):
    async with db.session() as s:
        await locked(s)
        await group_in(s, guild, group_id)
        m = await membership(s, group_id, actor)
        if m is None or m.status != "invited" or m.invited_at + 7 * 86400 < int(time.time()):
            raise ValueError("Нет действующего приглашения (7 дней).")
        if len(await roster(s, group_id)) >= MAX_ROSTER:
            raise ValueError("Состав заполнен.")
        m.status, m.joined_at = "member", int(time.time())


async def remove(db, guild, group_id, actor, user):
    async with db.session() as s:
        await locked(s)
        row = await group_in(s, guild, group_id)
        if actor != user:
            captain(row, actor)
        if user == row.captain_id:
            raise ValueError("Сначала передайте капитанство или архивируйте состав.")
        m = await membership(s, group_id, user)
        if m is None or m.status not in ("member", "invited"):
            raise ValueError("Участник не найден.")
        m.status = "left"


async def transfer(db, guild, group_id, actor, user):
    async with db.session() as s:
        await locked(s)
        row = await group_in(s, guild, group_id)
        captain(row, actor)
        if user not in await roster(s, group_id):
            raise ValueError("Новый капитан должен быть участником.")
        row.captain_id = user


async def archive(db, guild, group_id, actor):
    async with db.session() as s:
        await locked(s)
        row = await group_in(s, guild, group_id)
        captain(row, actor)
        # Регистрация не должна исчезнуть после старта турнира.
        pending = await s.scalar(select(TournamentEntry.id).join(Tournament).where(
            TournamentEntry.group_id == group_id, Tournament.status.in_(("registration", "active"))))
        if pending:
            raise ValueError("Состав участвует в незавершённом турнире.")
        row.archived_at = int(time.time())


async def groups(db, guild, *, game=None, user=None, group_id=None):
    q = select(GamingGroup).where(GamingGroup.guild_id == guild)
    if game:
        q = q.where(GamingGroup.game_key == key(clean_text(game, 80)))
    if group_id is not None:
        q = q.where(GamingGroup.id == group_id)
    else:
        q = q.where(GamingGroup.archived_at.is_(None))
    if user is not None:
        q = q.join(GamingMembership).where(GamingMembership.user_id == user,
                                          GamingMembership.status.in_(("member", "invited")))
    async with db.sessions() as s:
        rows = (await s.scalars(q.order_by(GamingGroup.id.desc()).limit(50))).all()
        return [{"id": g.id, "name": g.name, "game": g.game, "kind": g.kind,
                 "captain_id": str(g.captain_id), "archived": g.archived_at is not None,
                 "members": [str(v) for v in await roster(s, g.id)],
                 "my_status": (await membership(s, g.id, user)).status if user is not None else None} for g in rows]


async def group_history(db, guild, group_id):
    async with db.sessions() as s:
        await group_in(s, guild, group_id, active=False)
        rows = (await s.scalars(select(GamingSession).where(GamingSession.group_id == group_id)
                                .order_by(GamingSession.id.desc()).limit(30))).all()
        result = []
        for row in rows:
            item = await s.get(CommunityEvent, row.event_id) if row.event_id else await s.get(PartyListing, row.party_id)
            if item:
                result.append({"kind": row.kind, "id": item.id, "title": item.title if row.event_id else item.game,
                               "status": item.status, "starts_at": item.starts_at or item.created_at})
        return result


async def party_history(db, guild, user):
    async with db.sessions() as s:
        return list((await s.scalars(select(PartyListing).join(GamingPartyVisit).where(
            PartyListing.guild_id == guild, GamingPartyVisit.user_id == user)
            .order_by(PartyListing.id.desc()).limit(25))).all())


async def create_tournament(db, guild, actor, title, game, capacity, team_size):
    title, game = clean_text(title, 100), clean_text(game, 80)
    if type(capacity) is not int or capacity not in (2, 4, 8, 16):
        raise ValueError("Размер сетки: 2, 4, 8 или 16 команд.")
    integer(team_size, 1, MAX_ROSTER)
    async with db.session() as s:
        row = Tournament(guild_id=guild, creator_id=actor, title=title, game=game, game_key=key(game),
                         capacity=capacity, team_size=team_size, status="registration", created_at=int(time.time()))
        s.add(row)
        await s.flush()
        audit(s, guild, actor, "gaming.tournament.created", {"id": row.id}, int(time.time()))
        return row.id


async def tournament_in(s, guild, ident):
    row = await s.scalar(select(Tournament).where(Tournament.id == ident, Tournament.guild_id == guild))
    if row is None:
        raise ValueError("Турнир не найден.")
    return row


async def entries(s, ident):
    return list((await s.scalars(select(TournamentEntry).where(TournamentEntry.tournament_id == ident)
                                .order_by(TournamentEntry.id))).all())


async def register_team(db, guild, ident, group_id, actor):
    async with db.session() as s:
        await locked(s)
        t, g = await tournament_in(s, guild, ident), await group_in(s, guild, group_id)
        captain(g, actor)
        if t.status != "registration" or t.game_key != g.game_key:
            raise ValueError("Регистрация закрыта или игра не совпадает.")
        registered = await entries(s, ident)
        if len(registered) >= t.capacity or any(e.group_id == group_id for e in registered):
            raise ValueError("Сетка заполнена или состав уже зарегистрирован.")
        people = await roster(s, group_id)
        if len(people) != t.team_size:
            raise ValueError("Число участников должно совпадать с размером команды.")
        if set(people).intersection(p for e in registered for p in json.loads(e.roster_json)):
            raise ValueError("Участник уже заявлен за другую команду.")
        s.add(TournamentEntry(tournament_id=ident, group_id=group_id, roster_json=json.dumps(people),
                              registered_at=int(time.time())))


async def withdraw_team(db, guild, ident, group_id, actor):
    async with db.session() as s:
        await locked(s)
        t, g = await tournament_in(s, guild, ident), await group_in(s, guild, group_id)
        captain(g, actor)
        if t.status != "registration":
            raise ValueError("Регистрация закрыта.")
        entry = next((e for e in await entries(s, ident) if e.group_id == group_id), None)
        if entry is None:
            raise ValueError("Состав не зарегистрирован.")
        await s.delete(entry)


async def start_tournament(db, guild, ident, *, actor):
    async with db.session() as s:
        await locked(s)
        t = await tournament_in(s, guild, ident)
        teams = await entries(s, ident)
        if t.status != "registration" or len(teams) != t.capacity:
            raise ValueError("Для запуска регистрация должна быть открыта и сетка заполнена.")
        # Снимок состава на старте: повторно проверяем размер и отсутствие дублей.
        seen = set()
        for seed, e in enumerate(teams, 1):
            await group_in(s, guild, e.group_id)
            people = await roster(s, e.group_id)
            if len(people) != t.team_size or seen.intersection(people):
                raise ValueError("Составы изменились. Исправьте дубли и размер команд до старта.")
            seen.update(people)
            e.roster_json, e.seed = json.dumps(people), seed
        width, round_no = t.capacity // 2, 1
        while width:
            for slot in range(1, width + 1):
                s.add(TournamentMatch(tournament_id=ident, round=round_no, slot=slot,
                                      left_id=teams[2*(slot-1)].group_id if round_no == 1 else None,
                                      right_id=teams[2*(slot-1)+1].group_id if round_no == 1 else None))
            width //= 2
            round_no += 1
        t.status = "active"
        audit(s, guild, actor, "gaming.tournament.started", {"id": ident}, int(time.time()))


async def cancel_tournament(db, guild, ident, *, actor):
    async with db.session() as s:
        await locked(s)
        t = await tournament_in(s, guild, ident)
        if t.status not in ("registration", "active"):
            raise ValueError("Турнир уже завершён.")
        t.status = "cancelled"
        audit(s, guild, actor, "gaming.tournament.cancelled", {"id": ident}, int(time.time()))


async def report(db, guild, ident, match_id, actor, left, right):
    integer(left, 0, 999)
    integer(right, 0, 999)
    if left == right:
        raise ValueError("В матче на выбывание необходим победитель.")
    async with db.session() as s:
        await locked(s)
        t = await tournament_in(s, guild, ident)
        m = await s.scalar(select(TournamentMatch).where(TournamentMatch.id == match_id,
                                                       TournamentMatch.tournament_id == ident))
        if t.status != "active" or m is None or not m.left_id or not m.right_id or m.winner_id:
            raise ValueError("Матч не готов или результат уже сохранён.")
        m.left_score, m.right_score = left, right
        m.winner_id = m.left_id if left > right else m.right_id
        m.reported_by, m.reported_at = actor, int(time.time())
        parent = await s.scalar(select(TournamentMatch).where(TournamentMatch.tournament_id == ident,
                                TournamentMatch.round == m.round + 1, TournamentMatch.slot == (m.slot + 1)//2))
        if parent:
            if m.slot % 2:
                parent.left_id = m.winner_id
            else:
                parent.right_id = m.winner_id
        else:
            t.status, t.champion_id = "finished", m.winner_id
        audit(s, guild, actor, "gaming.match.result", {"tournament": ident, "match": match_id, "left": left, "right": right}, m.reported_at)
        return m.winner_id


async def tournaments(db, guild, ident=None):
    async with db.sessions() as s:
        q = select(Tournament).where(Tournament.guild_id == guild)
        if ident is not None:
            q = q.where(Tournament.id == ident)
        rows = (await s.scalars(q.order_by(Tournament.id.desc()).limit(40))).all()
        results = []
        for t in rows:
            teams = await entries(s, t.id)
            matches = (await s.scalars(select(TournamentMatch).where(TournamentMatch.tournament_id == t.id)
                                       .order_by(TournamentMatch.round, TournamentMatch.slot))).all()
            names = {e.group_id: (await s.get(GamingGroup, e.group_id)).name for e in teams}
            results.append({"id": t.id, "title": t.title, "game": t.game, "status": t.status,
                            "capacity": t.capacity, "team_size": t.team_size, "champion": names.get(t.champion_id),
                            "entries": [{"id": e.group_id, "name": names[e.group_id], "seed": e.seed,
                                         "roster": [str(p) for p in json.loads(e.roster_json)]} for e in teams],
                            "matches": [{"id": m.id, "round": m.round, "slot": m.slot, "left": names.get(m.left_id),
                                         "right": names.get(m.right_id), "left_score": m.left_score,
                                         "right_score": m.right_score, "winner": names.get(m.winner_id)}
                                        for m in matches]})
        return results


async def rankings(db, guild, game=None):
    async with db.sessions() as s:
        q = select(GamingGroup).where(GamingGroup.guild_id == guild, GamingGroup.kind == "clan")
        if game:
            q = q.where(GamingGroup.game_key == key(clean_text(game, 80)))
        groups = (await s.scalars(q)).all()
        matches = (await s.scalars(select(TournamentMatch).join(Tournament).where(
            Tournament.guild_id == guild, Tournament.status != "cancelled", TournamentMatch.winner_id.is_not(None),
            or_(TournamentMatch.left_id.in_([g.id for g in groups]), TournamentMatch.right_id.in_([g.id for g in groups]))))).all()
        data = {g.id: {"id": g.id, "name": g.name, "game": g.game, "wins": 0, "losses": 0, "points": 0} for g in groups}
        for m in matches:
            for team in (m.left_id, m.right_id):
                if team in data:
                    field = "wins" if team == m.winner_id else "losses"
                    data[team][field] += 1
                    if field == "wins":
                        data[team]["points"] += 3
        return sorted(data.values(), key=lambda v: (-v["points"], v["losses"], v["id"]))[:50]


async def create_series(db, *, guild_id, creator_id, starts_at, timezone_name, interval_days, occurrences, **kwargs):
    """Материализуем все даты атомарно, сохраняя местное время (включая переход DST)."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.models import EventOccurrence, EventSeries
    from app.services.events import insert_event, local_to_utc

    integer(interval_days, 1, 30)
    integer(occurrences, 2, 12)
    first = datetime.fromtimestamp(starts_at, ZoneInfo(timezone_name)).replace(tzinfo=None)
    async with db.session() as s:
        await locked(s)
        series = EventSeries(guild_id=guild_id, creator_id=creator_id, title=clean_text(kwargs["title"], 100),
                             interval_days=interval_days, occurrences=occurrences, created_at=int(time.time()))
        s.add(series)
        await s.flush()
        rows = []
        for index in range(occurrences):
            local = first + timedelta(days=index * interval_days)
            start = local_to_utc(local.strftime("%Y-%m-%d %H:%M"), timezone_name)
            row = await insert_event(s, guild_id=guild_id, creator_id=creator_id,
                                     starts_at=start, timezone_name=timezone_name, **kwargs)
            s.add(EventOccurrence(series_id=series.id, event_id=row.id, position=index+1))
            rows.append(row)
        return series.id, rows


async def training(db, guild, group_id, actor, *, title, starts_at, timezone_name, channel_id, duration_minutes):
    from app.services.events import insert_event

    async with db.session() as s:
        await locked(s)
        g = await group_in(s, guild, group_id)
        captain(g, actor)
        row = await insert_event(s, guild_id=guild, creator_id=actor, host_id=actor, channel_id=channel_id,
                                 title=title, description=f"Тренировка состава {g.name} · {g.game}",
                                 timezone_name=timezone_name, starts_at=starts_at,
                                 duration_minutes=duration_minutes, capacity=MAX_ROSTER, waitlist_enabled=False)
        s.add(GamingSession(group_id=group_id, kind="training", event_id=row.id, created_at=int(time.time())))
        return row


async def calendar(db, guild, days=30):
    integer(days, 1, 90)
    now = int(time.time())
    async with db.sessions() as s:
        rows = (await s.scalars(select(CommunityEvent).where(
            CommunityEvent.guild_id == guild, CommunityEvent.status.in_(("scheduled", "live")),
            CommunityEvent.ends_at >= now, CommunityEvent.starts_at <= now + days*86400)
            .order_by(CommunityEvent.starts_at, CommunityEvent.id).limit(100))).all()
        return [{"id": r.id, "title": r.title, "starts_at": r.starts_at, "ends_at": r.ends_at,
                 "status": r.status, "confirmed": r.confirmed_count,
                 "series": await s.scalar(select(EventOccurrence.series_id).where(EventOccurrence.event_id == r.id)),
                 "group": await s.scalar(select(GamingSession.group_id).where(GamingSession.event_id == r.id))}
                for r in rows]
