"""Deleting data from Discord servers that the bot has left"""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from arc.abc.client import Client

from arc import RESTClient
from hikari import RESTBot
from hikari.impl import RESTClientImpl

from kzkitty.bot._cleanup import cleanup_loop
from kzkitty.models import (AlertSettings, Game, MissingDiscordServer, Player,
                            Server, ServerMessage, close_db, init_db)
from tests.discord import FakeDiscord
from tests.web import run_fake_web

# The base64 part has to be a user ID.
_TOKEN = 'MTIzNDU2Nzg5MDEyMzQ1Njc4.x.y' # ruff: ignore[hardcoded-password-string]

@dataclass
class _Bot:
    client: Client[Any]
    discord: FakeDiscord

    async def clean_up(self, days_later: int=0) -> list[int]:
        """Clean up after some days, and get the Discord servers with data"""
        for missing in await MissingDiscordServer.all():
            missing.since -= timedelta(days=days_later)
            await missing.save()
        await cleanup_loop(self.client)
        server_ids = [s.server_id for s in await Server.all().order_by('id')]
        channel_ids = {m.channel_id for m in await ServerMessage.all()}
        assert channel_ids == {i * 10 for i in server_ids}
        assert {s.server_id
                for s in await AlertSettings.all()} == set(server_ids)
        return server_ids

@asynccontextmanager
async def _running() -> AsyncGenerator[_Bot]:
    """Set up a bot in Discord servers 1 and 2, which both have data"""
    async with run_fake_web() as web:
        discord = FakeDiscord(web, [])
        discord.guild_ids = {1, 2}
        rest_bot = RESTBot(_TOKEN, banner=None,
                           suppress_optimization_warning=True)
        assert isinstance(rest_bot.rest, RESTClientImpl)
        rest_bot.rest.start()
        await init_db('sqlite://:memory:')
        try:
            for server_id in (1, 2):
                db_server = await Server.create(
                    name='Test server', address='a.example', game=Game.CS2,
                    location='Testville', server_id=server_id)
                await db_server.messages.add(
                    await ServerMessage.create(channel_id=server_id * 10))
                await AlertSettings.create(server_id=server_id, channel_id=5)
            await Player.create(user_id=1, steamid64=1)
            yield _Bot(RESTClient(rest_bot), discord)
        finally:
            await close_db()
            await rest_bot.rest.close()

async def test_deletes_data_a_week_after_leaving() -> None:
    async with _running() as bot:
        assert await bot.clean_up() == [1, 2]
        bot.discord.guild_ids = {1}
        assert await bot.clean_up() == [1, 2]
        assert await bot.clean_up(days_later=6) == [1, 2]
        assert await bot.clean_up(days_later=1) == [1]
        assert await MissingDiscordServer.all().count() == 0
        assert await Player.all().count() == 1

async def test_starts_over_after_rejoining() -> None:
    async with _running() as bot:
        bot.discord.guild_ids = {1}
        assert await bot.clean_up() == [1, 2]
        bot.discord.guild_ids = {1, 2}
        assert await bot.clean_up(days_later=8) == [1, 2]
        bot.discord.guild_ids = {1}
        assert await bot.clean_up() == [1, 2]
        assert await bot.clean_up(days_later=6) == [1, 2]

async def test_deletes_nothing_without_a_list() -> None:
    async with _running() as bot:
        await MissingDiscordServer.create(
            server_id=2, since=datetime.now(tz=UTC) - timedelta(days=30))
        bot.discord.guild_ids = set()
        assert await bot.clean_up() == [1, 2]
        bot.discord.guild_ids = None
        assert await bot.clean_up() == [1, 2]
