"""Workspace 2.0: full-dataset paging, isolation, durable views and notifications."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import select

from app.config import GUILD_ID
from app.core.database import Database, migrate
from app.models import Application, ModerationCase, StaffTask, Ticket, TicketCategory, WorkspaceView
from app.ops.backup import restore, snapshot, verify
from app.services import store, web_notifications
from app.web.auth import hash_password
from app.web.server import create_app
from tests.test_v20_staff import PASSWORD, LocalBot


@pytest.fixture
async def db(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'workspace.db'}"
    migrate(url)
    database = Database(url)
    try:
        yield database
    finally:
        await database.close()


async def client_for(db, bot=None):
    client = TestClient(TestServer(create_app(bot or LocalBot(db),hash_password(PASSWORD))),
                        cookie_jar=CookieJar(unsafe=True))
    await client.start_server()
    return client


async def login(client):
    origin=str(client.make_url("/")).rstrip("/")
    reply=await client.post("/api/login",json={"password":PASSWORD},headers={"Origin":origin})
    assert reply.status==200
    return {"Origin":origin,"X-CSRF-Token":(await reply.json())["csrf"]}


async def seed(db):
    now=int(time.time())
    async with db.session() as session:
        # The old inbox silently limited the application branch to 150 records.
        session.add_all([Application(guild_id=GUILD_ID,user_id=1000+i,username=f"user_{i}",
            name="РУССКИЙ % Поиск" if i==0 else f"Candidate {i}",age=21,gender="male",inviter="friend",
            created_at=now-1000+i,status="pending") for i in range(176)])
        session.add(Application(guild_id=GUILD_ID+1,user_id=9999,username="other_guild",
            name="ЧУЖАЯ ЗАПИСЬ",age=25,gender="male",inviter="friend",created_at=now,status="pending"))
        ordinary=TicketCategory(guild_id=GUILD_ID,key="support",title="Поддержка",description="")
        complaint=TicketCategory(guild_id=GUILD_ID,key="complaint",title="Жалоба",description="")
        session.add_all([ordinary,complaint])
        await session.flush()
        session.add_all([Ticket(guild_id=GUILD_ID,user_id=1000,category_id=ordinary.id,staff_role_id=7,
            subject="Проблема",description="PRIVATE BODY",opened_at=now,updated_at=now,priority="high",status="open",
            assignee_id=61),
            Ticket(guild_id=GUILD_ID,user_id=1000,category_id=complaint.id,staff_role_id=7,
            subject="Жалоба на тест",description="PRIVATE BODY",opened_at=now,updated_at=now,status="open"),
            ModerationCase(guild_id=GUILD_ID,user_id=1000,moderator_id=61,kind="warn",status="active",
            reason="PRIVATE REASON",created_at=now)])
    product=await store.save_product(db,GUILD_ID,sku="workspace_item",title="Заказ СКОРО",
                                     price_minor=1000,stock=10)
    order,_=await store.make_order(db,GUILD_ID,1000,product.id,501)
    await store.update_order(db,GUILD_ID,order.id,actor_id=61,priority=2,assignee_id=61,seller_note="PRIVATE NOTE")
    return order


@pytest.mark.asyncio
async def test_inbox_sql_pagination_priorities_and_unicode(db):
    order=await seed(db)
    async with await client_for(db) as client:
        assert (await client.get("/api/staff/inbox")).status==401
        await login(client)
        first=await (await client.get("/api/staff/inbox?limit=50")).json()
        assert first["counts"]=={"application":176,"ticket":1,"complaint":1,"moderation":1,"order":1}
        assert first["total"]==180 and first["items"][0]["kind"]=="order" and first["items"][0]["id"]==order.id
        keys=[]
        for page in range(1,5):
            data=await (await client.get(f"/api/staff/inbox?limit=50&page={page}")).json()
            keys.extend((row["kind"],row["id"]) for row in data["items"])
        assert len(keys)==len(set(keys))==180
        found=await (await client.get("/api/staff/inbox",params={"q":"русский %"})).json()
        assert found["total"]==1 and found["items"][0]["user_id"]=="1000"
        mine=await (await client.get("/api/staff/inbox?assignment=mine")).json()
        assert {r["kind"] for r in mine["items"]}=={"order","ticket","moderation"}
        urgent=await (await client.get("/api/staff/inbox?priority=urgent&kind=order")).json()
        assert urgent["total"]==1
        assert (await client.get("/api/staff/inbox?limit=101")).status==400
        assert (await client.get("/api/staff/inbox?sort=bad")).status==400
        assert (await (await client.get("/api/staff/inbox?q=other_guild")).json())["total"]==0


@pytest.mark.asyncio
async def test_global_search_and_member_card_private_metadata(db):
    order=await seed(db)
    async with await client_for(db) as client:
        assert (await client.get("/api/workspace/search?q=1000")).status==401
        await login(client)
        search=await (await client.get("/api/workspace/search?q=1000")).json()
        assert {row["kind"] for row in search["items"]}=={"application","ticket","complaint","moderation","order"}
        assert "PRIVATE" not in str(search)
        card=await (await client.get("/api/workspace/members/1000")).json()
        assert not card["cached"] and card["member"]["id"]=="1000"
        assert sum(card["counts"].values())==5 and any(i["kind"]=="order" and i["id"]==order.id for i in card["items"])
        assert "PRIVATE" not in str(card)
        assert (await client.get("/api/workspace/members/9999")).status==404
        assert (await client.get("/api/workspace/members/9223372036854775808")).status==400
        ticket = next(i["id"] for i in card["items"] if i["kind"]=="ticket")
        response=await (await client.get(f"/api/workspace/tickets/{ticket}")).json()
        assert response["ticket"]["subject"]=="Проблема" and "PRIVATE" not in str(response)


@pytest.mark.asyncio
async def test_saved_views_csrf_snapshot_and_owner_scope(db):
    async with await client_for(db) as client:
        assert (await client.get("/api/workspace/views")).status==401
        headers=await login(client)
        body={"title":"Срочные заказы","filters":{"kind":"order","priority":"urgent","q":"СКОРО"}}
        assert (await client.post("/api/workspace/views",json=body,headers={"Origin":headers["Origin"]})).status==403
        result=await client.post("/api/workspace/views",json=body,headers=headers)
        assert result.status==200,await result.text()
        view=(await result.json())["item"]
        assert view["filters"]["scope"]=="open"
        assert (await client.post("/api/workspace/views",json=body,headers=headers)).status==409
        assert (await client.post("/api/workspace/views",json={"title":"bad","filters":{"x":1}},headers=headers)).status==400
        async with db.session() as session:
            session.add(WorkspaceView(guild_id=GUILD_ID,operator_id=62,title="Private other view",filters_json="{}",updated_at=1))
            session.add(WorkspaceView(guild_id=GUILD_ID+1,operator_id=61,title="Other guild",filters_json="{}",updated_at=1))
        items=(await (await client.get("/api/workspace/views")).json())["items"]
        assert len(items)==1 and items[0]["id"]==view["id"]
        changed=await client.post("/api/workspace/views",
            json={"id":view["id"],"title":"Updated","filters":{"kind":"ticket"}},headers=headers)
        assert changed.status==200
        assert (await client.delete(f"/api/workspace/views/{view['id']}",headers={"Origin":headers["Origin"]})).status==403
        assert (await client.delete(f"/api/workspace/views/{view['id']}",headers=headers)).status==200
        assert (await (await client.get("/api/workspace/views")).json())["items"]==[]
        async with db.sessions() as session:
            assert len((await session.scalars(select(WorkspaceView))).all())==2


@pytest.mark.asyncio
async def test_notice_orders_private_owner_paging_and_ack(db):
    order=await seed(db)
    await store.transition(db,GUILD_ID,order.id,actor_id=1000,owner_id=1000,action="report_payment")
    await store.update_order(db,GUILD_ID,order.id,actor_id=61,dispute_status="open")
    now=int(time.time())
    async with db.session() as session:
        session.add(StaffTask(guild_id=GUILD_ID,assigned_to=61,created_by=61,title="Due",description="",
                              status="open",due_at=now+100,created_at=now,updated_at=now))
    await web_notifications.sync_sources(db,GUILD_ID,now=now)
    await web_notifications.sync_sources(db,GUILD_ID,now=now)
    owner=await web_notifications.inbox(db,GUILD_ID,61,"owner",kind="order_payment")
    assert owner["total"]==1 and owner["items"][0]["record_kind"]=="order"
    note=owner["items"][0]
    support=await web_notifications.inbox(db,GUILD_ID,61,"admin",kind="order_payment")
    assert support["total"]==0
    assert await web_notifications.mark_read(db,GUILD_ID,61,"admin",notice_id=note["id"])==0
    assert await web_notifications.mark_read(db,GUILD_ID,61,"owner",notice_id=note["id"])==1
    assert (await web_notifications.inbox(db,GUILD_ID,61,"owner",kind="order_payment",read_filter="unread"))["total"]==0
    assert (await web_notifications.inbox(db,GUILD_ID,61,"owner",kind="order_payment",read_filter="read"))["total"]==1
    assert (await web_notifications.inbox(db,GUILD_ID,62,"owner",kind="task_due"))["total"]==0
    assert (await web_notifications.inbox(db,GUILD_ID,61,"owner",kind="task_due"))["total"]==1


def test_upgrade_from_commerce_preserves_rows_and_backup(tmp_path):
    file=tmp_path/"old.db"
    url=f"sqlite+aiosqlite:///{file}"
    cfg=AlembicConfig(str(Path(__file__).resolve().parents[1]/"alembic.ini"))
    cfg.set_main_option("sqlalchemy.url",url.replace("sqlite+aiosqlite","sqlite",1))
    command.upgrade(cfg,"0019_commerce")
    with sqlite3.connect(file) as conn:
        conn.execute("INSERT INTO store_products(id,guild_id,sku,title,price_minor,stock,created_at,updated_at)"
                     " VALUES(1,1,'old','Old',1000,5,1,1)")
        conn.execute("INSERT INTO store_orders(id,guild_id,user_id,product_id,interaction_id,sku,product_title,"
                     "quantity,price_minor,currency,status,created_at,updated_at,expires_at,discount_minor,subtotal_minor)"
                     " VALUES(2,1,3,1,500,'old','Old',1,900,'RUB','awaiting_payment',1,1,1000,100,1000)")
        conn.execute("INSERT INTO web_notices(id,guild_id,dedupe_key,kind,minimum_role,object_id,created_at)"
                     " VALUES(1,1,'order_new:2','order_new','owner',2,1)")
        conn.execute("INSERT INTO web_notice_reads(notice_id,user_id,read_at) VALUES(1,3,2)")
    backup=snapshot(file,tmp_path/"backup.db")
    migrate(url)
    migrate(url)
    verify(file)
    with sqlite3.connect(file) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()==("0021_moderation_automation",)
        assert conn.execute("SELECT stock FROM store_products").fetchone()==(5,)
        assert conn.execute("SELECT price_minor,discount_minor,expires_at FROM store_orders").fetchone()==(900,100,1000)
        assert conn.execute("SELECT notice_id,user_id FROM web_notice_reads").fetchone()==(1,3)
        assert conn.execute("SELECT count(*) FROM workspace_views").fetchone()==(0,)
    restored=restore(backup,tmp_path/"rollback.db")
    verify(restored)
    with sqlite3.connect(restored) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()==("0019_commerce",)
