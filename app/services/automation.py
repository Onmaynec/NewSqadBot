"""Конструктор сценариев без произвольного кода и внешних побочных эффектов.

Новые записи читаются по сохранённому ID, расписания объединяют пропущенные
интервалы. Действие, квитанция и курсор фиксируются одной SQLite-транзакцией.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from uuid import uuid4

from sqlalchemy import delete, func, select

from app.models import (
    Application,
    AutomationRule,
    AutomationRun,
    ModerationCase,
    StaffTask,
    StoreOrder,
    Ticket,
    WebNotice,
)
from app.services.moderation_v2 import audit, integer, locked, string

log = logging.getLogger(__name__)
SOURCES = {"application.new": Application, "ticket.new": Ticket,
           "order.new": StoreOrder, "moderation.new": ModerationCase}
STATUSES = {
    "application.new": ("pending", "in_review", "needs_info", "approved", "rejected", "action_failed", "approving", "rejecting"),
    "ticket.new": ("creating", "open", "closing", "closed"),
    "order.new": ("awaiting_payment", "payment_reported", "processing", "completed", "cancelled"),
    "moderation.new": ("pending", "active", "completed", "failed", "expired", "revoked", "removed", "superseded", "external_active"),
}
PRIORITIES = ("low", "normal", "high", "urgent")
RETENTION = 30 * 86400


def identifier(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 19:
        raise ValueError("Некорректный Discord ID.")
    return integer(int(value), 1, 2**63-1)


def validate(data):
    if not isinstance(data, dict) or set(data) != {"trigger", "condition", "action", "hourly_limit", "interval_minutes"}:
        raise ValueError("Некорректная конфигурация сценария.")
    trigger = data["trigger"]
    if not isinstance(trigger, str) or trigger not in (*SOURCES, "schedule"):
        raise ValueError("Неизвестное событие.")
    interval = integer(data["interval_minutes"], 5, 10080) if trigger == "schedule" else 0
    condition = data["condition"]
    if not isinstance(condition, dict) or set(condition) != {"field", "value"}:
        raise ValueError("Некорректное условие.")
    field, value = condition["field"], condition["value"]
    if field == "any" and value == "":
        pass
    elif field == "status" and value in STATUSES.get(trigger, ()):
        pass
    elif field == "kind" and trigger == "moderation.new" and value in ("warn", "mute", "ban", "kick"):
        pass
    elif field == "priority" and trigger == "ticket.new" and value in PRIORITIES:
        pass
    else:
        raise ValueError("Условие не поддерживается этим событием.")
    action = data["action"]
    if not isinstance(action, dict):
        raise ValueError("Некорректное действие.")
    if action.get("kind") == "task" and set(action) == {"kind", "assignee", "title", "due_minutes"}:
        action = {"kind": "task", "assignee": str(identifier(action["assignee"])),
                  "title": string(action["title"], 3, 100),
                  "due_minutes": integer(action["due_minutes"], 0, 10080)}
    elif action.get("kind") == "notice" and set(action) == {"kind"}:
        pass
    elif action.get("kind") == "ticket_priority" and set(action) == {"kind", "priority"} and (
            trigger == "ticket.new" and action["priority"] in ("high", "urgent")):
        pass
    else:
        raise ValueError("Действие недоступно для этого события.")
    return {"trigger": trigger, "condition": condition, "action": action,
            "interval_minutes": interval, "hourly_limit": integer(data["hourly_limit"], 1, 20)}


def public(row):
    return {"id": row.id, "title": row.title, "enabled": bool(row.enabled), "config": json.loads(row.config_json),
            "next_at": row.next_at, "failures": row.failures, "retry_at": row.retry_at,
            "created_at": row.created_at, "updated_at": row.updated_at}


async def source_max(session, guild, cfg):
    model = SOURCES.get(cfg["trigger"])
    if model is None:
        return 0
    return await session.scalar(select(func.coalesce(func.max(model.id), 0)).where(model.guild_id == guild))


async def list_rules(db, guild):
    async with db.sessions() as session:
        rows = (await session.scalars(select(AutomationRule).where(
            AutomationRule.guild_id == guild).order_by(AutomationRule.id.desc()))).all()
    return [public(row) for row in rows]


async def save_rule(db, guild, actor, title, config, *, ident=None, now=None):
    title, cfg = string(title, 3, 100), validate(config)
    now = int(time.time()) if now is None else now
    async with db.session() as session:
        await locked(session)
        if ident is None:
            count = await session.scalar(select(func.count()).select_from(AutomationRule).where(AutomationRule.guild_id == guild))
            if count >= 50:
                raise ValueError("Максимум 50 сценариев.")
            row = AutomationRule(guild_id=guild, actor_id=actor, title=title, config_json=json.dumps(cfg),
                                 enabled=0, cursor=0, next_at=0, created_at=now, updated_at=now)
            session.add(row)
            await session.flush()
        else:
            row = await session.get(AutomationRule, ident)
            if not row or row.guild_id != guild:
                raise ValueError("Сценарий не найден.")
            if row.enabled:
                raise ValueError("Сначала выключите сценарий перед редактированием.")
            row.title, row.actor_id, row.config_json, row.updated_at = title, actor, json.dumps(cfg), now
        audit(session, guild, actor, "automation.saved", {"id": row.id}, now)
        return public(row)


async def toggle(db, guild, actor, ident, enabled, *, now=None):
    if type(enabled) is not bool:
        raise ValueError("Требуется логическое значение.")
    now = int(time.time()) if now is None else now
    async with db.session() as session:
        await locked(session)
        row = await session.get(AutomationRule, ident)
        if not row or row.guild_id != guild:
            raise ValueError("Сценарий не найден.")
        if bool(row.enabled) != enabled:
            if enabled:
                cfg = validate(json.loads(row.config_json))
                row.cursor = await source_max(session, guild, cfg)
                row.next_at = now + cfg["interval_minutes"] * 60 if cfg["trigger"] == "schedule" else 0
            row.enabled, row.updated_at = int(enabled), now
            row.failures, row.retry_at = 0, 0
            audit(session, guild, actor, "automation.enabled" if enabled else "automation.disabled", {"id": ident}, now)
        return public(row)


def evaluate(cfg, source):
    condition = cfg["condition"]
    matched = condition["field"] == "any" or (
        source is not None and getattr(source, condition["field"], None) == condition["value"])
    if not matched:
        return False, "Условие не выполнено."
    action = cfg["action"]["kind"]
    if action == "ticket_priority" and (
            source is None or source.status != "open" or
            PRIORITIES.index(source.priority) >= PRIORITIES.index(cfg["action"]["priority"])):
        return False, "Тикет закрыт или уже имеет такой/более высокий приоритет."
    return True, {"task": "Будет создана задача сотрудника.", "notice": "Будет создано уведомление владельца.",
                  "ticket_priority": "Будет повышен приоритет тикета."}[action]


async def preview(db, guild, config, source_id=None):
    cfg = validate(config)
    model = SOURCES.get(cfg["trigger"])
    async with db.sessions() as session:
        source = None
        if model is not None:
            source_id = integer(source_id, 1, 2**31-1)
            source = await session.get(model, source_id)
            if not source or source.guild_id != guild:
                raise ValueError("Запись выбранного типа не найдена.")
        elif source_id is not None:
            raise ValueError("Для расписания номер записи не требуется.")
        matched, detail = evaluate(cfg, source)
    return {"matched": matched, "detail": detail, "dry_run": True}


async def history(db, guild, ident, *, before=2**63-1):
    async with db.sessions() as session:
        rule = await session.get(AutomationRule, ident)
        if not rule or rule.guild_id != guild:
            raise ValueError("Сценарий не найден.")
        rows = (await session.scalars(select(AutomationRun).where(
            AutomationRun.rule_id == ident, AutomationRun.id < before).order_by(AutomationRun.id.desc()).limit(51))).all()
    return {"items": [{"id": x.id, "event_key": x.event_key, "status": x.status,
                      "detail": x.detail, "created_at": x.created_at} for x in rows[:50]],
            "next": rows[49].id if len(rows) > 50 else None}


async def perform(session, row, cfg, source, key, now, remaining):
    found = await session.scalar(select(AutomationRun.id).where(
        AutomationRun.rule_id == row.id, AutomationRun.event_key == key))
    if found is not None:
        return 0
    matched, detail = evaluate(cfg, source)
    status = "skipped" if not matched else "limited" if remaining <= 0 else "done"
    if status == "limited":
        detail = "Часовой лимит исчерпан; событие пропущено."
    run = AutomationRun(rule_id=row.id, event_key=key, status=status, detail=detail, created_at=now)
    session.add(run)
    await session.flush()
    if status != "done":
        return 0
    action = cfg["action"]
    if action["kind"] == "task":
        session.add(StaffTask(guild_id=row.guild_id, assigned_to=int(action["assignee"]), created_by=row.actor_id,
                              title=action["title"], description=f"Сценарий #{row.id} · {key}", status="open",
                              due_at=now + action["due_minutes"] * 60 if action["due_minutes"] else None,
                              created_at=now, updated_at=now))
    elif action["kind"] == "notice":
        session.add(WebNotice(guild_id=row.guild_id, dedupe_key=f"automation:{run.id}", kind="automation",
                              minimum_role="owner", recipient_id=None, object_id=run.id, created_at=now))
    else:
        source.priority = action["priority"]
        source.updated_at = now
    audit(session, row.guild_id, row.actor_id, "automation.executed",
          {"rule_id": row.id, "run_id": run.id, "event": key, "action": action["kind"]}, now)
    return 1


async def run_rule(db, guild, ident, *, now=None):
    now = int(time.time()) if now is None else now
    async with db.session() as session:
        await locked(session)
        row = await session.get(AutomationRule, ident)
        if not row or row.guild_id != guild or not row.enabled or row.retry_at > now:
            return 0
        cfg = validate(json.loads(row.config_json))
        used = await session.scalar(select(func.count()).select_from(AutomationRun).where(
            AutomationRun.rule_id == ident, AutomationRun.status == "done", AutomationRun.created_at > now - 3600))
        remaining = cfg["hourly_limit"] - used
        model = SOURCES.get(cfg["trigger"])
        done = 0
        if model:
            sources = (await session.scalars(select(model).where(model.guild_id == guild, model.id > row.cursor)
                                              .order_by(model.id).limit(20))).all()
            for source in sources:
                done += await perform(session, row, cfg, source, f"{cfg['trigger']}:{source.id}", now, remaining-done)
                row.cursor = source.id
        elif row.next_at <= now:
            done += await perform(session, row, cfg, None, f"schedule:{row.next_at}", now, remaining)
            row.next_at = now + cfg["interval_minutes"] * 60
        row.failures, row.retry_at = 0, 0
        return done


async def record_failure(db, guild, ident, *, now):
    # Separate transaction only after action/cursor/receipt transaction rolled back.
    async with db.session() as session:
        await locked(session)
        row = await session.get(AutomationRule, ident)
        if not row or row.guild_id != guild or not row.enabled or row.retry_at > now:
            return
        row.failures += 1
        row.retry_at = now + 30 * 2 ** (row.failures - 1)
        if row.failures >= 3:
            row.enabled = 0
            row.updated_at = now
        message = ("Три неудачных попытки; сценарий выключен." if not row.enabled else
                   "Транзакция отменена. Повтор с задержкой.")
        session.add(AutomationRun(rule_id=ident, event_key="failure:" + uuid4().hex,
                                  status="failed", detail=message, created_at=now))
        audit(session, guild, row.actor_id, "automation.failed", {"id": ident, "attempt": row.failures}, now)


class AutomationWorker:
    def __init__(self, db, guild, *, maintenance=None):
        self.db, self.guild = db, guild
        self.task = None
        self.failures = 0
        self.maintenance = maintenance

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    async def tick(self, *, now=None):
        now = int(time.time()) if now is None else now
        async with self.db.sessions() as session:
            ids = (await session.scalars(select(AutomationRule.id).where(
                AutomationRule.guild_id == self.guild, AutomationRule.enabled == 1).order_by(AutomationRule.id))).all()
        for ident in ids:
            try:
                await run_rule(self.db, self.guild, ident, now=now)
            except Exception:
                self.failures += 1
                log.exception("Ошибка сценария #%s; транзакция отменена", ident)
                try:
                    await record_failure(self.db, self.guild, ident, now=now)
                except Exception:
                    log.exception("Не удалось записать отказ сценария #%s", ident)
        async with self.db.session() as session:
            await session.execute(delete(AutomationRun).where(
                AutomationRun.created_at < now - RETENTION,
                AutomationRun.rule_id.in_(select(AutomationRule.id).where(AutomationRule.guild_id == self.guild))))

    async def loop(self):
        while True:
            try:
                await self.tick()
                if self.maintenance is not None:
                    await self.maintenance()
            except Exception:
                self.failures += 1
                log.exception("Ошибка цикла автоматизации")
            await asyncio.sleep(15)

    def start(self):
        if not self.running:
            self.task = asyncio.create_task(self.loop(), name="newsqad-automation")

    async def stop(self):
        task, self.task = self.task, None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
