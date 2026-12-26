"""The /setup commands, from a signed interaction to what Discord receives"""

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from kzkitty.api.a2s import QueryAppID, QueryGame
from kzkitty.models import (AlertSettings, Game, Mode, Server,
                            ServerMessage)
from tests.a2s_server import A2SServer, run_a2s_server
from tests.discord import FakeDiscord
from tests.rest_bot import (GUILD_ID, MESSAGE, OTHER, Bot, Reply, Role,
                            User, run_bot)
from tests.web import fixture
if TYPE_CHECKING:
    from pydantic import JsonValue

_SERVERS_URL = 'https://api.cs2kz.org/servers'

_CHANNEL = 5
_OTHER_CHANNEL = 6

def _assert_private(reply: Reply, text: str) -> None:
    """Check for a message that only the caller sees"""
    assert (reply.type, reply.text, reply.ephemeral) == (MESSAGE, text, True)

async def _add(address: str, server_id: int=GUILD_ID, game: Game=Game.CS2,
               is_default: bool=False) -> None:
    """Save a server without querying it"""
    await Server.create(name='Saved', address=address, game=game,
                        location='Testville', server_id=server_id,
                        is_default=is_default)

def _serve_no_api_servers(bot: Bot) -> None:
    bot.web.respond(_SERVERS_URL, '{"values": []}')

async def test_add_server() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer(name='KZ')) as game:
        _serve_no_api_servers(bot)
        _assert_private(
            await bot.setup('add-server', {
                'address': game.address, 'location': 'Here',
                'mode': 'VNL (CS2)'}),
            'Server added')
        server = await Server.get()
        assert (server.name, server.address, server.game, server.location,
                server.preferred_mode, server.server_id, server.is_default,
                server.cs2_server_id) == (
            'KZ', game.address, Game.CS2, 'Here', Mode.VNL2, GUILD_ID, True,
            None)
        assert server.last_query is not None

async def test_add_server_with_status_finds_cs2_server_id() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        servers: dict[str, list[dict[str, JsonValue]]] = json.loads(
            fixture('cs2kz/servers.json'))
        server = next(s for s in servers['values'] if s['id'] == 4)
        server.update(host='127.0.0.1', port=game.port)
        bot.web.respond_json(_SERVERS_URL, {'values': [server]})
        discord = FakeDiscord(bot.web, [_CHANNEL])
        await bot.setup('add-server', {'address': game.address},
                        channel_id=_CHANNEL)
        assert (await Server.get()).cs2_server_id == 4
        assert 'Global' in discord.messages[0].text

async def test_add_csgo_server() -> None:
    server = A2SServer(game=QueryGame.CSGO, app_id=QueryAppID.CSGO)
    async with run_bot() as bot, run_a2s_server(server) as game:
        await bot.setup('add-server', {'address': game.address})
        assert (await Server.get()).game == Game.CSGO

async def test_only_first_server_is_default() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        _serve_no_api_servers(bot)
        await _add('a.example', is_default=True)
        await _add('b.example', server_id=8)
        await bot.setup('add-server', {'address': game.address})
        servers = await Server.filter(is_default=True)
        assert [s.address for s in servers] == ['a.example']

@pytest.mark.parametrize('address', ['A.example', 'a.example:27015'])
async def test_add_server_twice(address: str) -> None:
    async with run_bot() as bot:
        await _add('a.example')
        _assert_private(await bot.setup('add-server', {'address': address}),
                        'Server already added')

async def test_add_too_many_servers() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        _serve_no_api_servers(bot)
        await _add('other.example', server_id=8)
        for i in range(9):
            await _add(f'{i}.example')
        _assert_private(
            await bot.setup('add-server', {'address': game.address}),
            'Server added')
        _assert_private(
            await bot.setup('add-server', {'address': 'b.example'}),
            "Can't add more than 10 servers")

@pytest.mark.parametrize(('server', 'options', 'text'), [
    (A2SServer(is_up=False), {}, 'Server query timed out'),
    (A2SServer(game='Half-Life'), {}, "That isn't a CSGO or CS2 server"),
    (A2SServer(), {'mode': 'KZT'}, "KZT isn't a CS2 mode"),
])
async def test_add_server_refused(server: A2SServer, options: dict[str, str],
                                  text: str) -> None:
    async with run_bot() as bot, run_a2s_server(server) as game:
        _serve_no_api_servers(bot)
        _assert_private(
            await bot.setup('add-server',
                            {'address': game.address, **options}), text)
        assert await Server.all().count() == 0

async def test_add_server_with_invalid_address() -> None:
    async with run_bot() as bot:
        _assert_private(await bot.setup('add-server', {'address': 'a b'}),
                        'Invalid address')

async def test_add_server_when_api_is_down() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        bot.web.respond(_SERVERS_URL, status=503)
        _assert_private(
            await bot.setup('add-server', {'address': game.address}),
            'Server added')

async def test_edit_server() -> None:
    async with run_bot() as bot:
        await _add('a.example', is_default=True)
        await _add('b.example')
        await _add('c.example', server_id=8, is_default=True)
        _assert_private(
            await bot.setup('edit-server', {
                'address': 'b.example', 'name': 'New', 'mode': 'CKZ',
                'default': True}),
            'Server changed')
        server = await Server.get(address='b.example')
        assert (server.name, server.location, server.preferred_mode) == (
            'New', 'Testville', Mode.CKZ)
        servers = await Server.filter(is_default=True).order_by('address')
        assert [s.address for s in servers] == ['b.example', 'c.example']

async def test_edit_server_to_other_games_mode() -> None:
    async with run_bot() as bot:
        await _add('a.example', game=Game.CSGO)
        _assert_private(
            await bot.setup('edit-server',
                            {'address': 'a.example', 'mode': 'CKZ'}),
            "CKZ isn't a CSGO mode")

async def test_remove_server() -> None:
    async with run_bot() as bot:
        await _add('a.example')
        await _add('a.example', server_id=8)
        _assert_private(
            await bot.setup('remove-server', {'address': 'a.example'}),
            'Server removed')
        assert [s.server_id for s in await Server.all()] == [8]

@pytest.mark.parametrize('subcommand', ['edit-server', 'remove-server'])
async def test_server_of_another_discord_server(subcommand: str) -> None:
    async with run_bot() as bot:
        await _add('a.example', server_id=8)
        _assert_private(
            await bot.setup(subcommand, {'address': 'a.example'}),
            'Server not found')
        assert await Server.all().count() == 1

async def test_list_servers() -> None:
    async with run_bot() as bot:
        _assert_private(await bot.setup('list-servers'), 'No servers added')
        await _add('a.example', is_default=True)
        await _add('b.example:27016', game=Game.CSGO)
        await _add('c.example', server_id=8)
        _assert_private(
            await bot.setup('list-servers'),
            '- **Saved**: `a.example`, CS2, Testville, default\n'
            '- **Saved**: `b.example:27016`, CSGO, Testville')

async def _status_servers() -> dict[int, list[str]]:
    """Get the addresses in each channel's status message"""
    return {m.channel_id: [s.address for s in
                           await m.servers.all().order_by('id')]
            for m in await ServerMessage.all()}

async def test_add_server_with_status() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer(name='KZ')) as game:
        _serve_no_api_servers(bot)
        discord = FakeDiscord(bot.web, [_CHANNEL])
        _assert_private(
            await bot.setup('add-server', {'address': game.address},
                            channel_id=_CHANNEL),
            'Server added')
        [message] = discord.messages
        assert '## KZ (CS2)' in message.text
        assert message.text.endswith('-# CSGO API ✅ · CS2 API ✅')
        db_message = await ServerMessage.get()
        assert (db_message.channel_id, db_message.message_id) == (
            _CHANNEL, message.id)
        assert await _status_servers() == {_CHANNEL: [game.address]}

async def test_add_server_without_channel_permission() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        _serve_no_api_servers(bot)
        discord = FakeDiscord(bot.web, [_CHANNEL])
        discord.refused_channels.add(_CHANNEL)
        reply = await bot.setup('add-server', {'address': game.address},
                                channel_id=_CHANNEL)
        assert reply.text.startswith('Server added without a status: The bot '
                                     'needs the View Channel')
        assert await Server.all().count() == 1
        assert await ServerMessage.all().count() == 0

async def test_add_server_to_existing_status() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        _serve_no_api_servers(bot)
        discord = FakeDiscord(bot.web, [_CHANNEL])
        await _add('a.example')
        await _add(game.address)
        for address in ('a.example', game.address):
            _assert_private(
                await bot.setup('add-server-status', {'address': address},
                                channel_id=_CHANNEL),
                'Server status added')
        first, second = discord.messages
        assert '**Status**: Invalid server address' in first.text
        assert second.is_edit
        assert second.id == first.id
        assert '## Test server (CS2)' in second.text
        assert await _status_servers() == {
            _CHANNEL: ['a.example', game.address]}
        _assert_private(
            await bot.setup('add-server-status', {'address': 'a.example'},
                            channel_id=_CHANNEL),
            f'Server already shown in <#{_CHANNEL}>')

async def test_add_too_many_servers_to_status() -> None:
    async with run_bot() as bot:
        db_message = await ServerMessage.create(channel_id=_CHANNEL)
        for i in range(6):
            await _add(f'{i}.example')
        for db_server in await Server.exclude(address='5.example'):
            await db_server.messages.add(db_message)
        _assert_private(
            await bot.setup('add-server-status', {'address': '5.example'},
                            channel_id=_CHANNEL),
            f"Can't show more than 5 servers in <#{_CHANNEL}>")

async def _show(bot: Bot, *addresses: str) -> None:
    """Save servers and show them in both channels"""
    _serve_no_api_servers(bot)
    for address in addresses:
        await _add(address)
        for channel_id in (_CHANNEL, _OTHER_CHANNEL):
            await bot.setup('add-server-status', {'address': address},
                            channel_id=channel_id)

async def test_remove_server_status() -> None:
    async with run_bot() as bot:
        discord = FakeDiscord(bot.web, [_CHANNEL, _OTHER_CHANNEL])
        await _show(bot, 'a.example', 'b.example')
        _assert_private(
            await bot.setup('remove-server-status', {'address': 'a.example'},
                            channel_id=_CHANNEL),
            'Server status removed')
        message = discord.messages[-1]
        assert (message.channel_id, message.is_edit) == (_CHANNEL, True)
        assert 'b.example' in message.text
        assert 'a.example' not in message.text
        assert await _status_servers() == {
            _CHANNEL: ['b.example'],
            _OTHER_CHANNEL: ['a.example', 'b.example']}
        _assert_private(
            await bot.setup('remove-server-status', {'address': 'a.example'},
                            channel_id=_CHANNEL),
            'Server status not found')

@pytest.mark.parametrize('subcommand', ['remove-server-status',
                                        'remove-server'])
async def test_deletes_empty_status_messages(subcommand: str) -> None:
    async with run_bot() as bot:
        discord = FakeDiscord(bot.web, [_CHANNEL, _OTHER_CHANNEL])
        await _show(bot, 'a.example')
        await bot.setup(subcommand, {'address': 'a.example'})
        assert discord.deleted == [m.id for m in discord.messages]
        assert len(discord.deleted) == 2
        assert await ServerMessage.all().count() == 0

async def test_list_servers_with_status() -> None:
    async with run_bot() as bot:
        FakeDiscord(bot.web, [_CHANNEL, _OTHER_CHANNEL])
        await _show(bot, 'a.example')
        reply = await bot.setup('list-servers')
        assert reply.text.endswith(
            f'status in <#{_CHANNEL}> <#{_OTHER_CHANNEL}>')

async def _alert_settings() -> list[tuple[int, int, int | None, int | None]]:
    return [(s.server_id, s.channel_id, s.ping_user_id, s.ping_role_id)
            for s in await AlertSettings.all().order_by('-server_id')]

@pytest.mark.parametrize(('ping', 'ids', 'mention'), [
    (None, (None, None), ''),
    (OTHER, (OTHER.id, None), f', pinging <@{OTHER.id}>'),
    (Role(9, is_mentionable=True), (None, 9), ', pinging <@&9>'),
])
async def test_set_alerts(ping: User | Role | None,
                          ids: tuple[int | None, int | None], mention: str
                          ) -> None:
    async with run_bot() as bot:
        discord = FakeDiscord(bot.web, [_CHANNEL])
        await AlertSettings.create(server_id=GUILD_ID, channel_id=1,
                                   ping_user_id=2)
        await AlertSettings.create(server_id=8, channel_id=1)
        await _add('a.example')
        _assert_private(await bot.setup('set-alerts', channel_id=_CHANNEL,
                                        ping=ping), 'Alerts set')
        assert [m.text for m in discord.messages] == [
            'CS2 API alerts will be sent here']
        assert await _alert_settings() == [(8, 1, None, None),
                                           (GUILD_ID, _CHANNEL, *ids)]
        reply = await bot.setup('list-servers')
        assert reply.text.endswith(f'\nAlerts in <#{_CHANNEL}>{mention}')

async def test_set_alerts_for_unmentionable_role() -> None:
    async with run_bot() as bot:
        FakeDiscord(bot.web, [_CHANNEL])
        reply = await bot.setup('set-alerts', channel_id=_CHANNEL,
                                ping=Role(9, is_mentionable=False))
        assert reply.text.startswith("Alerts set. The role won't be pinged")

async def test_set_alerts_refused() -> None:
    async with run_bot() as bot:
        discord = FakeDiscord(bot.web, [_CHANNEL])
        _assert_private(
            await bot.setup('set-alerts', channel_id=_CHANNEL,
                            ping=Role(GUILD_ID, is_mentionable=True)),
            "Alerts can't ping everyone")
        discord.refused_channels.add(_CHANNEL)
        reply = await bot.setup('set-alerts', channel_id=_CHANNEL)
        assert reply.text.startswith('The bot needs the View Channel')
        assert await _alert_settings() == []

async def test_remove_alerts() -> None:
    async with run_bot() as bot:
        await _add('a.example')
        await Server.all().update(api_down_since=datetime.now(tz=UTC))
        await AlertSettings.create(server_id=GUILD_ID, channel_id=1)
        await AlertSettings.create(server_id=8, channel_id=1)
        _assert_private(await bot.setup('remove-alerts'), 'Alerts removed')
        assert await _alert_settings() == [(8, 1, None, None)]
        assert (await Server.get()).api_down_since is None
        _assert_private(await bot.setup('remove-alerts'), "Alerts aren't set")
