"""Local-only real aiohttp server for browser E2E tests (no Discord connection).

Starts the real app, auth, SQLite and static assets with a fake Discord guild.
Never started by production code. Accessible at 127.0.0.1 only.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web

from app.config import GUILD_ID
from app.core.database import Database, migrate
from app.models import Application, ModerationCase
from app.services import gaming, store
from app.web.auth import hash_password
from app.web.server import create_app

PASSWORD = "Local test password 2026!"


class Guild:
    id = GUILD_ID
    name = "NewSquad E2E"
    owner_id = 1
    member_count = 15
    icon = None
    banner = None
    roles = ()
    channels = ()
    members = ()
    me = None

    def get_member(self, _id):
        if _id == self.owner_id:
            return SimpleNamespace(id=self.owner_id, display_name="Локальный владелец",
                display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png"))
        return None

    async def fetch_member(self, _id):
        return self.get_member(_id)

    def get_role(self, _id):
        return None

    def get_channel(self, _id):
        return None


class FakeBot:
    def __init__(self, database: Database):
        self.database = database
        self.config = SimpleNamespace(guild_id=GUILD_ID)
        self.module_states = {"voice": "active", "membership": "active"}
        self.guild = Guild()
        self.scheduler = None
        self.events = None
        self.operations = None
        self.backups = None

    def get_guild(self, gid):
        return self.guild if gid == GUILD_ID else None

    def is_ready(self):
        return True


def main():
    directory = tempfile.TemporaryDirectory(prefix="newsqad-playwright-")
    db_file = Path(directory.name) / "test.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    migrate(url)
    database = Database(url)
    app = create_app(FakeBot(database), hash_password(PASSWORD))

    async def seed(_app):
        item = await store.save_product(database, GUILD_ID, sku="qa_order", title="QA test order",
            price_minor=2000, stock=3)
        await store.make_order(database, GUILD_ID, 2, item.id, 9001)
        a = await gaming.create_group(database, GUILD_ID, 2, "QA Alpha", "CS2", "clan")
        b = await gaming.create_group(database, GUILD_ID, 3, "QA Bravo", "CS2", "clan")
        tournament = await gaming.create_tournament(database, GUILD_ID, 1, "QA Кубок", "CS2", 2, 1)
        await gaming.register_team(database, GUILD_ID, tournament, a, 2)
        await gaming.register_team(database, GUILD_ID, tournament, b, 3)
        now = int(time.time())
        await gaming.training(database, GUILD_ID, a, 2, title="QA Тренировка",
                              starts_at=now+3600, timezone_name="UTC", channel_id=100, duration_minutes=90)
        async with database.session() as session:
            session.add(ModerationCase(guild_id=GUILD_ID,user_id=2,moderator_id=1,kind="warn",
                                       reason="QA завершённое дело",status="revoked",created_at=now))
            session.add_all([Application(guild_id=GUILD_ID, user_id=100+i,
                username=f"qa_candidate_{i}", name=f"Кандидат QA {i:02d}", age=21,
                gender="male", inviter="Тест", created_at=now-i, status="pending")
                for i in range(65)])

    app.on_startup.append(seed)

    async def cleanup(_app):
        await database.close()
        directory.cleanup()

    app.on_cleanup.append(cleanup)
    web.run_app(app, host="127.0.0.1", port=9876, access_log=None, print=None)


if __name__ == "__main__":
    main()
