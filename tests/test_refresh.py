"""Alerts and status messages, from a refresh to what Discord receives"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from arc.abc.client import Client
    from pydantic import JsonValue

import pytest
from arc import RESTClient
from hikari import RESTBot
from hikari.impl import RESTClientImpl

from kzkitty.api.a2s import QueryAppID, QueryGame, close_a2s, init_a2s
from kzkitty.api.kz import close_api, init_api
from kzkitty.bot._refresh import refresh_server_loop
from kzkitty.models import (AlertSettings, Game, Server, ServerMessage,
                            close_db, init_db)
from tests.a2s_server import A2SServer, run_a2s_server
from tests.discord import FakeDiscord, SentMessage
from tests.web import FakeWeb, fixture, run_fake_web

# The base64 part has to be a user ID.
_TOKEN = 'MTIzNDU2Nzg5MDEyMzQ1Njc4.x.y' # ruff: ignore[hardcoded-password-string]

_ALERTS = 1
_STATUS = 2
_OTHER_ALERTS = 3

_SERVERS_URL = 'https://api.cs2kz.org/servers'
_SERVER_ID = 4

_NOT_CONNECTED = '### 🔴 CS2 server not connected to the API'
_API_UNAVAILABLE = '### 🔴 CS2KZ API unavailable'
_CONNECTED_AGAIN = '### 🟢 CS2 server connected to the API again'

@dataclass
class _Bot:
    client: Client[Any]
    discord: FakeDiscord
    web: FakeWeb
    game_server: A2SServer

    def set_connected(self, *server_ids: int, address: str | None=None
                      ) -> None:
        """Set which servers are connected to the CS2 API, and optionally
        the address that the test server has there"""
        servers: dict[str, list[dict[str, JsonValue]]] = json.loads(
            fixture('cs2kz/servers.json'))
        for server in servers['values']:
            if address is not None and server['id'] == _SERVER_ID:
                host, port = address.split(':')
                server.update(host=host, port=int(port))
            if server['id'] not in server_ids:
                server['connection_info'] = None
        self.web.respond(_SERVERS_URL, json.dumps(servers))

    async def refresh(self) -> list[str]:
        """Refresh once, and get the text of any alerts it sent"""
        alerts = len(self.discord.in_channel(_ALERTS))
        statuses = len(self.discord.in_channel(_STATUS))
        await self.run_refresh()
        assert len(self.discord.in_channel(_STATUS)) == statuses + 1
        return [m.text for m in self.discord.in_channel(_ALERTS)[alerts:]]

    async def run_refresh(self) -> None:
        """Refresh once, whatever is sent"""
        # New clients have nothing cached from the last refresh.
        await _close_clients()
        _init_clients()
        await refresh_server_loop(self.client, 60)
        await asyncio.gather(*(
            t for t in asyncio.all_tasks()
            if t.get_name().startswith('refresh server message')))

    def last_status(self) -> SentMessage:
        return self.discord.in_channel(_STATUS)[-1]

def _init_clients() -> None:
    init_api(timeout=1)
    init_a2s(timeout=0.2, allow_private=True)

async def _close_clients() -> None:
    await close_a2s()
    await close_api()

@asynccontextmanager
async def _running(game_server: A2SServer | None=None,
                   cs2_server_id: int | None=_SERVER_ID
                   ) -> AsyncGenerator[_Bot]:
    """Set up a bot with one game server, connected to the CS2 API"""
    async with (run_fake_web() as web,
                run_a2s_server(game_server or A2SServer()) as server):
        web.respond('https://api.cs2kz.org/maps', '{}')
        web.respond('https://api.cs2kz.org/maps/kz_grotto',
                    fixture('cs2kz/map_kz_grotto.json'))
        web.respond('https://kztimerglobal.com/api/v2.0/maps', '[]')
        discord = FakeDiscord(web, [_ALERTS, _STATUS, _OTHER_ALERTS])
        rest_bot = RESTBot(_TOKEN, banner=None,
                           suppress_optimization_warning=True)
        assert isinstance(rest_bot.rest, RESTClientImpl)
        rest_bot.rest.start()
        _init_clients()
        await init_db('sqlite://:memory:')
        try:
            game = Game.CS2 if server.game == QueryGame.CS2 else Game.CSGO
            db_server = await Server.create(
                name='Test server', address=server.address, game=game,
                location='Testville', server_id=1,
                cs2_server_id=cs2_server_id)
            await db_server.messages.add(
                await ServerMessage.create(channel_id=_STATUS))
            await AlertSettings.create(server_id=1, channel_id=_ALERTS)
            bot = _Bot(RESTClient(rest_bot), discord, web, server)
            bot.set_connected(_SERVER_ID)
            yield bot
        finally:
            await close_db()
            await _close_clients()
            await rest_bot.rest.close()

def _titles(alerts: list[str]) -> list[str]:
    return [alert.split('\n', 1)[0] for alert in alerts]

async def test_no_alert_while_connected() -> None:
    async with _running() as bot:
        assert await bot.refresh() == []

async def test_alerts_once_when_server_disconnects() -> None:
    async with _running() as bot:
        bot.set_connected()
        [alert] = await bot.refresh()
        assert alert.startswith(_NOT_CONNECTED)
        assert f'**Test server** (`{bot.game_server.address}`)' in alert
        assert await bot.refresh() == []

        bot.set_connected(_SERVER_ID)
        [alert] = await bot.refresh()
        assert alert.startswith(_CONNECTED_AGAIN)
        assert 'down since <t:' in alert
        assert await bot.refresh() == []

@pytest.mark.parametrize(('text', 'status'), [
    ('', 503),
    ('<html>', 200),
    ('{"values": [{}]}', 200),
])
async def test_alerts_once_when_api_is_unavailable(text: str, status: int
                                                   ) -> None:
    async with _running() as bot:
        bot.web.respond(_SERVERS_URL, text, status)
        assert _titles(await bot.refresh()) == [_API_UNAVAILABLE]
        assert await bot.refresh() == []

        # Servers take a while to reconnect once the API is back.
        bot.set_connected()
        assert await bot.refresh() == []
        bot.set_connected(_SERVER_ID)
        assert _titles(await bot.refresh()) == [_CONNECTED_AGAIN]

async def test_no_alert_for_server_not_answering_queries() -> None:
    async with _running(A2SServer(is_up=False)) as bot:
        bot.set_connected()
        assert await bot.refresh() == []
        bot.game_server.is_up = True
        assert _titles(await bot.refresh()) == [_NOT_CONNECTED]

async def test_retries_refused_alert() -> None:
    async with _running() as bot:
        bot.set_connected()
        bot.discord.refused_channels.add(_ALERTS)
        assert await bot.refresh() == []
        bot.discord.refused_channels.clear()
        assert _titles(await bot.refresh()) == [_NOT_CONNECTED]

async def test_alerts_each_discord_server() -> None:
    async with _running() as bot:
        # Alerts don't need a status message.
        await Server.create(
            name='Copy', address=bot.game_server.address, game=Game.CS2,
            location='Testville', server_id=2, cs2_server_id=_SERVER_ID)
        await AlertSettings.create(server_id=2, channel_id=_OTHER_ALERTS)
        bot.set_connected()
        bot.discord.refused_channels.add(_ALERTS)
        assert await bot.refresh() == []
        [other] = bot.discord.in_channel(_OTHER_ALERTS)
        assert '**Copy**' in other.text
        assert 'Test server' not in other.text

        bot.discord.refused_channels.clear()
        [alert] = await bot.refresh()
        assert '**Test server**' in alert
        assert 'Copy' not in alert
        assert len(bot.discord.in_channel(_OTHER_ALERTS)) == 1

async def test_finds_cs2_server_id_on_refresh() -> None:
    async with _running(cs2_server_id=None) as bot:
        bot.set_connected()
        assert await bot.refresh() == []
        # The server becomes global.
        bot.set_connected(address=bot.game_server.address)
        assert _titles(await bot.refresh()) == [_NOT_CONNECTED]
        assert (await Server.get()).cs2_server_id == _SERVER_ID
        bot.web.respond(_SERVERS_URL, status=503)
        await bot.refresh()
        assert (await Server.get()).cs2_server_id == _SERVER_ID

async def test_no_alerts_after_server_leaves_api() -> None:
    async with _running() as bot:
        bot.web.respond(_SERVERS_URL, '{"values": []}')
        assert await bot.refresh() == []
        assert 'Global' not in bot.last_status().text
        assert (await Server.get()).cs2_server_id is None
        bot.web.respond(_SERVERS_URL, status=503)
        assert await bot.refresh() == []

async def test_replaces_old_cs2_server_id() -> None:
    async with _running(cs2_server_id=9999) as bot:
        bot.set_connected(_SERVER_ID, address=bot.game_server.address)
        await bot.refresh()
        assert (await Server.get()).cs2_server_id == _SERVER_ID
        assert 'Global ☑️' in bot.last_status().text

@pytest.mark.parametrize('cs2_server_id', [None, 9999])
async def test_no_alert_for_unknown_server(cs2_server_id: int | None) -> None:
    async with _running(cs2_server_id=cs2_server_id) as bot:
        bot.set_connected()
        assert await bot.refresh() == []
        assert 'Global' not in bot.last_status().text

@pytest.mark.parametrize(('user_id', 'role_id', 'mention'), [
    (None, None, ''),
    (111, None, ' · <@111>'),
    (None, 222, ' · <@&222>'),
])
async def test_alert_mentions(user_id: int | None, role_id: int | None,
                              mention: str) -> None:
    async with _running() as bot:
        await AlertSettings.all().update(ping_user_id=user_id,
                                         ping_role_id=role_id)
        bot.set_connected()
        await bot.refresh()
        bot.set_connected(_SERVER_ID)
        await bot.refresh()
        alerts = bot.discord.in_channel(_ALERTS)
        assert len(alerts) == 2
        for alert in alerts:
            footer = alert.text.rsplit('\n', 1)[1]
            assert footer.startswith('-# <t:')
            assert footer.partition('>')[2] == mention
            mentions = alert.payload['allowed_mentions']
            assert isinstance(mentions, dict)
            assert mentions['parse'] == []
            for key, ping_id in (('users', user_id), ('roles', role_id)):
                ids = mentions[key]
                assert isinstance(ids, list)
                assert [str(i) for i in ids] == (
                    [str(ping_id)] if ping_id is not None else [])

async def test_status_message() -> None:
    async with _running(A2SServer(name='KZ', players=[('cat', 90.0)])) as bot:
        await bot.refresh()
        status = bot.last_status()
        assert not status.is_edit
        assert '## KZ (CS2)' in status.text
        assert '(Testville)' in status.text
        assert '[kz_grotto](https://cs2kz.org/maps/kz_grotto)' in status.text
        assert '**Players**: 1/10\n- cat (1:30)' in status.text
        assert '> · Global ☑️' in status.text
        assert status.text.endswith('-# CSGO API ✅ · CS2 API ✅')

        await bot.refresh()
        assert bot.last_status().is_edit
        assert bot.last_status().id == status.id

async def test_queries_address_once_for_two_servers() -> None:
    async with _running() as bot:
        db_server = await Server.create(
            name='Copy', address=bot.game_server.address, game=Game.CS2,
            location='Copyville', server_id=2)
        await db_server.messages.add(await ServerMessage.all().get())
        await bot.refresh()
        assert bot.game_server.info_requests == 1
        text = bot.last_status().text
        assert text.count('**Players**: 0/10') == 2
        assert '(Testville)' in text
        assert '(Copyville)' in text

        bot.game_server.is_up = False
        await bot.refresh()
        assert [s.failure_count for s in await Server.all()] == [1, 1]

async def test_status_message_with_markdown_in_names() -> None:
    async with _running(A2SServer(name='[a](https://b)', map='*map*',
                                  players=[('[c](https://d)', 1.0)])) as bot:
        await bot.refresh()
        text = bot.last_status().text
        assert r'## \[a\](https:\/\/b) (CS2)' in text
        assert r'**Map**: \*map\*' in text
        assert r'- \[c\](https:\/\/d) (0:01)' in text

async def test_status_message_without_alerts() -> None:
    async with _running() as bot:
        await AlertSettings.all().delete()
        bot.set_connected()
        assert await bot.refresh() == []
        assert '> · Global ❌' in bot.last_status().text

async def test_status_message_when_apis_are_down() -> None:
    async with _running() as bot:
        for url in (_SERVERS_URL, 'https://api.cs2kz.org/maps',
                    'https://kztimerglobal.com/api/v2.0/maps'):
            bot.web.respond(url, status=503)
        await bot.refresh()
        text = bot.last_status().text
        assert '> · Global ❌' in text
        assert text.endswith('-# CSGO API ❌ · CS2 API ❌')

async def test_status_message_for_csgo() -> None:
    async with _running(A2SServer(game=QueryGame.CSGO, app_id=QueryAppID.CSGO),
                        cs2_server_id=None) as bot:
        await bot.refresh()
        assert '## Test server (CSGO)' in bot.last_status().text
        assert 'Global' not in bot.last_status().text

async def test_reposts_deleted_status_message() -> None:
    async with _running() as bot:
        await bot.refresh()
        first = bot.last_status()
        bot.discord.delete_message(first)
        await bot.refresh()
        assert not bot.last_status().is_edit
        assert bot.last_status().id != first.id

async def test_forgets_status_message_of_deleted_channel() -> None:
    async with _running() as bot:
        await bot.refresh()
        bot.discord.deleted_channels.add(_STATUS)
        await bot.run_refresh()
        assert await ServerMessage.all().count() == 0
        assert await Server.all().count() == 1

async def test_forgets_alerts_of_deleted_channel() -> None:
    async with _running() as bot:
        bot.set_connected()
        await bot.refresh()
        bot.discord.deleted_channels.add(_ALERTS)
        bot.set_connected(_SERVER_ID)
        assert await bot.refresh() == []
        assert await AlertSettings.all().count() == 0
        assert (await Server.get()).api_down_since is None

async def test_keeps_status_message_without_permission() -> None:
    async with _running() as bot:
        bot.discord.refused_channels.add(_STATUS)
        await bot.run_refresh()
        bot.discord.refused_channels.clear()
        await bot.refresh()
        assert not bot.last_status().is_edit

async def test_status_message_keeps_last_query_at_first() -> None:
    async with _running() as bot:
        await bot.refresh()
        bot.game_server.is_up = False
        for _ in range(4):
            await bot.refresh()
            assert '**Players**' in bot.last_status().text
        await bot.refresh()
        assert '**Status**: Server query timed out' in bot.last_status().text

        bot.game_server.is_up = True
        await bot.refresh()
        assert '**Players**' in bot.last_status().text
