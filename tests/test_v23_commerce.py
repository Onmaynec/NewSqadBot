"""Commerce 2.0: upgrade, atomic reserve expiry, discounts, audit and REST."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer
from alembic import command
from alembic.config import Config as AlembicConfig

from app.config import GUILD_ID
from app.core.database import Database, migrate
from app.modules.store import Store
from app.modules.store_views import order_embed
from app.ops.backup import restore, verify
from app.services import store
from app.web.auth import hash_password
from app.web.server import create_app
from tests.test_v20_staff import PASSWORD, LocalBot


@pytest.fixture
async def db(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'commerce.db'}"
    migrate(url)
    database = Database(url)
    try:
        yield database
    finally:
        await database.close()


async def product(db, **kwargs):
    return await store.save_product(db, GUILD_ID, sku="gift_1m", title="Gift pack",
        price_minor=1999, stock=4, actor_id=99, **kwargs)


def test_upgrade_from_0018_keeps_ids_records_reserves_and_backup(tmp_path):
    file = tmp_path / "legacy.db"
    url = f"sqlite+aiosqlite:///{file}"
    cfg = AlembicConfig(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url.replace("sqlite+aiosqlite", "sqlite", 1))
    command.upgrade(cfg, "0018_private_store")
    with sqlite3.connect(file) as conn:
        conn.execute("INSERT INTO store_products(id,guild_id,sku,title,price_minor,stock,created_at,updated_at) "
                     "VALUES (4,1,'legacy','Legacy',100,2,1,1)")
        conn.execute("INSERT INTO store_orders(id,guild_id,user_id,product_id,interaction_id,sku,product_title,"
                     "quantity,price_minor,currency,status,staff_message_id,staff_channel_id,created_at,updated_at) "
                     "VALUES (7,1,2,4,900,'legacy','Legacy',1,100,'RUB','awaiting_payment',88,89,1,1)")
        conn.execute("INSERT INTO store_order_events(order_id,actor_id,old_status,new_status,created_at) "
                     "VALUES (7,2,'','awaiting_payment',1)")
        conn.execute("INSERT INTO store_panels(guild_id,channel_id,message_id,created_by,created_at) VALUES(1,8,9,2,1)")
    backup = tmp_path / "backup.db"
    with sqlite3.connect(file) as source, sqlite3.connect(backup) as dest:
        source.backup(dest)
    migrate(url)
    migrate(url)
    with sqlite3.connect(file) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT id,stock FROM store_products").fetchone() == (4,2)
        assert conn.execute("SELECT id,status,staff_message_id,staff_channel_id,expires_at,subtotal_minor "
                            "FROM store_orders").fetchone() == (7,"awaiting_payment",88,89,None,100)
        assert conn.execute("SELECT order_id,new_status FROM store_order_events").fetchone() == (7,"awaiting_payment")
        assert conn.execute("SELECT message_id FROM store_panels").fetchone() == (9,)
        assert conn.execute("SELECT count(*) FROM store_stock_movements").fetchone() == (0,)
    # Restore a verified old backup on an isolated target, not on the upgraded DB.
    restored = tmp_path / "rollback.db"
    restore(backup, restored)
    verify(restored)
    with sqlite3.connect(restored) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0018_private_store",)
        assert conn.execute("SELECT staff_message_id FROM store_orders").fetchone() == (88,)


@pytest.mark.asyncio
async def test_promo_race_and_checkout_idempotency(db):
    p = await product(db, subcategory="Subscriptions", variant="1 month", fulfillment_hours=24)
    await store.save_promo(db, GUILD_ID, code="SALE10", percent=10, max_uses=1)
    result = await asyncio.gather(*[store.make_order(db, GUILD_ID, 100+i, p.id, 1000+i,
        promo_code="sale10", expected_total=1800) for i in range(2)], return_exceptions=True)
    success = [entry for entry in result if isinstance(entry, tuple)]
    assert len(success) == 1
    assert len([x for x in result if isinstance(x, ValueError)]) == 1
    order, _ = success[0]
    assert (order.subtotal_minor, order.discount_minor, order.price_minor, order.fulfillment_hours) == (1999,199,1800,24)
    same, created = await store.make_order(db, GUILD_ID, order.user_id, p.id, order.interaction_id, promo_code="SALE10")
    assert same.id == order.id and not created
    assert (await store.promos(db,GUILD_ID))[0].uses == 1
    assert (await store.product_by_id(db,GUILD_ID,p.id)).stock == 3
    assert [m.reason for m in await store.stock_movements(db,GUILD_ID)] == ["reserve","create"]
    assert await store.promos(db,GUILD_ID+1) == []


@pytest.mark.asyncio
async def test_promo_quote_changed_does_not_consume_stock_or_coupon(db):
    p = await product(db)
    await store.save_promo(db,GUILD_ID,code="OFF",percent=10)
    quote, _, _ = await store.quote(db,GUILD_ID,p,1,"OFF")
    await store.save_promo(db,GUILD_ID,code="OFF",percent=20)
    with pytest.raises(ValueError,match="Скидка изменилась"):
        await store.make_order(db,GUILD_ID,11,p.id,123,promo_code="OFF",expected_total=quote)
    assert (await store.promos(db,GUILD_ID))[0].uses == 0
    assert (await store.product_by_id(db,GUILD_ID,p.id)).stock == 4


@pytest.mark.asyncio
async def test_expiry_releases_only_unpaid_once_and_persists_notification(db, monkeypatch):
    p = await product(db)
    await db.set_setting(GUILD_ID,"store_reservation_minutes",5,actor_id=99)
    clock = [1000]
    monkeypatch.setattr(store.time,"time",lambda:clock[0])
    unpaid,_ = await store.make_order(db,GUILD_ID,11,p.id,111)
    reported,_ = await store.make_order(db,GUILD_ID,12,p.id,112)
    assert unpaid.expires_at == 1300
    clock[0] = 1299
    assert await store.transition(db,GUILD_ID,reported.id,actor_id=12,owner_id=12,action="report_payment")
    clock[0] = 1300
    results = await asyncio.gather(
        store.expire_due(db,GUILD_ID),
        store.transition(db,GUILD_ID,unpaid.id,actor_id=11,owner_id=11,action="report_payment"),
        store.expire_due(db,GUILD_ID))
    assert results[1] is None
    assert (await store.order_by_id(db,GUILD_ID,reported.id)).status == "payment_reported"
    expired = await store.order_by_id(db,GUILD_ID,unpaid.id)
    assert expired.status == "cancelled" and expired.resolution == "expired"
    assert (await store.product_by_id(db,GUILD_ID,p.id)).stock == 3
    rows = await store.stock_movements(db,GUILD_ID)
    assert len([r for r in rows if r.reason == "expired"]) == 1
    assert [r.id for r in await store.pending_expirations(db,GUILD_ID)] == [unpaid.id]
    await store.ack_expiration(db,GUILD_ID,unpaid.id)
    assert await store.pending_expirations(db,GUILD_ID) == []
    assert len(await store.events(db,GUILD_ID,unpaid.id)) == 2


@pytest.mark.asyncio
async def test_dispute_and_refund_accounting_concurrent_guard(db):
    p = await product(db)
    order,_ = await store.make_order(db,GUILD_ID,11,p.id,111)
    with pytest.raises(ValueError,match="Возврат возможен"):
        await store.update_order(db,GUILD_ID,order.id,actor_id=99,refund_minor=100,expected_refunded_minor=0)
    await store.transition(db,GUILD_ID,order.id,actor_id=99,staff=True,action="confirm_payment")
    updated = await store.update_order(db,GUILD_ID,order.id,actor_id=99,priority=2,
        assignee_id=99,seller_note="Private seller note",dispute_status="open")
    assert updated.priority == 2
    assert "Private seller note" not in str(order_embed(updated).to_dict())
    with pytest.raises(ValueError,match="Сначала разрешите"):
        await store.transition(db,GUILD_ID,order.id,actor_id=99,staff=True,action="complete")
    result = await asyncio.gather(*[store.update_order(db,GUILD_ID,order.id,actor_id=99,
        refund_minor=500,expected_refunded_minor=0) for _ in range(2)],return_exceptions=True)
    assert sum(isinstance(x,store.StockConflict) for x in result) == 1
    await store.update_order(db,GUILD_ID,order.id,actor_id=99,dispute_status="resolved")
    assert await store.transition(db,GUILD_ID,order.id,actor_id=99,staff=True,action="complete")
    with pytest.raises(ValueError,match="превышает"):
        await store.update_order(db,GUILD_ID,order.id,actor_id=99,refund_minor=1600,expected_refunded_minor=500)
    assert (await store.order_by_id(db,GUILD_ID,order.id)).refunded_minor == 500
    assert (await store.product_by_id(db,GUILD_ID,p.id)).stock == 3
    assert len([a for a in await store.order_audit(db,GUILD_ID,order.id) if a.action == "refund_recorded"]) == 1
    assert await store.order_audit(db,GUILD_ID+1,order.id) == []


@pytest.mark.asyncio
async def test_bulk_atomic_and_search_page(db):
    p = await product(db)
    q = await store.save_product(db,GUILD_ID,sku="gift_3m",title="Gift 3 months",price_minor=4000)
    with pytest.raises(ValueError):
        await store.bulk_products(db,GUILD_ID,[p.sku,"no_such"],active=False)
    assert (await store.product_by_id(db,GUILD_ID,p.id)).active
    assert await store.bulk_products(db,GUILD_ID,[p.sku,q.sku],subcategory="Gifts",active=False) == 2
    assert await store.products(db,GUILD_ID,public=True) == []
    await store.bulk_products(db,GUILD_ID,[p.sku,q.sku],active=True)
    a,_ = await store.make_order(db,GUILD_ID,11,p.id,111)
    b,_ = await store.make_order(db,GUILD_ID,12,q.id,112)
    await store.update_order(db,GUILD_ID,a.id, actor_id=99, priority=2)
    assert (await store.orders(db,GUILD_ID,priority_first=True,limit=1))[0].id == a.id
    assert (await store.orders(db,GUILD_ID,priority_first=True,limit=1,offset=1))[0].id == b.id
    assert (await store.orders(db,GUILD_ID,q="gift_3m"))[0].id == b.id


@pytest.mark.asyncio
async def test_private_contact_rejects_other_buyers(db):
    p = await product(db)
    order,_ = await store.make_order(db,GUILD_ID,11,p.id,111)
    bot = SimpleNamespace(database=db,config=SimpleNamespace(guild_id=GUILD_ID),add_view=lambda _:None)
    cog = Store(bot)
    with pytest.raises(ValueError,match="Заказ не найден"):
        await cog.contact_channel(order.id,12)
    assert await store.set_contact_channel(db,GUILD_ID,order.id,321)
    assert not await store.set_contact_channel(db,GUILD_ID,order.id,322)
    assert (await store.order_by_id(db,GUILD_ID,order.id)).contact_channel_id == 321


@pytest.mark.asyncio
async def test_new_api_owner_csrf_export_and_analytics(db):
    app = create_app(LocalBot(db), hash_password(PASSWORD))
    async with TestClient(TestServer(app),cookie_jar=CookieJar(unsafe=True)) as client:
        root = "/api/v1/store/"
        assert (await client.get(root+"promos")).status == 401
        assert (await client.get(root+"movements")).status == 401
        assert (await client.get(root+"orders/export")).status == 401
        origin = str(client.make_url("/")).rstrip("/")
        login = await client.post("/api/login", json={"password":PASSWORD},headers={"Origin":origin})
        headers = {"Origin":origin,"X-CSRF-Token":(await login.json())["csrf"]}
        assert (await client.post(root+"promos",json={"code":"OFF","percent":10},headers={"Origin":origin})).status == 403
        assert (await client.post(root+"promos",json={"code":"OFF","percent":10},headers=headers)).status == 200
        assert (await client.post(root+"settings",json={"reservation_minutes":15},headers=headers)).status == 200
        payload = {"sku":"special","title":"=1+2","price_minor":1000,"stock":3,
                   "subcategory":"Gifts","variant":"One","image_url":"https://example.org/img.png","fulfillment_hours":12}
        saved = await client.post(root+"products",json=payload,headers=headers)
        assert saved.status == 200, await saved.text()
        item = (await saved.json())["item"]
        order,_ = await store.make_order(db,GUILD_ID,22,item["id"],100,promo_code="OFF")
        for action in ("confirm_payment","complete"):
            assert (await client.post(root+f"orders/{order.id}/action",json={"action":action},headers=headers)).status == 200
        assert (await client.post(root+f"orders/{order.id}/manage",json={
            "refund_minor":100,"expected_refunded_minor":0,"seller_note":"Private"},headers=headers)).status == 200
        assert (await client.post(root+f"orders/{order.id}/manage",json={
            "refund_minor":100,"expected_refunded_minor":0},headers=headers)).status == 409
        listing = await (await client.get(root+"orders?q=special&limit=1")).json()
        assert listing["items"][0]["id"] == order.id and listing["has_more"] is False
        report = await (await client.get(root+"analytics")).json()
        assert report["completed_net_minor_by_currency"] == {"RUB":800}
        assert report["refunded_minor_by_currency"] == {"RUB":100}
        assert report["popular_products"][0]["sku"] == "special"
        csv = await client.get(root+"orders/export")
        assert csv.status == 200 and "text/csv" in csv.headers["Content-Type"]
        content = await csv.text()
        assert "'=1+2" in content and "Private" not in content
        assert (await client.get(root+"orders?limit=200")).status == 400


@pytest.mark.asyncio
async def test_contact_private_overwrites_and_idempotent_reuse(db):
    p = await product(db)
    order,_ = await store.make_order(db,GUILD_ID,11,p.id,111)
    def member(uid):
        m = MagicMock(spec=discord.Member)
        m.id = uid
        return m
    default_role = MagicMock(spec=discord.Role)
    buyer, bot_member, owner = member(11), member(50), member(99)
    bot_member.guild_permissions.manage_channels = True
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 100
    channel.topic = f"NewSqadBot order {order.id}; buyer {order.user_id}"
    channel.permissions_for.side_effect = lambda target: SimpleNamespace(view_channel=target != default_role)
    guild = SimpleNamespace(id=GUILD_ID, owner_id=99, default_role=default_role,
        me=bot_member, text_channels=[], get_member=lambda uid:{11:buyer,99:owner}.get(uid),
        get_channel=lambda cid:channel if cid == 100 else None)
    async def create_text(name, **kwargs):
        channel.overwrites = kwargs["overwrites"]
        guild.text_channels.append(channel)
        return channel
    guild.create_text_channel = AsyncMock(side_effect=create_text)
    bot = SimpleNamespace(database=db,config=SimpleNamespace(guild_id=GUILD_ID,owner_ids={99}),
                          add_view=lambda _:None,get_guild=lambda _:guild)
    cog = Store(bot)
    cog.staff_channel = AsyncMock(return_value=SimpleNamespace(category=None))
    assert (await cog.contact_channel(order.id,11)).id == 100
    assert (await cog.contact_channel(order.id,99,staff=True)).id == 100
    assert guild.create_text_channel.await_count == 1
    overwrites = guild.create_text_channel.call_args.kwargs["overwrites"]
    assert overwrites[default_role].view_channel is False
    assert overwrites[buyer].view_channel is True
    assert overwrites[owner].view_channel is True
    assert set(overwrites) == {default_role,buyer,owner,bot_member}
    foreign_role = MagicMock(spec=discord.Role)
    channel.overwrites[foreign_role] = discord.PermissionOverwrite(view_channel=True)
    with pytest.raises(ValueError,match="небезопасно"):
        await cog.contact_channel(order.id,11)
