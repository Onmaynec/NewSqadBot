"""Community & Gaming: concurrency, guild isolation and additive migration."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select

from app.config import GUILD_ID as G
from app.core.database import Database, migrate
from app.models import CommunityEvent, EventOccurrence, EventReminder, EventSeries, GamingPartyVisit
from app.modules.gaming import Gaming
from app.modules.party_finder import PartyFinder
from app.ops.backup import restore, snapshot, verify
from app.services import events, gaming, party_finder
from tests.test_v24_workspace import client_for, login


@pytest.fixture
async def db(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'gaming.db'}"
    migrate(url)
    instance = Database(url)
    try:
        yield instance
    finally:
        await instance.close()


@pytest.mark.asyncio
async def test_profiles_explicit_opt_in_and_literal_casefold(db):
    await gaming.save_profile(db, G, 1, "Игра", "Алмаз", "ТАНК", "Вечер", True)
    await gaming.save_profile(db, G, 2, "игра", "Алмаз", "танк", "вечер")
    await gaming.save_profile(db, G+1, 3, "Игра", "Алмаз", "танк", "вечер", True)
    await gaming.save_profile(db, G, 4, "Игра", "Алмаз", "танк", "Утро", True)
    found = await gaming.profiles(db, G, game="ИГРА", rank="алмаз", role="танк", activity="ВЕЧЕР")
    assert [r.user_id for r in found] == [1]
    assert not await gaming.profiles(db, G, rank="%")
    assert len(await gaming.profiles(db, G, user=2)) == 1
    await gaming.hide_profile(db, G, 1, "Игра")
    assert not await gaming.profiles(db, G, activity="вечер")
    await gaming.save_profile(db, G, 1, "игра", "Золото", "ТАНК", "Вечер", True)
    assert len(await gaming.profiles(db, G, user=1)) == 1


@pytest.mark.asyncio
async def test_groups_consent_capacity_and_captain_transfer(db):
    g = await gaming.create_group(db, G, 1, "Команда", "Игра", "clan")
    with pytest.raises(ValueError):
        await gaming.create_group(db, G, 2, "КОМАНДА", "Игра", "group")
    with pytest.raises(ValueError):
        await gaming.invite(db, G, g, 2, 3)
    with pytest.raises(ValueError):
        await gaming.accept(db, G, g, 3)
    for uid in range(2, 28):
        await gaming.invite(db, G, g, 1, uid)
    results = await asyncio.gather(*(gaming.accept(db, G, g, uid) for uid in range(2, 28)),
                                   return_exceptions=True)
    assert sum(isinstance(x, ValueError) for x in results) == 2
    rows = await gaming.groups(db, G, group_id=g)
    assert len(rows[0]["members"]) == 25
    with pytest.raises(ValueError):
        await gaming.remove(db, G, g, 1, 1)
    new_captain = int(rows[0]["members"][1])
    await gaming.transfer(db, G, g, 1, new_captain)
    await gaming.remove(db, G, g, 1, 1)
    with pytest.raises(ValueError):
        await gaming.archive(db, G+1, g, new_captain)
    with pytest.raises(ValueError):
        await gaming.archive(db, G, g, 1)
    await gaming.archive(db, G, g, new_captain)
    assert (await gaming.groups(db, G, group_id=g))[0]["archived"]
    assert not await gaming.groups(db, G)


@pytest.mark.asyncio
async def test_training_and_party_history(db):
    g = await gaming.create_group(db, G, 1, "Состав", "Игра", "group")
    await gaming.invite(db, G, g, 1, 2)
    await gaming.accept(db, G, g, 2)
    start = int(time.time())+3600
    training = await gaming.training(db, G, g, 1, title="Тренировка", starts_at=start,
                                     timezone_name="UTC", channel_id=456, duration_minutes=60)
    with pytest.raises(ValueError):
        await events.register(db, G, training.id, 3)
    assert await events.register(db, G, training.id, 2) == "registered"
    with pytest.raises(ValueError):
        await gaming.training(db, G, g, 2, title="Чужая", starts_at=start,
                              timezone_name="UTC", channel_id=456, duration_minutes=60)
    with pytest.raises(ValueError):
        await party_finder.create(db, guild_id=G, owner_id=2, game="Игра", description="Сессия",
                                  capacity=3, expires_at=start, group_id=g)
    p = await party_finder.create(db, guild_id=G, owner_id=1, game="Игра", description="Сессия",
                                  capacity=3, expires_at=start, group_id=g, voice_requested=True)
    assert p.voice_requested
    await party_finder.join(db, G, p.id, 2)
    await party_finder.leave(db, G, p.id, 2)
    await party_finder.join(db, G, p.id, 2)
    await party_finder.close(db, G, p.id, 1)
    assert [r.id for r in await gaming.party_history(db, G, 2)] == [p.id]
    assert {r["kind"] for r in await gaming.group_history(db, G, g)} == {"play", "training"}
    with pytest.raises(ValueError):
        await gaming.group_history(db, G+1, g)
    rows = await gaming.calendar(db, G, 7)
    assert rows[0]["group"] == g
    assert not await gaming.calendar(db, G+1)


@pytest.mark.asyncio
async def test_series_atomic_and_local_time(db):
    start = (int(time.time()) // 60 + 120) * 60
    common = dict(guild_id=G, creator_id=1, host_id=1, channel_id=22, title="Серия",
                  description="Описание", starts_at=start, timezone_name="Europe/Amsterdam",
                  interval_days=7, occurrences=4, reward_xp=10, reward_coins=5)
    ident, rows = await gaming.create_series(db, **common)
    assert len(rows) == 4
    locals_ = [datetime.fromtimestamp(r.starts_at, ZoneInfo("Europe/Amsterdam")) for r in rows]
    assert all((d.hour, d.minute) == (locals_[0].hour, locals_[0].minute) for d in locals_)
    assert all(r.reward_xp == 10 and r.reward_coins == 5 for r in rows)
    with pytest.raises(ValueError):
        await gaming.create_series(db, **{**common, "interval_days": 30, "occurrences": 12})
    async with db.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(EventSeries)) == 1
        assert await s.scalar(select(func.count()).select_from(EventOccurrence)) == 4
        assert await s.scalar(select(func.count()).select_from(CommunityEvent)) == 4
        assert await s.scalar(select(func.count()).select_from(EventReminder)) == 8
    assert {r["series"] for r in await gaming.calendar(db, G, 90)} == {ident}


@pytest.mark.asyncio
async def test_tournament_atomic_results_and_roster_snapshot(db):
    teams = [await gaming.create_group(db, G, uid, f"Клан {uid}", "Игра", "clan") for uid in range(1,6)]
    tid = await gaming.create_tournament(db, G, 90, "Кубок", "ИГРА", 4, 1)
    with pytest.raises(ValueError):
        await gaming.start_tournament(db, G, tid, actor=90)
    with pytest.raises(ValueError):
        await gaming.register_team(db, G+1, tid, teams[0], 1)
    results = await asyncio.gather(*(gaming.register_team(db, G, tid, g, uid)
                   for uid,g in enumerate(teams,1)), return_exceptions=True)
    assert sum(isinstance(x, ValueError) for x in results) == 1
    await gaming.start_tournament(db, G, tid, actor=90)
    t = (await gaming.tournaments(db, G, tid))[0]
    assert t["status"] == "active" and len(t["entries"]) == 4 and len(t["matches"]) == 3
    one, two, final = t["matches"]
    with pytest.raises(ValueError):
        await gaming.report(db, G, tid, final["id"], 90, 1, 0)
    with pytest.raises(ValueError):
        await gaming.report(db, G, tid, one["id"], 90, 1, 1)
    results = await asyncio.gather(*(gaming.report(db, G, tid, one["id"], 90, 2, 1)
                                     for _ in range(4)), return_exceptions=True)
    assert sum(isinstance(x, int) for x in results) == 1
    await gaming.report(db, G, tid, two["id"], 90, 0, 2)
    await gaming.report(db, G, tid, final["id"], 90, 3, 2)
    t = (await gaming.tournaments(db, G, tid))[0]
    assert t["status"] == "finished" and t["champion"] == one["left"]
    rank = await gaming.rankings(db, G, "игра")
    assert rank[0]["name"] == t["champion"] and rank[0]["points"] == 6
    assert sum(r["wins"] for r in rank) == 3
    assert not await gaming.tournaments(db, G+1)
    assert not await gaming.rankings(db, G+1)


@pytest.mark.asyncio
async def test_revalidate_teams_at_start(db):
    one = await gaming.create_group(db, G, 1, "A", "Game", "clan")
    two = await gaming.create_group(db, G, 2, "B", "Game", "clan")
    t = await gaming.create_tournament(db, G, 9, "Cup", "Game", 2, 1)
    await gaming.register_team(db, G, t, one, 1)
    await gaming.register_team(db, G, t, two, 2)
    with pytest.raises(ValueError):
        await gaming.archive(db, G, one, 1)
    await gaming.invite(db, G, one, 1, 2)
    await gaming.accept(db, G, one, 2)
    with pytest.raises(ValueError):
        await gaming.start_tournament(db, G, t, actor=9)
    assert not (await gaming.tournaments(db, G, t))[0]["matches"]
    await gaming.remove(db, G, one, 1, 2)
    await gaming.start_tournament(db, G, t, actor=9)
    await gaming.invite(db, G, one, 1, 3)
    await gaming.accept(db, G, one, 3)
    assert (await gaming.tournaments(db, G, t))[0]["entries"][0]["roster"] == ["1"]
    await gaming.cancel_tournament(db, G, t, actor=9)
    await gaming.archive(db, G, one, 1)


@pytest.mark.asyncio
async def test_owner_api_and_csrf(db):
    client = await client_for(db)
    try:
        assert (await client.get("/api/gaming/overview")).status in (401,403)
        headers = await login(client)
        body = {"title":"QA", "game":"CS2", "capacity":2, "team_size":1}
        assert (await client.post("/api/gaming/tournaments",json=body)).status in (401,403)
        assert (await client.post("/api/gaming/tournaments",json={**body, "title":1},headers=headers)).status == 400
        response = await client.post("/api/gaming/tournaments",json=body,headers=headers)
        assert response.status == 200
        ident = (await response.json())["id"]
        assert (await client.post(f"/api/gaming/tournaments/{ident}",json={"action":"start"},headers=headers)).status == 400
        assert (await client.get("/api/gaming/tournaments")).status == 200
        assert (await client.get("/api/gaming/overview")).status == 200
        assert (await client.post(f"/api/gaming/tournaments/{ident}",json={"action":"cancel"},headers=headers)).status == 200
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_upgrade_backfill_backup_and_restore(tmp_path):
    path = tmp_path/"old.db"
    url = f"sqlite+aiosqlite:///{path}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url.replace("sqlite+aiosqlite", "sqlite"))
    command.upgrade(cfg,"0021_moderation_automation")
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO party_listings(id,guild_id,owner_id,game,description,capacity,member_count,status,
          expires_at,voice_requested,created_at,updated_at) VALUES (1,?,1,'CS2','Old',5,1,'closed',100,0,1,2)""",(G,))
        conn.execute("INSERT INTO party_members(party_id,user_id,joined_at) VALUES (1,1,1)")
    before = snapshot(path, tmp_path/"before.db")
    migrate(url)
    db = Database(url)
    try:
        assert len(await gaming.party_history(db, G, 1)) == 1
        async with db.sessions() as s:
            assert await s.scalar(select(func.count()).select_from(GamingPartyVisit)) == 1
        await gaming.create_group(db, G, 1, "Old group", "CS2", "group")
    finally:
        await db.close()
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0022_community_gaming"
    after = snapshot(path, tmp_path/"after.db")
    verify(after)
    rolled_back = tmp_path/"rollback.db"
    restore(before, rolled_back)
    with sqlite3.connect(rolled_back) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0021_moderation_automation"
        assert conn.execute("SELECT game FROM party_listings").fetchone()[0] == "CS2"
    restored = tmp_path/"restored.db"
    restore(after, restored)
    with sqlite3.connect(restored) as conn:
        assert conn.execute("SELECT name FROM gaming_groups").fetchone()[0] == "Old group"
        assert conn.execute("SELECT COUNT(*) FROM gaming_party_visits").fetchone()[0] == 1


def test_discord_command_catalog():
    assert {"profile","hide","match","history","create"} <= {c.name for c in PartyFinder.party.commands}
    assert {"training","play","invite","ranking","history"} <= {c.name for c in Gaming.squad.commands}
    assert {"create","join","start","result","bracket","cancel"} <= {c.name for c in Gaming.tournament.commands}
