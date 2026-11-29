"""Moderation & Automation: no Discord token or external side effects."""
from __future__ import annotations

import asyncio
import datetime as dt
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import func, select

from app.config import GUILD_ID
from app.core.database import Database, migrate
from app.core.scheduler import Scheduler
from app.models import (
    Application,
    AutomationRun,
    ModerationCase,
    StaffTask,
    WebNotice,
)
from app.modules.moderation import Moderation
from app.ops.backup import restore, snapshot, verify
from app.services import automation, tickets
from app.services import moderation_v2 as mod
from tests.test_v24_workspace import client_for, login


@pytest.fixture
async def db(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'moderation.db'}"
    migrate(url)
    database = Database(url)
    try:
        yield database
    finally:
        await database.close()


async def case(db, user=711, guild=GUILD_ID, *, kind="warn", status="active", expires=None):
    async with db.session() as session:
        row = ModerationCase(guild_id=guild, user_id=user, moderator_id=61, kind=kind,
                             reason="Нарушение правил", status=status, created_at=100, expires_at=expires)
        session.add(row)
        await session.flush()
        return row.id


async def application(db, user=711, guild=GUILD_ID, status="pending"):
    async with db.session() as session:
        row = Application(guild_id=guild, user_id=user, username="member", name="Имя",
                          gender="male", age=21, inviter="Друг", status=status, created_at=100)
        session.add(row)
        await session.flush()
        return row.id


def cfg(trigger="application.new", condition=None, action=None, limit=1, interval=0):
    return {"trigger": trigger, "condition": condition or {"field": "any", "value": ""},
            "action": action or {"kind": "task", "assignee": "61", "title": "Проверить запись", "due_minutes": 60},
            "hourly_limit": limit, "interval_minutes": interval}


async def count(db, model):
    async with db.sessions() as session:
        return await session.scalar(select(func.count()).select_from(model))


@pytest.mark.asyncio
async def test_violation_links_points_expiry_and_void(db):
    one, two, foreign = await case(db), await case(db), await case(db, guild=GUILD_ID+1)
    other = await case(db, user=999)
    payload = {"title": "Повторное нарушение", "details": "Подтверждено модератором", "points": 6, "case_ids": [one]}
    item = await mod.create_violation(db, GUILD_ID, 61, 711, payload, now=1000)
    await mod.link_case(db, GUILD_ID, 61, item["id"], two)
    assert (await mod.case_violation(db, GUILD_ID, two))["case_ids"] == [one, two]
    for ident in [foreign, other, one]:
        with pytest.raises(ValueError):
            await mod.link_case(db, GUILD_ID, 61, item["id"], ident)
    with pytest.raises(ValueError):
        await mod.create_violation(db, GUILD_ID, 61, 711, payload, now=1001)
    assert (await mod.score(db, GUILD_ID, 711, now=1001))["recommended"]["kind"] == "mute"
    assert (await mod.score(db, GUILD_ID, 711, now=1000+91*86400))["points"] == 0
    assert (await mod.score(db, GUILD_ID+1, 711, now=1001))["points"] == 0
    await mod.void_violation(db, GUILD_ID, 61, item["id"], "Проверка отменила выводы")
    assert (await mod.score(db, GUILD_ID, 711, now=1001))["points"] == 0
    assert len((await mod.violation_list(db, GUILD_ID, 711))["items"]) == 1


@pytest.mark.asyncio
async def test_appeal_identity_history_and_concurrent_decision(db):
    ident = await case(db)
    with pytest.raises(ValueError):
        await mod.submit_appeal(db, GUILD_ID, 999, ident, "Чужое обращение")
    appeal = await mod.submit_appeal(db, GUILD_ID, 711, ident, "Пожалуйста, пересмотрите дело.")
    assert await count(db, WebNotice) == 1
    with pytest.raises(ValueError):
        await mod.submit_appeal(db, GUILD_ID, 711, ident, "Дублирую обращение")
    with pytest.raises(ValueError):
        await mod.appeal_detail(db, GUILD_ID, appeal["id"], user=999)
    await mod.review_appeal(db, GUILD_ID, 61, appeal["id"], "in_review", "Проверяем доказательства")
    results = await asyncio.gather(
        mod.review_appeal(db, GUILD_ID, 61, appeal["id"], "accepted", "Решение принято"),
        mod.review_appeal(db, GUILD_ID, 62, appeal["id"], "rejected", "Решение принято"),
        return_exceptions=True)
    assert sum(isinstance(x, ValueError) for x in results) == 1
    result = await mod.appeal_detail(db, GUILD_ID, appeal["id"], user=711)
    assert len(result["history"]) == 3
    async with db.sessions() as session:
        assert (await session.get(ModerationCase, ident)).status == "active"


@pytest.mark.asyncio
async def test_automation_cursor_atomic_execution_limit_disable_and_restart(db):
    old = await application(db)
    rule = await automation.save_rule(db, GUILD_ID, 61, "Новые заявки", cfg(), now=1000)
    assert not rule["enabled"]
    assert (await automation.preview(db, GUILD_ID, cfg(), old))["matched"]
    assert await count(db, StaffTask) == await count(db, AutomationRun) == 0
    await automation.toggle(db, GUILD_ID, 61, rule["id"], True, now=1000)
    ident = await application(db, 712)
    await application(db, 713)
    await application(db, 714, GUILD_ID+1)
    results = await asyncio.gather(*(automation.run_rule(db, GUILD_ID, rule["id"], now=1100) for _ in range(3)))
    assert sum(results) == 1
    assert await count(db, StaffTask) == 1
    history = (await automation.history(db, GUILD_ID, rule["id"]))["items"]
    assert {x["status"] for x in history} == {"done", "limited"}
    assert any(x["event_key"] == f"application.new:{ident}" for x in history)
    assert await automation.run_rule(db, GUILD_ID, rule["id"], now=5000) == 0
    await automation.toggle(db, GUILD_ID, 61, rule["id"], False, now=5001)
    await application(db, 715)
    assert await automation.run_rule(db, GUILD_ID, rule["id"], now=5100) == 0
    await automation.toggle(db, GUILD_ID, 61, rule["id"], True, now=5200)
    await application(db, 716)
    # Fresh instance recovers durable cursor, without replaying disabled period.
    worker = automation.AutomationWorker(db, GUILD_ID)
    await worker.tick(now=5300)
    assert await count(db, StaffTask) == 2
    with pytest.raises(ValueError):
        await automation.history(db, GUILD_ID+1, rule["id"])


@pytest.mark.asyncio
async def test_schedule_coalescence_and_condition_priority(db):
    schedule = cfg("schedule", action={"kind": "notice"}, interval=5, limit=2)
    rule = await automation.save_rule(db, GUILD_ID, 61, "Напоминание", schedule, now=1000)
    await automation.toggle(db, GUILD_ID, 61, rule["id"], True, now=1000)
    assert await automation.run_rule(db, GUILD_ID, rule["id"], now=1299) == 0
    assert await automation.run_rule(db, GUILD_ID, rule["id"], now=5000) == 1
    assert await automation.run_rule(db, GUILD_ID, rule["id"], now=5000) == 0
    assert await count(db, WebNotice) == 1

    await tickets.seed_categories(db, GUILD_ID)
    category = (await tickets.categories(db, GUILD_ID))[0]
    setting = cfg("ticket.new", {"field": "status", "value": "open"},
                  {"kind": "ticket_priority", "priority": "urgent"})
    priority = await automation.save_rule(db, GUILD_ID, 61, "Приоритет", setting, now=5000)
    await automation.toggle(db, GUILD_ID, 61, priority["id"], True, now=5000)
    ticket = await tickets.reserve(db, GUILD_ID, 711, category.id, "Поддержка", "Проблема", support_role_id=61)
    await tickets.created(db, GUILD_ID, ticket.id, 888)
    assert (await automation.preview(db, GUILD_ID, setting, ticket.id))["matched"]
    assert await automation.run_rule(db, GUILD_ID, priority["id"], now=5001) == 1
    assert not (await automation.preview(db, GUILD_ID, setting, ticket.id))["matched"]
    for bad in [cfg("schedule", interval=1), cfg(action={"kind": "ban"}),
                cfg("ticket.new", action={"kind": "ticket_priority", "priority": "low"}),
                cfg("schedule", {"field": "status", "value": "open"}, interval=5)]:
        with pytest.raises(ValueError):
            automation.validate(bad)


@pytest.mark.asyncio
async def test_timeout_expiry_preserves_newer_discord_punishment(db):
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    expired = await case(db, user=711, kind="mute", expires=now-30)
    superseded = await case(db, user=712, kind="mute", expires=now-30)
    permanent = await case(db, user=713, kind="ban")
    current = {711: SimpleNamespace(timed_out_until=None),
               712: SimpleNamespace(timed_out_until=dt.datetime.now(dt.timezone.utc)+dt.timedelta(hours=1))}
    guild = SimpleNamespace(id=GUILD_ID, fetch_member=AsyncMock(side_effect=lambda uid: current[uid]),
                            fetch_ban=AsyncMock(), unban=AsyncMock())
    bot = SimpleNamespace(database=db, config=SimpleNamespace(guild_id=GUILD_ID),
                          scheduler=Scheduler(db), get_guild=lambda gid: guild)
    cog = Moderation(bot)
    await cog.reconcile_timeouts()
    assert (await cog.get_case(expired)).status == "expired"
    assert (await cog.get_case(superseded)).status == "superseded"
    await cog._expire_ban({"case_id": permanent})
    guild.fetch_ban.assert_not_awaited()
    guild.unban.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_api_csrf_and_dry_run(db):
    ident = await case(db)
    async with await client_for(db) as client:
        assert (await client.get("/api/automation/rules")).status == 401
        headers = await login(client)
        body = {"title": "Задача по делу", "config": cfg("moderation.new")}
        assert (await client.post("/api/automation/rules", json=body, headers={"Origin": headers["Origin"]})).status == 403
        response = await client.post("/api/automation/rules", json=body, headers=headers)
        assert response.status == 200, await response.text()
        saved = (await response.json())["item"]
        assert not saved["enabled"]
        response = await client.post("/api/automation/preview", json={"config": body["config"], "source_id": ident}, headers=headers)
        assert (await response.json())["dry_run"]
        assert await count(db, StaffTask) == 0
        response = await client.post("/api/moderation-v2/violations", json={
            "user_id":"711","title":"Нарушение","details":"Обоснование","points":3,"case_ids":[ident]}, headers=headers)
        assert response.status == 200, await response.text()
        detail = await (await client.get(f"/api/portal/moderation/{ident}")).json()
        assert detail["violation"]["points"] == 3 and detail["score"]["points"] == 3
        assert (await client.post("/api/moderation-v2/policy", json={"window_days": 0}, headers=headers)).status == 400
        response = await client.post("/api/moderation-v2/appeals", json={"case_id": ident, "reason":"Прошу пересмотреть дело."}, headers=headers)
        assert response.status == 200
        appeal = (await response.json())["item"]
        response = await client.post(f"/api/moderation-v2/appeals/{appeal['id']}", json={"status":"accepted","note":"Рассмотрено"}, headers=headers)
        assert response.status == 200


def test_v25_upgrade_preserves_workspace_and_cases(tmp_path):
    file = tmp_path / "old.db"
    url = f"sqlite+aiosqlite:///{file}"
    config = AlembicConfig(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("sqlite+aiosqlite","sqlite",1))
    command.upgrade(config, "0020_workspace")
    with sqlite3.connect(file) as conn:
        conn.execute("INSERT INTO workspace_views(guild_id, operator_id, title, filters_json, updated_at) VALUES(1,61,'Вид','{}',1)")
        conn.execute("INSERT INTO moderation_cases(guild_id,user_id,moderator_id,kind,reason,status,created_at) "
                     "VALUES(1,711,61,'warn','Старое дело','active',1)")
    backup = snapshot(file,tmp_path/"before.db")
    migrate(url)
    migrate(url)
    verify(file)
    with sqlite3.connect(file) as conn:
        assert conn.execute("SELECT title FROM workspace_views").fetchone() == ("Вид",)
        assert conn.execute("SELECT reason FROM moderation_cases").fetchone() == ("Старое дело",)
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0021_moderation_automation",)
    old = restore(backup,tmp_path/"restored.db")
    verify(old)
    with sqlite3.connect(old) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0020_workspace",)


@pytest.mark.asyncio
async def test_failed_automation_has_bounded_retries_and_rollback(db, monkeypatch):
    rule = await automation.save_rule(db, GUILD_ID, 61, "Ошибочный сценарий", cfg(), now=1000)
    await automation.toggle(db, GUILD_ID, 61, rule["id"], True, now=1000)
    await application(db)

    async def broken(*args):
        raise RuntimeError("simulated SQLite action failure")

    monkeypatch.setattr(automation, "perform", broken)
    worker = automation.AutomationWorker(db, GUILD_ID)
    for now in (1001, 1010, 1031, 1091, 2000):
        await worker.tick(now=now)
    current = (await automation.list_rules(db, GUILD_ID))[0]
    assert not current["enabled"] and current["failures"] == 3
    runs = (await automation.history(db, GUILD_ID, rule["id"]))["items"]
    assert len(runs) == 3 and all(x["status"] == "failed" for x in runs)
    assert await count(db, StaffTask) == 0
