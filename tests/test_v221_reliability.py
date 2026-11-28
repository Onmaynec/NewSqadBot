"""Регрессии v2.2.1: транзакции, доставка, авторизация и сохранность SQLite."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import insert

from app.config import GUILD_ID
from app.core.database import Database, migrate
from app.models import StoreOrder
from app.modules.store import Store
from app.ops.backup import restore, snapshot, verify
from app.services import applications, store, tickets, voice
from app.web import server
from app.web.auth import hash_password
from tests.test_v20_staff import PASSWORD, LocalBot


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "live" / "newsqad.db"
    path.parent.mkdir()
    migrate(f"sqlite+aiosqlite:///{path}")
    return path


def url(path):
    return f"sqlite+aiosqlite:///{path}"


async def product(db, stock=1):
    return await store.save_product(db, GUILD_ID, sku="sku", title="Тестовый товар",
                                    price_minor=19900, stock=stock)


@pytest.mark.asyncio
@pytest.mark.parametrize("initial,target", [(1, None), (None, 1)])
async def test_stock_mode_locked_until_orders_finish(db_path, initial, target):
    db = Database(url(db_path))
    try:
        item = await product(db, initial)
        order, _ = await store.make_order(db, GUILD_ID, 31, item.id, 401)
        with pytest.raises(store.StockConflict, match="незавершённые"):
            await store.change_product(db, GUILD_ID, item.sku, stock=target)
        with pytest.raises(store.StockConflict):
            await product(db, target)
        await store.change_product(db, GUILD_ID, item.sku, active=False)
        # Отключение товара не отменяет уже существующий резерв.
        await store.transition(db, GUILD_ID, order.id, actor_id=31, owner_id=31, action="cancel")
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == initial
        changed = await store.change_product(db, GUILD_ID, item.sku, stock=target)
        assert changed.stock == target and not changed.active
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_concurrent_checkout_replay_and_cancellation(db_path):
    db = Database(url(db_path))
    try:
        item = await product(db, 2)
        results = await asyncio.gather(*(store.make_order(
            db, GUILD_ID, 31, item.id, 401, quantity=2) for _ in range(12)))
        assert len({row.id for row, _ in results}) == 1
        assert sum(created for _, created in results) == 1
        order = results[0][0]
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == 0
        with pytest.raises(ValueError, match="не соответствует"):
            await store.make_order(db, GUILD_ID, 32, item.id, 401, quantity=2)
        with pytest.raises(ValueError, match="не соответствует"):
            await store.make_order(db, GUILD_ID, 31, item.id, 401, quantity=1)
        cancelled = await asyncio.gather(*(store.transition(
            db, GUILD_ID, order.id, actor_id=31, owner_id=31, action="cancel")
            for _ in range(12)))
        assert sum(result is not None for result in cancelled) == 1
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == 2
        assert len(await store.events(db, GUILD_ID, order.id)) == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_last_stock_races_with_mode_edit_and_stale_web_form(db_path):
    db = Database(url(db_path))
    try:
        item = await product(db)
        results = await asyncio.gather(
            store.make_order(db, GUILD_ID, 31, item.id, 401),
            store.change_product(db, GUILD_ID, item.sku, stock=None),
            return_exceptions=True)
        # Либо заказ увидел безлимит, либо изменение режима отклонено.
        assert isinstance(results[0], tuple)
        current = await store.product_by_id(db, GUILD_ID, item.id)
        if isinstance(results[1], store.StockConflict):
            assert current.stock == 0
        else:
            assert current.stock is None
        with pytest.raises(store.StockConflict):
            await store.save_product(db, GUILD_ID, sku=item.sku, title=item.title,
                price_minor=item.price_minor, stock=1, expected_stock=1)
        with pytest.raises(store.StockConflict):
            await store.save_product(db, GUILD_ID, sku=item.sku, title=item.title,
                price_minor=item.price_minor, stock=1, create_only=True)
    finally:
        await db.close()


def fake_store_bot(db):
    guild = SimpleNamespace(id=GUILD_ID, default_role=object())
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 777
    channel.permissions_for.return_value = SimpleNamespace(view_channel=False)
    channel.send = AsyncMock(return_value=SimpleNamespace(id=888))
    guild.get_channel = MagicMock(return_value=channel)
    bot = SimpleNamespace(database=db, config=SimpleNamespace(guild_id=GUILD_ID),
        get_guild=MagicMock(return_value=guild), add_view=MagicMock(),
        wait_until_ready=AsyncMock(), is_ready=MagicMock(return_value=True))
    cog = Store(bot)
    cog.staff_channel = AsyncMock(return_value=channel)
    return cog, bot, guild, channel


@pytest.mark.asyncio
async def test_retry_card_without_restart_and_no_duplicate_send(db_path):
    db = Database(url(db_path))
    try:
        item = await product(db)
        order, _ = await store.make_order(db, GUILD_ID, 31, item.id, 401)
        cog, bot, _, channel = fake_store_bot(db)
        channel.send.side_effect = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        assert not await cog.notify_new(order)
        assert (await store.order_by_id(db, GUILD_ID, order.id)).staff_message_id is None
        channel.send.side_effect = None
        await asyncio.gather(cog.recover_cards(), cog.notify_new(order))
        assert channel.send.await_count == 2
        latest = await store.order_by_id(db, GUILD_ID, order.id)
        assert latest.staff_message_id == 888 and latest.staff_channel_id == 777
        assert channel.send.call_args.kwargs["nonce"] == str(order.interaction_id)
        await cog.recover_cards()
        assert channel.send.await_count == 2
        # Удалённую карточку можно доставить снова, не создавая заказ.
        channel.fetch_message = AsyncMock(side_effect=discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"))
        await cog.sync_staff(latest)
        assert (await store.order_by_id(db, GUILD_ID, order.id)).staff_message_id is None
        channel.send.return_value = SimpleNamespace(id=889)
        await cog.recover_cards()
        assert (await store.order_by_id(db, GUILD_ID, order.id)).staff_message_id == 889
        assert len(await store.orders(db, GUILD_ID)) == 1
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == 0
        assert bot.add_view.call_count == 3
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_restore_old_open_cards_even_after_200_closed_orders(db_path):
    db = Database(url(db_path))
    cog = None
    try:
        item = await product(db, None)
        order, _ = await store.make_order(db, GUILD_ID, 31, item.id, 401)
        await store.set_staff_message(db, GUILD_ID, order.id, 777, 888)
        now = int(time.time())
        async with db.session() as session:
            await session.execute(insert(StoreOrder), [
                dict(guild_id=GUILD_ID, user_id=1000+i, product_id=item.id, interaction_id=1000+i,
                     sku=item.sku, product_title=item.title, quantity=1, price_minor=19900,
                     currency="RUB", status="completed", created_at=now, updated_at=now,
                     completed_at=now) for i in range(220)])
        cog, bot, _, channel = fake_store_bot(db)
        bot.wait_until_ready = AsyncMock(side_effect=asyncio.Event().wait)
        await cog.cog_load()
        persistent = [(call.args[0], call.kwargs.get("message_id")) for call in bot.add_view.call_args_list]
        assert {message_id for _, message_id in persistent} == {None, 888}
        assert all(view.is_persistent() for view, _ in persistent)
        channel.send.assert_not_awaited()
    finally:
        if cog:
            await cog.cog_unload()
        await db.close()


@pytest.mark.asyncio
async def test_web_verify_password_does_not_block_loop_and_rate_limit_still_serial(db_path, monkeypatch):
    db = Database(url(db_path))
    entered, release = threading.Event(), threading.Event()
    calls = []

    def slow_verify(password, stored):
        calls.append(threading.get_ident())
        entered.set()
        release.wait(timeout=5)
        return False

    monkeypatch.setattr(server, "verify_password", slow_verify)
    app = server.create_app(LocalBot(db), hash_password(PASSWORD))
    try:
        async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
            origin = str(client.make_url("/")).rstrip("/")
            main_thread = threading.get_ident()
            async def authenticate():
                return (await client.post("/api/login", json={"password": "wrong"},
                                          headers={"Origin": origin})).status
            requests = [asyncio.create_task(authenticate()) for _ in range(8)]
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.01)
                assert entered.is_set()
                assert calls == [calls[0]] and calls[0] != main_thread
                assert (await client.get("/api/site")).status == 200
            finally:
                release.set()
                statuses = await asyncio.gather(*requests)
            assert statuses.count(401) == 5
            assert statuses.count(429) == 3
            assert len(calls) == 5
    finally:
        release.set()
        await db.close()


def table_snapshot(path: Path):
    with sqlite3.connect(path) as con:
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {name: sorted(map(repr, con.execute(f'SELECT * FROM "{name}"').fetchall()))
                for name in tables}


@pytest.mark.asyncio
async def test_upgrade_restart_backup_and_rollback_preserve_all_tables(db_path, tmp_path):
    db = Database(url(db_path))
    try:
        item = await product(db, 3)
        order, _ = await store.make_order(db, GUILD_ID, 31, item.id, 401, quantity=2)
        await store.set_staff_message(db, GUILD_ID, order.id, 777, 888)
        application = await applications.submit(db, guild_id=GUILD_ID, user_id=32,
            username="candidate", name="Кандидат", age=20, gender="male", inviter="Друг")
        await applications.set_review_message(db, application.id, 80, 81)
        await tickets.seed_categories(db, GUILD_ID)
        category = (await tickets.categories(db, GUILD_ID))[0]
        ticket = await tickets.reserve(db, GUILD_ID, 33, category.id, "Помощь",
                                       "Описание", support_role_id=100)
        await tickets.save_control_message(db, GUILD_ID, ticket.id, 223)
        assert await tickets.created(db, GUILD_ID, ticket.id, 222)
        room = await voice.register(db, guild_id=GUILD_ID, owner_id=34, channel_id=333,
                                    lobby_id=300, name="Комната", user_limit=4)
        await voice.set_access(db, room.id, 35, "allow")
        await db.set_setting(GUILD_ID, "test_marker", 91, actor_id=31)
        backup = tmp_path / "export" / "backup.db"
        await asyncio.to_thread(snapshot, db_path, backup)
        original = await asyncio.to_thread(table_snapshot, backup)
        assert original == await asyncio.to_thread(table_snapshot, db_path)
    finally:
        await db.close()
    # v2.2.1 имеет ту же схему 0018; upgrade должен быть no-op.
    await asyncio.to_thread(migrate, url(db_path))
    await asyncio.to_thread(migrate, url(db_path))
    assert original == await asyncio.to_thread(table_snapshot, db_path)
    db = Database(url(db_path))
    try:
        assert (await store.order_by_id(db, GUILD_ID, order.id)).status == "awaiting_payment"
        assert (await applications.active_reviews(db, GUILD_ID))[0].review_message_id == 81
        assert (await tickets.get(db, GUILD_ID, ticket.id)).control_message_id == 223
        assert (await voice.access_entries(db, room.id))[0].user_id == 35
        await store.transition(db, GUILD_ID, order.id, actor_id=31, owner_id=31, action="cancel")
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == 3
    finally:
        await db.close()
    target = tmp_path / "restore" / "newsqad.db"
    await asyncio.to_thread(restore, backup, target)
    await asyncio.to_thread(verify, target)
    assert original == await asyncio.to_thread(table_snapshot, target)
    await asyncio.to_thread(restore, backup, db_path)
    assert original == await asyncio.to_thread(table_snapshot, db_path)


@pytest.mark.asyncio
async def test_voice_cache_miss_preserves_room_and_acl_until_confirmed_deleted(db_path):
    from app.modules.voice import Voice

    db = Database(url(db_path))
    try:
        room = await voice.register(db, guild_id=GUILD_ID, channel_id=333, owner_id=34,
                                    lobby_id=300, name="Комната", user_limit=4)
        await voice.set_access(db, room.id, 35, "allow")
        guild = SimpleNamespace(id=GUILD_ID, get_channel=MagicMock(return_value=None),
            fetch_channel=AsyncMock(side_effect=discord.Forbidden(
                SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")))
        cog = Voice(SimpleNamespace(database=db, config=SimpleNamespace(guild_id=GUILD_ID),
                                    get_guild=lambda _: guild))
        await cog._reconcile()
        assert await voice.by_channel(db, GUILD_ID, 333)
        assert (await voice.access_entries(db, room.id))[0].user_id == 35
        guild.fetch_channel.side_effect = None
        guild.fetch_channel.return_value = MagicMock(spec=discord.VoiceChannel)
        await cog._cleanup_if_empty(guild, 333)
        assert await voice.by_channel(db, GUILD_ID, 333)
        guild.fetch_channel.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
        await cog._reconcile()
        assert await voice.by_channel(db, GUILD_ID, 333) is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_all_persistent_discord_views_registered_from_database(db_path):
    from app.core.event_bus import EventBus
    from app.core.scheduler import Scheduler
    from app.models import RolePanel, RolePanelOption, SupportSurvey
    from app.modules.events import Events
    from app.modules.membership import Membership
    from app.modules.party_finder import PartyFinder
    from app.modules.roles import Roles
    from app.modules.suggestions import Suggestions
    from app.modules.tickets import Tickets
    from app.services import events, party_finder, suggestions

    db = Database(url(db_path))
    cogs = []
    try:
        now = int(time.time())
        item = await product(db, None)
        order, _ = await store.make_order(db, GUILD_ID, 31, item.id, 401)
        await store.set_staff_message(db, GUILD_ID, order.id, 70, 701)
        application = await applications.submit(db, guild_id=GUILD_ID, user_id=32,
            username="candidate", name="Кандидат", age=20, gender="male", inviter="Друг")
        await applications.set_review_message(db, application.id, 70, 702)
        await tickets.seed_categories(db, GUILD_ID)
        category = (await tickets.categories(db, GUILD_ID))[0]
        ticket = await tickets.reserve(db, GUILD_ID, 33, category.id, "Помощь",
                                       "Описание", support_role_id=100)
        await tickets.save_control_message(db, GUILD_ID, ticket.id, 703)
        assert await tickets.created(db, GUILD_ID, ticket.id, 80)
        party = await party_finder.create(db, guild_id=GUILD_ID, owner_id=34,
            game="Minecraft", description="Поиск команды", capacity=3, expires_at=now+7200, channel_id=70)
        await party_finder.set_message(db, GUILD_ID, party.id, 704)
        event = await events.create_event(db, guild_id=GUILD_ID, creator_id=35, host_id=35,
            channel_id=70, title="Тестовое мероприятие", description="Описание",
            timezone_name="UTC", starts_at=now+3600)
        await events.set_event_message(db, GUILD_ID, event.id, 705)
        giveaway = await events.create_giveaway(db, guild_id=GUILD_ID, creator_id=35,
            channel_id=70, prize="Роль", conditions="Участие", ends_at=now+3600)
        await events.set_giveaway_message(db, GUILD_ID, giveaway.id, 706)
        suggestion = await suggestions.create(db, guild_id=GUILD_ID, author_id=36,
            channel_id=70, topic="Новая идея", description="Описание предложения")
        await suggestions.set_message(db, GUILD_ID, suggestion.id, 707)
        async with db.session() as session:
            panel = RolePanel(guild_id=GUILD_ID, channel_id=70, message_id=708,
                              title="Роли", created_by=35, created_at=now)
            session.add(panel)
            await session.flush()
            session.add(RolePanelOption(panel_id=panel.id, role_id=99, label="Игры"))
            session.add(SupportSurvey(guild_id=GUILD_ID, requester_id=37, staff_id=35,
                created_at=now, expires_at=now+3600, notified_at=now))
        # Имитируем restart: новый экземпляр Database и полностью новый набор Cogs.
        await db.close()
        db = Database(url(db_path))
        bot = SimpleNamespace(database=db, config=SimpleNamespace(guild_id=GUILD_ID),
            scheduler=Scheduler(db), events=EventBus(db), add_view=MagicMock(),
            wait_until_ready=AsyncMock(side_effect=asyncio.Event().wait))
        for cls in (Store, Membership, Tickets, PartyFinder, Events, Suggestions, Roles):
            cog = cls(bot)
            cogs.append(cog)
            await cog.cog_load()
        calls = bot.add_view.call_args_list
        assert {call.kwargs.get("message_id") for call in calls} == {
            None, *range(701, 709)}
        assert all(call.args[0].is_persistent() for call in calls)
        assert len([call for call in calls if call.kwargs.get("message_id") is None]) == 5
    finally:
        for cog in reversed(cogs):
            await cog.cog_unload()
        await db.close()


@pytest.mark.asyncio
async def test_web_stale_stock_conflict_leaves_reservation_intact(db_path):
    db = Database(url(db_path))
    try:
        item = await product(db, 2)
        app = server.create_app(LocalBot(db), hash_password(PASSWORD))
        async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
            origin = str(client.make_url("/")).rstrip("/")
            login = await client.post("/api/login", json={"password": PASSWORD},
                                      headers={"Origin": origin})
            csrf = (await login.json())["csrf"]
            headers = {"Origin": origin, "X-CSRF-Token": csrf}
            await store.make_order(db, GUILD_ID, 31, item.id, 401)
            payload = {"sku": item.sku, "title": item.title, "price_minor": item.price_minor,
                       "stock": 2, "expected_stock": 2, "active": False}
            conflict = await client.post("/api/v1/store/products", json=payload, headers=headers)
            assert conflict.status == 409
            latest = await store.product_by_id(db, GUILD_ID, item.id)
            assert latest.stock == 1 and latest.active
            payload.update(stock=1, expected_stock=1)
            assert (await client.post("/api/v1/store/products", json=payload, headers=headers)).status == 200
            latest = await store.product_by_id(db, GUILD_ID, item.id)
            assert latest.stock == 1 and not latest.active
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_same_confirmation_button_multiple_clicks_creates_one_order(db_path):
    from app.modules.store_views import StoreCheckoutView

    db = Database(url(db_path))
    try:
        item = await product(db, 5)
        cog, bot, guild, _ = fake_store_bot(db)
        cog.customer = AsyncMock(return_value=True)
        cog.ready_for_orders = AsyncMock(return_value=True)
        cog.notify_new = AsyncMock()
        view = StoreCheckoutView(cog, 31, item.id, 1, item.price_minor, item.currency)
        def interaction(interaction_id):
            return SimpleNamespace(id=interaction_id, guild_id=GUILD_ID, guild=guild,
                user=SimpleNamespace(id=31), response=SimpleNamespace(defer=AsyncMock(),
                    send_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        first, second = interaction(401), interaction(402)
        await asyncio.gather(view.confirm.callback(first), view.confirm.callback(second))
        assert len(await store.orders(bot.database, GUILD_ID)) == 1
        assert (await store.product_by_id(db, GUILD_ID, item.id)).stock == 4
        cog.notify_new.assert_awaited_once()
    finally:
        await db.close()
