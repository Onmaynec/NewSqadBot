"""Локальные решения: баллы не являются автоматическим наказанием."""
from __future__ import annotations

import json
import time

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.durations import parse_duration
from app.models import AppealEvent, AuditEntry, ModerationAppeal, ModerationCase, Violation, ViolationCase, WebNotice

DEFAULT_POLICY = {"window_days": 90, "levels": [
    {"points": 3, "kind": "warn", "duration": ""},
    {"points": 6, "kind": "mute", "duration": "1h"},
    {"points": 12, "kind": "ban", "duration": "1d"}], "templates": []}


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Требуется целое число от {low} до {high}.")
    return value


def string(value, low, high):
    if not isinstance(value, str) or not low <= len(value.strip()) <= high:
        raise ValueError(f"Текст должен содержать {low}–{high} символов.")
    return value.strip()


def policy_check(data):
    if not isinstance(data, dict) or set(data) != {"window_days", "levels", "templates"}:
        raise ValueError("Некорректная политика.")
    days = integer(data["window_days"], 1, 3650)
    if not isinstance(data["levels"], list) or not 1 <= len(data["levels"]) <= 8:
        raise ValueError("Допустимо 1–8 уровней.")
    levels = []
    previous = 0
    for item in data["levels"]:
        if not isinstance(item, dict) or set(item) != {"points", "kind", "duration"}:
            raise ValueError("Некорректный уровень.")
        points = integer(item["points"], previous + 1, 10000)
        kind = item["kind"]
        duration = item["duration"]
        if kind not in ("warn", "mute", "kick", "ban") or not isinstance(duration, str) or len(duration) > 25:
            raise ValueError("Неизвестное наказание или срок.")
        if kind in ("mute", "ban"):
            parse_duration(duration, allow_permanent=kind == "ban", max_seconds=2419200 if kind == "mute" else None)
        elif duration:
            raise ValueError("Для предупреждения или исключения срок не нужен.")
        levels.append({"points": points, "kind": kind, "duration": duration})
        previous = points
    if not isinstance(data["templates"], list) or len(data["templates"]) > 30:
        raise ValueError("Не более 30 шаблонов.")
    templates = []
    names = set()
    for item in data["templates"]:
        if not isinstance(item, dict) or set(item) != {"title", "body"}:
            raise ValueError("Некорректный шаблон.")
        title = string(item["title"], 1, 80)
        if title.casefold() in names:
            raise ValueError("Названия шаблонов должны быть уникальны.")
        names.add(title.casefold())
        templates.append({"title": title, "body": string(item["body"], 3, 400)})
    return {"window_days": days, "levels": levels, "templates": templates}


async def policy(db, guild):
    return await db.get_setting(guild, "moderation_v2_policy", DEFAULT_POLICY)


def audit(session, guild, actor, action, data, now):
    session.add(AuditEntry(guild_id=guild, actor_id=actor, action=action,
                           data_json=json.dumps(data, ensure_ascii=False), created_at=now))


async def locked(session):
    # Serialise check-and-write including uniqueness/rate controls across connections.
    await session.execute(text("BEGIN IMMEDIATE"))


def violation_public(row, cases):
    return {"id": row.id, "user_id": str(row.user_id), "actor_id": str(row.actor_id),
            "title": row.title, "details": row.details, "points": row.points,
            "created_at": row.created_at, "voided_at": row.voided_at, "void_reason": row.void_reason,
            "case_ids": cases}


async def violation_list(db, guild, user=None, *, before=2**63-1):
    async with db.sessions() as session:
        query = select(Violation).where(Violation.guild_id == guild, Violation.id < before)
        if user is not None:
            query = query.where(Violation.user_id == user)
        rows = (await session.scalars(query.order_by(Violation.id.desc()).limit(51))).all()
        ids = [r.id for r in rows[:50]]
        links = (await session.execute(select(ViolationCase.violation_id, ViolationCase.case_id)
                                       .where(ViolationCase.violation_id.in_(ids)))).all()
    return {"items": [violation_public(r, [c for v, c in links if v == r.id]) for r in rows[:50]],
            "next": rows[49].id if len(rows) > 50 else None}


async def score(db, guild, user, *, now=None):
    now = int(time.time()) if now is None else now
    cfg = await policy(db, guild)
    async with db.sessions() as session:
        value = await session.scalar(select(func.coalesce(func.sum(Violation.points), 0)).where(
            Violation.guild_id == guild, Violation.user_id == user, Violation.voided_at.is_(None),
            Violation.created_at >= now - cfg["window_days"] * 86400))
    return {"points": value, "window_days": cfg["window_days"],
            "recommended": next((x for x in reversed(cfg["levels"]) if x["points"] <= value), None)}


async def create_violation(db, guild, actor, user, data, *, now=None):
    now = int(time.time()) if now is None else now
    title, details = string(data.get("title"), 3, 120), string(data.get("details"), 3, 1000)
    points = integer(data.get("points"), 1, 100)
    cases = data.get("case_ids", [])
    if not isinstance(cases, list) or len(cases) > 20:
        raise ValueError("Не более 20 связанных дел.")
    cases = list(dict.fromkeys(integer(x, 1, 2**31-1) for x in cases))
    try:
        async with db.session() as session:
            await locked(session)
            found = (await session.scalars(select(ModerationCase.id).where(
                ModerationCase.guild_id == guild, ModerationCase.user_id == user,
                ModerationCase.id.in_(cases)))).all()
            if set(found) != set(cases):
                raise ValueError("Связанные дела должны принадлежать этому участнику и серверу.")
            row = Violation(guild_id=guild, user_id=user, actor_id=actor, title=title, details=details,
                            points=points, created_at=now)
            session.add(row)
            await session.flush()
            for case_id in cases:
                session.add(ViolationCase(violation_id=row.id, case_id=case_id))
            audit(session, guild, actor, "moderation.violation_created", {"id": row.id, "points": points}, now)
            result = violation_public(row, cases)
        return result
    except IntegrityError as exc:
        raise ValueError("Одно из дел уже связано с карточкой нарушения.") from exc


async def void_violation(db, guild, actor, ident, reason):
    reason = string(reason, 3, 400)
    now = int(time.time())
    async with db.session() as session:
        await locked(session)
        row = await session.get(Violation, ident)
        if not row or row.guild_id != guild or row.voided_at is not None:
            raise ValueError("Карточка не найдена или уже аннулирована.")
        row.voided_at, row.voided_by, row.void_reason = now, actor, reason
        audit(session, guild, actor, "moderation.violation_voided", {"id": ident}, now)


async def link_case(db, guild, actor, ident, case_id):
    case_id = integer(case_id, 1, 2**31-1)
    try:
        async with db.session() as session:
            await locked(session)
            row = await session.get(Violation, ident)
            case = await session.get(ModerationCase, case_id)
            if not row or row.guild_id != guild or row.voided_at is not None or not case or (
                    case.guild_id != guild or case.user_id != row.user_id):
                raise ValueError("Карточка или дело не найдены для этого участника.")
            count = await session.scalar(select(func.count()).select_from(ViolationCase).where(
                ViolationCase.violation_id == ident))
            if count >= 20:
                raise ValueError("Не более 20 связанных дел.")
            session.add(ViolationCase(violation_id=ident, case_id=case_id))
            audit(session, guild, actor, "moderation.violation_linked", {"id": ident, "case_id": case_id}, int(time.time()))
    except IntegrityError as exc:
        raise ValueError("Дело уже связано с карточкой.") from exc


async def case_violation(db, guild, case_id):
    async with db.sessions() as session:
        row = await session.scalar(select(Violation).join(ViolationCase).where(
            Violation.guild_id == guild, ViolationCase.case_id == case_id))
        if row is None:
            return None
        links = (await session.scalars(select(ViolationCase.case_id).where(ViolationCase.violation_id == row.id))).all()
        return violation_public(row, list(links))


def appeal_public(row):
    return {"id": row.id, "case_id": row.case_id, "user_id": str(row.user_id),
            "submitted_by": str(row.submitted_by), "reason": row.reason, "status": row.status,
            "created_at": row.created_at, "updated_at": row.updated_at}


async def submit_appeal(db, guild, actor, case_id, reason, *, staff=False):
    reason = string(reason, 10, 1000)
    now = int(time.time())
    try:
        async with db.session() as session:
            await locked(session)
            case = await session.get(ModerationCase, case_id)
            if not case or case.guild_id != guild or (not staff and case.user_id != actor) or (
                    case.status in ("pending", "failed")):
                raise ValueError("Нет доступного дела для апелляции.")
            row = ModerationAppeal(guild_id=guild, case_id=case.id, user_id=case.user_id, submitted_by=actor,
                                   reason=reason, status="open", created_at=now, updated_at=now)
            session.add(row)
            await session.flush()
            session.add(AppealEvent(appeal_id=row.id, actor_id=actor, status="open", note="Регистрация", created_at=now))
            session.add(WebNotice(guild_id=guild, dedupe_key=f"appeal:{row.id}", kind="appeal",
                                  minimum_role="owner", recipient_id=None, object_id=row.id, created_at=now))
            return appeal_public(row)
    except IntegrityError as exc:
        raise ValueError("По делу уже зарегистрирована апелляция.") from exc


async def appeal_list(db, guild, *, user=None, status="all", before=2**63-1):
    if status not in ("all", "open", "in_review", "accepted", "rejected"):
        raise ValueError("Неизвестный статус.")
    async with db.sessions() as session:
        query = select(ModerationAppeal).where(ModerationAppeal.guild_id == guild, ModerationAppeal.id < before)
        if user is not None:
            query = query.where(ModerationAppeal.user_id == user)
        if status != "all":
            query = query.where(ModerationAppeal.status == status)
        rows = (await session.scalars(query.order_by(ModerationAppeal.id.desc()).limit(51))).all()
        return {"items": [appeal_public(row) for row in rows[:50]], "next": rows[49].id if len(rows)>50 else None}


async def appeal_detail(db, guild, ident, *, user=None):
    async with db.sessions() as session:
        row = await session.get(ModerationAppeal, ident)
        if not row or row.guild_id != guild or (user is not None and row.user_id != user):
            raise ValueError("Апелляция не найдена.")
        events = (await session.scalars(select(AppealEvent).where(AppealEvent.appeal_id == ident)
                                        .order_by(AppealEvent.id))).all()
        return {**appeal_public(row), "history": [{"actor_id": str(x.actor_id), "status": x.status,
                "note": x.note, "at": x.created_at} for x in events]}


async def review_appeal(db, guild, actor, ident, status, note):
    note = string(note, 3, 1000)
    now = int(time.time())
    async with db.session() as session:
        await locked(session)
        row = await session.get(ModerationAppeal, ident)
        if not row or row.guild_id != guild:
            raise ValueError("Апелляция не найдена.")
        transitions = {"open": {"in_review", "accepted", "rejected"}, "in_review": {"accepted", "rejected"}}
        if status not in transitions.get(row.status, set()):
            raise ValueError("Апелляция уже рассмотрена или переход недопустим.")
        row.status, row.updated_at = status, now
        session.add(AppealEvent(appeal_id=ident, actor_id=actor, status=status, note=note, created_at=now))
        audit(session, guild, actor, "moderation.appeal_reviewed", {"id": ident, "status": status}, now)
    return await appeal_detail(db, guild, ident)
