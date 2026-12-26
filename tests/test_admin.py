"""The /setup commands, from a signed interaction to what Discord receives"""

import json
from typing import TYPE_CHECKING

import pytest

from kzkitty.api.a2s import QueryAppID, QueryGame
from kzkitty.models import Game, Mode, Server
from tests.a2s_server import A2SServer, run_a2s_server
from tests.rest_bot import GUILD_ID, MESSAGE, Bot, Reply, run_bot
from tests.web import fixture
if TYPE_CHECKING:
    from pydantic import JsonValue

_SERVERS_URL = 'https://api.cs2kz.org/servers'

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

async def test_add_server_finds_cs2_server_id() -> None:
    async with run_bot() as bot, run_a2s_server(A2SServer()) as game:
        servers: dict[str, list[dict[str, JsonValue]]] = json.loads(
            fixture('cs2kz/servers.json'))
        server = next(s for s in servers['values'] if s['id'] == 4)
        server.update(host='127.0.0.1', port=game.port)
        bot.web.respond_json(_SERVERS_URL, {'values': [server]})
        await bot.setup('add-server', {'address': game.address})
        assert (await Server.get()).cs2_server_id == 4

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
            "Couldn't access global API")
        assert await Server.all().count() == 0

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
