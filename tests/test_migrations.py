"""The migrations that set up and update the database"""

from tortoise import Tortoise
from tortoise.migrations.autodetector import MigrationAutodetector

from kzkitty.models import (Game, Mode, Player, Server, ServerMessage,
                            close_db, db_config, init_db, migrate_db)
from tests.db import migrated_db, open_db

async def test_migrations_match_the_models() -> None:
    async with open_db():
        assert Tortoise.apps is not None
        changes = await MigrationAutodetector(
            Tortoise.apps, db_config('sqlite://:memory:')['apps']).changes()
        assert [change.operations for change in changes] == []

async def test_migrating_again_keeps_data() -> None:
    async with migrated_db() as db_url:
        await init_db(db_url)
        try:
            await Player.create(user_id=1, steamid64=2, mode=Mode.VNL)
            server = await Server.create(
                name='Test server', address='a.example', game=Game.CS2,
                location='Testville', server_id=1)
            await server.messages.add(
                await ServerMessage.create(channel_id=3))
        finally:
            await close_db()
        await migrate_db(db_url)
        await init_db(db_url)
        try:
            player = await Player.get(user_id=1)
            assert (player.steamid64, player.mode) == (2, Mode.VNL)
            message = await ServerMessage.get(servers__server_id=1)
            assert message.channel_id == 3
        finally:
            await close_db()
