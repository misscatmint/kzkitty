"""Slash commands, from a signed interaction to what Discord receives"""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from pydantic import JsonValue

import pytest
from aiohttp import web

from kzkitty.api.a2s import QueryAppID, QueryGame, QueryServer
from kzkitty.models import (Course, Game, Map, Mapper, Mode, Player,
                            Server)
from tests.a2s_server import A2SServer, run_a2s_server
from tests.discord import texts
from tests.rest_bot import (CALLER, COMMAND, DEFERRED, GUILD_ID, MESSAGE,
                            OTHER, Bot, Reply, User, run_bot)
from tests.web import fixture

_STEAMID64 = 76561198000000001
_OTHER_STEAMID64 = 76561198000000002

_CSGO_MAP = 'bkz_apricity_v3'
_CS2_MAP = 'kz_grotto'

_GLOBAL = 'https://kztimerglobal.com/api/v2.0'
_CSGO_RECORDS = f'{_GLOBAL}/records/top'
_CSGO_RANKS = f'{_GLOBAL}/player_ranks'
_CS2_RECORDS = 'https://api.cs2kz.org/records'
_CS2_SERVERS = 'https://api.cs2kz.org/servers'
_CS2_PLAYER = f'https://api.cs2kz.org/players/{_STEAMID64}'
_PROFILE = f'https://steamcommunity.com/profiles/{_STEAMID64}'
_CSGO_IMAGE = ('https://raw.githubusercontent.com/KZGlobalTeam/map-images/'
               f'public/webp/{_CSGO_MAP}.webp')
_PUBLIC_URL = 'https://kz.example'

async def _register(user: User=CALLER, steamid64: int=_STEAMID64,
                    mode: Mode=Mode.KZT) -> None:
    """Register a user"""
    await Player.create(user_id=user.id, steamid64=steamid64, mode=mode)

async def _add_csgo_map(name: str=_CSGO_MAP, map_id: int=200, tier: int=2,
                        vnl_tier: int=3) -> None:
    """Add a CS:GO map to the map database"""
    await Map.create(name=name, map_id=map_id, is_cs2=False, tier=tier,
                     pro_tier=tier, vnl_tier=vnl_tier, vnl_pro_tier=vnl_tier,
                     skz_possible=True)

async def _add_cs2_map(name: str=_CS2_MAP, map_id: int=2, tier: int=4,
                       vnl_tier: int=6) -> None:
    """Add a CS2 map with two courses to the map database"""
    await Map.create(name=name, map_id=map_id, is_cs2=True)
    for course_id, course in enumerate(['Main', 'Garden'], start=1):
        await Course.create(name=course, course_id=course_id, map_id=map_id,
                            tier=tier, pro_tier=tier, vnl_tier=vnl_tier,
                            vnl_pro_tier=vnl_tier)

def _serve_profile(bot: Bot, steamid64: int, name: str='Cat') -> None:
    """Serve a player's Steam profile"""
    bot.web.respond(f'https://steamcommunity.com/profiles/{steamid64}',
                    fixture('steam/profile.xml').replace('[Cat]', f'[{name}]'),
                    content_type='text/xml')

@asynccontextmanager
async def _running(mode: Mode | None=Mode.KZT, public_url: str | None=None
                   ) -> AsyncGenerator[Bot]:
    """Run the bot with a map per game, registering the caller in a mode"""
    async with run_bot(public_url) as bot:
        if mode is not None:
            await _register(mode=mode)
        await _add_csgo_map()
        await _add_cs2_map()
        for steamid64 in (_STEAMID64, _OTHER_STEAMID64):
            _serve_profile(bot, steamid64)
        yield bot

async def _add_server(address: str, server_id: int=GUILD_ID,
                      is_default: bool=False, game: Game=Game.CS2,
                      cs2_server_id: int | None=None,
                      preferred_mode: Mode | None=None,
                      name: str='Saved') -> None:
    """Save a server for a Discord server"""
    await Server.create(name=name, address=address, game=game,
                        location='Testville', server_id=server_id,
                        is_default=is_default, cs2_server_id=cs2_server_id,
                        preferred_mode=preferred_mode)

def _csgo_server() -> A2SServer:
    """Build a CS:GO game server"""
    return A2SServer(game=QueryGame.CSGO, app_id=QueryAppID.CSGO,
                     map=_CSGO_MAP)

def _serve_api_server(bot: Bot, port: int, connected: bool,
                      server_id: int=4) -> None:
    """List one local server in the CS2 API"""
    data: dict[str, list[dict[str, JsonValue]]] = json.loads(
        fixture('cs2kz/servers.json'))
    server = data['values'][1]
    server.update(id=server_id, host='127.0.0.1', port=port)
    if not connected:
        server['connection_info'] = None
    bot.web.respond_json(_CS2_SERVERS, {'values': [server]})

def _hold(bot: Bot, url: str, text: str, content_type: str) -> asyncio.Event:
    """Answer a URL only once the returned event is set"""
    release = asyncio.Event()

    async def handler(_: web.BaseRequest) -> web.Response:
        await release.wait()
        return web.Response(text=text, content_type=content_type)

    bot.web.handle(url, handler)
    return release

def _csgo_records(*names: str, **changes: JsonValue) -> str:
    """Join recorded CS:GO records, with fields of each changed"""
    records: list[dict[str, JsonValue]] = [
        record for name in names
        for record in json.loads(fixture(f'kztimerglobal/{name}.json'))]
    return json.dumps([{**record, **changes} for record in records])

def _cs2_records(name: str, **changes: JsonValue) -> str:
    """Get a recorded CS2 record response, with fields of the record changed"""
    data: dict[str, list[dict[str, JsonValue]]] = json.loads(
        fixture(f'cs2kz/{name}.json'))
    data['values'][0].update(changes)
    return json.dumps(data)

def _serve_places(bot: Bot) -> None:
    """Serve the leaderboard places of the recorded records"""
    bot.web.respond(f'{_GLOBAL}/records/place/14351549', '3')
    bot.web.respond(f'{_GLOBAL}/records/place/5015335', '101')

def _serve_wrs(bot: Bot, stage: str='0') -> None:
    """Serve a teleport and a pro world record"""
    for has_teleports, name in (('true', 'record_tp'),
                                ('false', 'record_pro')):
        bot.web.respond_query(
            _CSGO_RECORDS,
            {'map_name': _CSGO_MAP, 'stage': stage,
             'has_teleports': has_teleports},
            fixture(f'kztimerglobal/{name}.json'))

async def _mode(user: User=CALLER) -> Mode:
    """Get a user's saved mode"""
    return (await Player.get(user_id=user.id)).mode

def _assert_private(reply: Reply, text: str) -> None:
    """Check for a message that only the caller sees"""
    assert (reply.type, reply.text, reply.ephemeral) == (MESSAGE, text, True)

@pytest.mark.parametrize('mode', ['KZT', 'VNL (CS2)'])
async def test_register(mode: str) -> None:
    async with _running(mode=None) as bot:
        bot.web.respond('https://steamcommunity.com/id/cat',
                        fixture('steam/profile.xml'), content_type='text/xml')
        reply = await bot.command('register', {
            'profile': 'https://steamcommunity.com/id/cat', 'mode': mode})
        _assert_private(reply, 'Registered')
        player = await Player.get(user_id=CALLER.id)
        assert (player.steamid64, player.mode) == (_STEAMID64, mode)

async def test_register_again_replaces_settings() -> None:
    async with _running(mode=None) as bot:
        await _register(steamid64=_OTHER_STEAMID64)
        await bot.command('register', {
            'profile': _PROFILE, 'mode': 'SKZ'})
        player = await Player.get()
        assert (player.steamid64, player.mode) == (_STEAMID64, Mode.SKZ)

async def test_unregister() -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64)
        _assert_private(await bot.command('unregister'), 'Unregistered')
        assert [p.user_id for p in await Player.all()] == [OTHER.id]

async def test_mode_is_shown_and_set() -> None:
    async with _running() as bot:
        _assert_private(await bot.command('mode'), 'Mode set to KZT')
        _assert_private(await bot.command('mode', {'mode': 'CKZ'}),
                        'Mode set to CKZ')
        assert await _mode() == Mode.CKZ
        _assert_private(await bot.command('mode'), 'Mode set to CKZ')

@pytest.mark.parametrize(('command', 'options'), [
    ('unregister', {}),
    ('mode', {}),
    ('pb', {'map': _CSGO_MAP}),
    ('latest', {}),
    ('profile', {}),
])
async def test_not_registered(command: str, options: dict[str, str]) -> None:
    async with _running(mode=None) as bot:
        _assert_private(await bot.command(command, options), 'Not registered')

@pytest.mark.parametrize(('command', 'options'), [
    ('pb', {'map': _CSGO_MAP}),
    ('latest', {}),
    ('profile', {}),
])
async def test_player_not_registered(command: str,
                                     options: dict[str, str]) -> None:
    async with _running() as bot:
        _assert_private(await bot.command(command, options, player=OTHER),
                        'Not registered')

@pytest.mark.parametrize(('options', 'time', 'teleports', 'server'), [
    ({}, '2:49.422 (#3)', None, 'catgirl galaxy'),
    ({'type': 'any'}, '2:49.422 (#3)', None, 'catgirl galaxy'),
    ({'type': 'PRO'}, '2:49.422 (#3)', None, 'catgirl galaxy'),
    ({'type': 'TP'}, '2:59.953', 5, 'cat paradise'),
])
async def test_pb(options: dict[str, str], time: str, teleports: int | None,
                  server: str) -> None:
    async with _running() as bot:
        bot.web.respond_query(
            _CSGO_RECORDS,
            {'steamid64': str(_STEAMID64), 'map_name': _CSGO_MAP,
             'stage': '0', 'modes_list_string': 'kz_timer'},
            _csgo_records('record_tp', 'record_pro'))
        _serve_places(bot)
        reply = await bot.command('pb', {'map': _CSGO_MAP, **options})
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        assert f'on [{_CSGO_MAP}](https://kzgo.eu/maps/' in reply.text
        assert '**Tier**: 2 · Easy (KZT)' in reply.text
        assert f'**Time**: {time}\n' in reply.text
        assert '**Points**: 1,000' in reply.text
        if teleports is None:
            assert 'Teleports' not in reply.text
        else:
            assert f'**Teleports**: {teleports}' in reply.text
        assert reply.text.endswith(f'on {server}')

async def test_pb_with_many_teleports() -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RECORDS,
                        _csgo_records('record_tp', teleports=1204))
        _serve_places(bot)
        reply = await bot.command('pb', {'map': _CSGO_MAP})
        assert '**Teleports**: 1,204\n' in reply.text

@pytest.mark.parametrize(('mode', 'option', 'api_mode', 'label'), [
    (Mode.SKZ, {}, 'kz_simple', 'SKZ'),
    (Mode.KZT, {'mode': 'VNL (CSGO)'}, 'kz_vanilla', 'VNL'),
])
async def test_pb_in_csgo_mode(mode: Mode, option: dict[str, str],
                               api_mode: str, label: str) -> None:
    async with _running(mode=mode) as bot:
        bot.web.respond_query(_CSGO_RECORDS, {'modes_list_string': api_mode},
                              _csgo_records('record_pro'))
        reply = await bot.command('pb', {'map': _CSGO_MAP, **option})
        assert f'({label})' in reply.text

@pytest.mark.parametrize(('options', 'query', 'tier'), [
    ({}, {'mode': 'classic', 'course': 'Main'}, '(CKZ)'),
    ({'mode': 'VNL (CS2)', 'course': 'gard'},
     {'mode': 'vanilla', 'course': 'Garden'}, '6 · Very Hard (VNL)'),
    ({'type': 'TP'}, {'has_teleports': 'true'}, '(CKZ)'),
    ({'type': 'PRO'}, {'has_teleports': 'false'}, '(CKZ)'),
])
async def test_pb_on_cs2(options: dict[str, str], query: dict[str, str],
                         tier: str) -> None:
    async with _running(mode=Mode.CKZ) as bot:
        bot.web.respond_query(
            _CS2_RECORDS,
            {'player': str(_STEAMID64), 'map': _CS2_MAP, **query},
            fixture('cs2kz/record_pro.json'))
        reply = await bot.command('pb', {'map': _CS2_MAP, **options})
        assert '[Cat](https://cs2kz.org/profile/' in reply.text
        assert tier in reply.text
        assert '**Time**: 1:11.719 (#1)' in reply.text

@pytest.mark.parametrize(('record', 'tier'), [
    ('record_tp', '**Tier**: 3 · Medium'),
    ('record_pro', '**Tier**: 5 · Hard'),
])
async def test_pb_tier_of_run_type(record: str, tier: str) -> None:
    async with _running(mode=Mode.CKZ) as bot:
        await Map.create(name='kz_split', map_id=3, is_cs2=True)
        await Course.create(name='Main', course_id=1, map_id=3, tier=3,
                            pro_tier=5, vnl_tier=3, vnl_pro_tier=5)
        bot.web.respond(_CS2_RECORDS, fixture(f'cs2kz/{record}.json'))
        reply = await bot.command('pb', {'map': 'kz_split'})
        assert tier in reply.text

async def test_pb_rounds_points_down() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        bot.web.respond(_CS2_RECORDS,
                        _cs2_records('record_tp', nub_points=8999.9))
        reply = await bot.command('pb', {'map': _CS2_MAP})
        assert '**Points**: 8,999 :sparkles:' in reply.text

async def test_pb_of_bonus() -> None:
    async with _running() as bot:
        bot.web.respond_query(_CSGO_RECORDS, {'stage': '2'},
                              _csgo_records('record_pro'))
        reply = await bot.command('pb', {'map': _CSGO_MAP, 'bonus': 2})
        assert '**Bonus**: 2' in reply.text

async def test_pb_without_player_name_uses_discord_name() -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RECORDS,
                        _csgo_records('record_pro', player_name=None))
        reply = await bot.command('pb', {'map': _CSGO_MAP})
        assert f'[{CALLER.name}](' in reply.text

async def test_pb_of_another_player() -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64)
        bot.web.respond_query(_CSGO_RECORDS,
                              {'steamid64': str(_OTHER_STEAMID64)},
                              _csgo_records('record_tp'))
        reply = await bot.command('pb', {'map': _CSGO_MAP}, player=OTHER)
        assert '[Kitty](' in reply.text

async def test_pb_of_another_player_without_name() -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64)
        bot.web.respond(_CSGO_RECORDS,
                        _csgo_records('record_tp', player_name=None))
        reply = await bot.command('pb', {'map': _CSGO_MAP}, player=OTHER)
        assert f'[{OTHER.name}](' in reply.text

@pytest.mark.parametrize(('mode', 'map_name', 'records', 'label'), [
    (Mode.KZT, _CS2_MAP, _CS2_RECORDS, '(CKZ)'),
    (Mode.SKZ, _CS2_MAP, _CS2_RECORDS, '(CKZ)'),
    (Mode.CKZ, _CSGO_MAP, _CSGO_RECORDS, '(KZT)'),
    (Mode.VNL, _CS2_MAP, _CS2_RECORDS, '(VNL)'),
    (Mode.VNL2, _CSGO_MAP, _CSGO_RECORDS, '(VNL)'),
])
async def test_pb_falls_back_to_the_other_game(mode: Mode, map_name: str,
                                               records: str, label: str
                                               ) -> None:
    async with _running(mode=mode) as bot:
        bot.web.respond(f'{_GLOBAL}/maps/name/{_CS2_MAP}', 'null')
        bot.web.respond(records,
                        fixture('cs2kz/record_pro.json')
                        if records == _CS2_RECORDS
                        else _csgo_records('record_pro'))
        reply = await bot.command('pb', {'map': map_name})
        assert label in reply.text

@pytest.mark.parametrize('command', ['pb', 'map'])
@pytest.mark.parametrize(('mode', 'map_name', 'option', 'expected'), [
    (Mode.KZT, _CS2_MAP, {'course': 'Garden'}, '**Course**: Garden'),
    (Mode.CKZ, _CSGO_MAP, {'bonus': 2}, '**Bonus**: 2'),
])
async def test_falls_back_to_the_game_with_the_option(
        command: str, mode: Mode, map_name: str,
        option: dict[str, str | int], expected: str) -> None:
    async with _running(mode=mode) as bot:
        bot.web.respond(f'{_GLOBAL}/maps/name/{_CS2_MAP}', 'null')
        bot.web.respond(_CS2_RECORDS, fixture('cs2kz/record_pro.json'))
        bot.web.respond(_CSGO_RECORDS, _csgo_records('record_pro'))
        reply = await bot.command(command, {'map': map_name, **option})
        assert expected in reply.text

@pytest.mark.parametrize(('command', 'mode', 'map_name'), [
    ('pb', 'KZT', _CS2_MAP),
    ('map', 'CKZ', _CSGO_MAP),
])
async def test_no_game_fallback_for_given_mode(command: str, mode: str,
                                               map_name: str) -> None:
    async with _running() as bot:
        bot.web.respond(f'{_GLOBAL}/maps/name/{_CS2_MAP}', 'null')
        reply = await bot.command(command, {'map': map_name, 'mode': mode})
        _assert_private(reply, 'Map not found')

@pytest.mark.parametrize(('teleports', 'expected'), [
    ({}, '2:49.422'),
    ({'type': 'TP'}, '2:59.953'),
])
async def test_latest(teleports: dict[str, str], expected: str) -> None:
    async with _running() as bot:
        for has_teleports, names in ((None, ('record_tp', 'record_pro')),
                                     ('true', ('record_tp',))):
            bot.web.respond_query(
                _CSGO_RECORDS,
                {'steamid64': str(_STEAMID64), 'stage': '0',
                 'has_teleports': has_teleports},
                _csgo_records(*names))
        _serve_places(bot)
        reply = await bot.command('latest', teleports)
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        assert f'**Time**: {expected}' in reply.text

@pytest.mark.parametrize(('mode', 'option', 'api_mode'), [
    (Mode.CKZ, {}, 'classic'),
    (Mode.KZT, {'mode': 'VNL (CS2)'}, 'vanilla'),
])
async def test_latest_on_cs2(mode: Mode, option: dict[str, str],
                             api_mode: str) -> None:
    async with _running(mode=mode) as bot:
        await _register(OTHER, _OTHER_STEAMID64, mode)
        bot.web.respond_query(
            _CS2_RECORDS,
            {'player': str(_OTHER_STEAMID64), 'mode': api_mode},
            _cs2_records('record_tp'))
        reply = await bot.command('latest', option, player=OTHER)
        assert f'on [{_CS2_MAP}](' in reply.text
        assert '**Teleports**: 2' in reply.text

async def test_recent() -> None:
    async with _running() as bot:
        name = 'House Of Climb 24/7 |FastDL|'
        bot.web.respond_query(
            _CSGO_RECORDS, {'steamid64': str(_STEAMID64), 'stage': '0',
                            'has_teleports': None},
            json.dumps([*json.loads(_csgo_records('record_tp', points=899)),
                        *json.loads(_csgo_records('record_pro',
                                                  server_name=name))]))
        reply = await bot.command('recent')
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        url = f'https://kzgo.eu/maps/{_CSGO_MAP}?kzt'
        title, pro, tp = texts(reply.data)
        assert title == ('## [Cat](https://kzgo.eu/players/'
                         "76561198000000001?kzt)'s recent runs (KZT)")
        assert re.fullmatch(
            re.escape(f'**[{_CSGO_MAP}]({url})**\n'
                      '-# Tier 2 · Easy\n'
                      '-# 2:49.422 · PRO · 1,000 pts :trophy:\n-# ')
            + r'<t:\d+:R> on House Of Climb 24\\/7 \\\|FastDL\\\|', pro)
        assert '-# 2:59.953 · 5 TPs · 899 pts :sparkles:\n' in tp
        assert tp.endswith(' on cat paradise')

async def test_recent_on_cs2() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        await _register(OTHER, _OTHER_STEAMID64, Mode.CKZ)
        bot.web.respond_query(
            _CS2_RECORDS,
            {'player': str(_OTHER_STEAMID64), 'mode': 'vanilla',
             'has_teleports': 'true', 'limit': '5'},
            _cs2_records('record_tp', course={'name': 'Garden'}))
        reply = await bot.command(
            'recent', {'mode': 'VNL (CS2)', 'type': 'TP'}, player=OTHER)
        assert "'s recent TP runs (CS2 VNL)\n" in reply.text
        assert '-# Garden · Tier 6 · Very Hard\n' in reply.text
        assert '· 2 TPs · 9,462 pts :fire:\n' in reply.text

@pytest.mark.parametrize(('teleports', 'expected'), [
    (0, 'PRO'), (1, '1 TP'), (1204, '1,204 TPs'),
])
async def test_recent_teleports(teleports: int, expected: str) -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RECORDS,
                        _csgo_records('record_tp', teleports=teleports))
        reply = await bot.command('recent')
        assert f' · {expected} · ' in reply.text

@pytest.mark.parametrize(('option', 'title', 'accent_color'), [
    ({}, 'recent runs (KZT)', 0xcccccc),
    ({'type': 'TP'}, 'recent TP runs (KZT)', 0xffa500),
    ({'type': 'PRO'}, 'recent PRO runs (KZT)', 0x1e90ff),
])
async def test_recent_of_type(option: dict[str, str], title: str,
                              accent_color: int) -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RECORDS, _csgo_records('record_tp'))
        reply = await bot.command('recent', option)
        assert title in reply.text
        components = reply.data['components']
        assert isinstance(components, list)
        container = components[0]
        assert isinstance(container, dict)
        assert container.get('accent_color') == accent_color

@pytest.mark.parametrize(('command', 'mode', 'records', 'empty'), [
    ('pb', Mode.KZT, _CSGO_RECORDS, '[]'),
    ('pb', Mode.CKZ, _CS2_RECORDS, '{"values": []}'),
    ('latest', Mode.KZT, _CSGO_RECORDS, '[]'),
    ('latest', Mode.CKZ, _CS2_RECORDS, '{"values": []}'),
    ('recent', Mode.KZT, _CSGO_RECORDS, '[]'),
    ('recent', Mode.CKZ, _CS2_RECORDS, '{"values": []}'),
])
async def test_no_times_found(command: str, mode: Mode, records: str,
                              empty: str) -> None:
    async with _running(mode=mode) as bot:
        bot.web.respond(records, empty)
        map_name = _CSGO_MAP if mode == Mode.KZT else _CS2_MAP
        options = {'map': map_name} if command == 'pb' else {}
        _assert_private(await bot.command(command, options), 'No times found')

@pytest.mark.parametrize(('mode', 'option', 'tier', 'url'), [
    (None, {}, '2 · Easy (KZT)', f'https://kzgo.eu/maps/{_CSGO_MAP}?kzt'),
    (Mode.SKZ, {}, '(SKZ)', f'https://kzgo.eu/maps/{_CSGO_MAP}?skz'),
    (Mode.SKZ, {'mode': 'VNL (CSGO)'}, '3 · Medium (VNL)',
     f'https://vnlkz.com/#/map/{_CSGO_MAP}'),
])
async def test_map(mode: Mode | None, option: dict[str, str], tier: str,
                   url: str) -> None:
    async with _running(mode=mode) as bot:
        _serve_wrs(bot)
        reply = await bot.command('map', {'map': _CSGO_MAP, **option})
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        assert f'## [{_CSGO_MAP}]({url})' in reply.text
        assert tier in reply.text
        assert re.search(
            r'\*\*TP WR\*\*: 2:59\.953 by \[Kitty\]\(.+\) '
            r'on <t:\d+:d> \(5 TPs\)\n'
            r'\*\*PRO WR\*\*: 2:49\.422 by \[Cat\]\(.+\) '
            r'on <t:\d+:d>\n', reply.text)

@pytest.mark.parametrize(('mappers', 'expected'), [
    ([], None),
    ([('a_b', None)], r'a\_b'),
    ([('Cat', _STEAMID64), ('Kitty', None)], f'[Cat]({_PROFILE}), Kitty'),
    ([(c, None) for c in 'abcdefg'], 'a, b, c, d, e, f, g'),
])
async def test_map_mappers(mappers: list[tuple[str, int | None]],
                           expected: str | None) -> None:
    async with _running() as bot:
        _serve_wrs(bot)
        for name, steamid64 in mappers:
            await Mapper.create(map_id=200, is_cs2=False, course_id=0,
                                name=name, steamid64=steamid64)
        reply = await bot.command('map', {'map': _CSGO_MAP})
        if expected is None:
            assert 'Made by' not in reply.text
        else:
            assert f'\n**Made by**: {expected}\n**Tier**' in reply.text

async def _add_mapper(name: str, map_id: int=200, course_id: int=0,
                      steamid64: int | None=None, is_cs2: bool=False) -> None:
    """Add a mapper of a course to the map database"""
    await Mapper.create(map_id=map_id, is_cs2=is_cs2, course_id=course_id,
                        name=name, steamid64=steamid64)

async def test_mapper() -> None:
    async with _running() as bot:
        await _add_csgo_map('kz_hard', 201, tier=6)
        await _add_csgo_map('kz_easy', 202)
        await _add_mapper('Cat', 200, steamid64=_STEAMID64)
        await _add_mapper('Cat', 200, 1, steamid64=_STEAMID64)
        await _add_mapper('Cat', 201, steamid64=_STEAMID64)
        await _add_mapper('Cat', 202, 1, steamid64=_STEAMID64)
        await _add_mapper('Cat', 202, 3, steamid64=_STEAMID64)
        await _add_mapper('Mo_g', 2, 2, steamid64=_STEAMID64, is_cs2=True)
        await _add_mapper('Kitty', 202)
        reply = await bot.command('mapper', {'name': 'cat'})
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        kzgo = 'https://kzgo.eu/maps'
        assert reply.text == (
            f'## [Cat]({_PROFILE})\n'
            '-# Also listed as Mo\\_g\n'
            '**CSGO** · 3 maps\n'
            f'**Tier 2**: [{_CSGO_MAP}]({kzgo}/{_CSGO_MAP}?kzt)\n'
            f'**Tier 6**: [kz_hard]({kzgo}/kz_hard?kzt)\n'
            f'**Unranked**: [kz_easy]({kzgo}/kz_easy?kzt&bonus=1) '
            '(bonus 1), '
            f'[kz_easy]({kzgo}/kz_easy?kzt&bonus=3) (bonus 3)\n'
            '**CS2** · 1 map\n'
            '**Tier 4**: [kz_grotto]'
            '(https://cs2kz.org/maps/kz_grotto?course=Garden) (Garden)')

@pytest.mark.parametrize(('name', 'steamid64', 'alias'), [
    ('C5', 76561198311393574, 'Kahelsey'),
    ('Daniel_Lyness', None, 'XenoX'),
])
async def test_mapper_alias(name: str, steamid64: int | None, alias: str
                            ) -> None:
    async with _running() as bot:
        if steamid64 is not None:
            _serve_profile(bot, steamid64)
        await _add_mapper(name, steamid64=steamid64)
        reply = await bot.command('mapper', {'name': alias.upper()})
        assert f'\n-# Also listed as {alias}\n' in reply.text
        assert await bot.autocomplete_choices('mapper', 'name', alias) == {
            f'{alias} (1 map)': str(steamid64 or name)}

async def test_mapper_of_main_cs2_course() -> None:
    async with _running() as bot:
        await _add_mapper('Cat', 2, 1, is_cs2=True)
        await _add_mapper('Cat', 2, 2, is_cs2=True)
        reply = await bot.command('mapper', {'name': 'Cat'})
        assert reply.text == (
            '## Cat\n**CS2** · 1 map\n'
            '**Tier 4**: [kz_grotto](https://cs2kz.org/maps/kz_grotto)')

async def test_mapper_images() -> None:
    async with _running() as bot:
        await _add_mapper('Cat', 2, 2, is_cs2=True)
        for map_id in range(300, 307):
            await _add_csgo_map(f'kz_map_{map_id}', map_id)
            await _add_mapper('Cat', map_id)
        reply = await bot.command('mapper', {'name': 'Cat'})
        images = re.findall(r'public/webp/([^"]+)\.webp',
                            json.dumps(reply.data))
        assert images == ['full/kz_grotto/2', 'kz_map_306', 'kz_map_305',
                          'kz_map_304', 'kz_map_303', 'kz_map_302']

async def test_mapper_with_too_many_maps_for_links() -> None:
    async with _running() as bot:
        for map_id in range(300, 400):
            await _add_csgo_map(f'kz_map_{map_id}', map_id)
            await _add_mapper('Cat', map_id)
        reply = await bot.command('mapper', {'name': 'Cat'})
        assert '**CSGO** · 100 maps' in reply.text
        assert 'https://' not in reply.text
        assert reply.text.endswith(r', kz\_map\_399')

@pytest.mark.parametrize(('name', 'expected'), [
    ('Cat', '## Cat\n'),
    (' CATTY ', '## Catty\n'),
    ('itt', '## Kitty\n'),
    (str(_STEAMID64), f'## [Dog]({_PROFILE})\n'),
])
async def test_mapper_search(name: str, expected: str) -> None:
    async with _running() as bot:
        for mapper in ('Cat', 'Catty', 'Kitty'):
            await _add_mapper(mapper)
        await _add_mapper('Dog', steamid64=_STEAMID64)
        await _add_mapper('Dog', steamid64=_OTHER_STEAMID64)
        reply = await bot.command('mapper', {'name': name})
        assert reply.text.startswith(expected)

@pytest.mark.parametrize(('name', 'expected'), [
    ('bird', 'Mapper not found'),
    ('dog', ('Multiple mappers found, choose one from the suggestions: '
             'Dog, Dog')),
    ('cat', 'More than 10 mappers found'),
])
async def test_mapper_refuses(name: str, expected: str) -> None:
    async with _running() as bot:
        for number in range(11):
            await _add_mapper(f'Cat{number}')
        await _add_mapper('Dog', steamid64=_STEAMID64)
        await _add_mapper('Dog', steamid64=_OTHER_STEAMID64)
        _assert_private(await bot.command('mapper', {'name': name}), expected)

@pytest.mark.parametrize(('value', 'expected'), [
    ('', [str(_STEAMID64), 'Dog', 'Kitty']),
    ('IT', ['Kitty']),
    ('mog', [str(_STEAMID64)]),
    ('bird', []),
])
async def test_autocomplete_mapper(value: str, expected: list[str]) -> None:
    async with _running() as bot:
        await _add_mapper('Kitty')
        await _add_mapper('Dog')
        await _add_mapper('Cat', steamid64=_STEAMID64)
        await _add_mapper('Mog', 2, 1, steamid64=_STEAMID64, is_cs2=True)
        assert await bot.autocomplete('mapper', 'name', value) == expected

async def test_autocomplete_mappers_with_the_same_name() -> None:
    async with _running() as bot:
        await _add_mapper('Dog', 200, steamid64=_STEAMID64)
        await _add_mapper('Dog', 2, 1, steamid64=_STEAMID64, is_cs2=True)
        await _add_mapper('Dog', 200, steamid64=_OTHER_STEAMID64)
        await _add_mapper('Dog', 200)
        assert await bot.autocomplete_choices('mapper', 'name', 'dog') == {
            'Dog (2 maps)': str(_STEAMID64),
            'Dog (1 map)': str(_OTHER_STEAMID64),
            'Dog (1 map, Dog)': 'Dog'}

async def test_map_in_both_games_without_registering() -> None:
    async with _running(mode=None) as bot:
        await _add_csgo_map(_CS2_MAP, 1)
        reply = await bot.command('map', {'map': _CS2_MAP})
        assert '(KZT)' in reply.text

@pytest.mark.parametrize(('mode', 'options', 'site', 'shown_mode'), [
    (Mode.KZT, {'map': 'kz_grotto (CS2)'}, 'cs2kz.org', 'CKZ'),
    (Mode.VNL, {'map': 'KZ_Grotto (cs2)'}, 'cs2kz.org', 'VNL'),
    (Mode.CKZ, {'map': 'kz_grotto (CSGO)'}, 'kzgo.eu', 'KZT'),
    (Mode.CKZ, {'map': 'kz_grotto (CS2)'}, 'cs2kz.org', 'CKZ'),
    (Mode.CKZ, {'map': 'kz_grotto (CS2)', 'mode': Mode.SKZ}, 'kzgo.eu', 'SKZ'),
])
async def test_map_in_chosen_game(mode: Mode, options: dict[str, str],
                                  site: str, shown_mode: str) -> None:
    async with _running(mode=mode) as bot:
        await _add_csgo_map(_CS2_MAP, 1)
        reply = await bot.command('map', options)
        assert f'## [kz_grotto](https://{site}/maps/kz_grotto' in reply.text
        assert f'({shown_mode})' in reply.text

@pytest.mark.parametrize('mode', [Mode.KZT, Mode.CKZ])
async def test_map_with_exclamation_mark(mode: Mode) -> None:
    async with _running(mode=mode) as bot:
        await _add_csgo_map('kz_wow!', 201)
        reply = await bot.command('map', {'map': 'kz_wow!'})
        assert ('## [kz_wow!](https://kzgo.eu/maps/kz_wow%21?kzt)'
                in reply.text)

async def test_map_of_bonus() -> None:
    async with _running() as bot:
        _serve_wrs(bot, stage='2')
        reply = await bot.command('map', {'map': 'apricity', 'bonus': 2})
        assert '**Bonus**: 2' in reply.text
        assert 'Tier' not in reply.text
        assert '**PRO WR**: 2:49.422' in reply.text

@pytest.mark.parametrize(('response', 'expected'), [
    ('[]', '(none)'),
    ('', '(unknown)'),
])
async def test_map_without_records(response: str, expected: str) -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RECORDS, response,
                        status=200 if response else 503)
        reply = await bot.command('map', {'map': _CSGO_MAP})
        assert f'**TP WR**: {expected}\n**PRO WR**: {expected}' in reply.text

async def test_map_of_cs2_course() -> None:
    async with _running() as bot:
        bot.web.respond(f'{_GLOBAL}/maps/name/{_CS2_MAP}', 'null')
        bot.web.respond_query(_CS2_RECORDS, {'course': 'Garden'},
                              fixture('cs2kz/record_pro.json'))
        reply = await bot.command('map', {'map': _CS2_MAP,
                                          'course': 'Garden'})
        assert '**Course**: Garden' in reply.text
        assert '4 · Advanced (CKZ)' in reply.text
        assert re.search(
            r'\*\*WR\*\*: 1:11\.719 by \[Cat\]\(.+\) '
            r'on <t:\d+:d> \(PRO\)\n', reply.text)

@pytest.mark.parametrize(('mode', 'name', 'tiers', 'expected'), [
    (Mode.KZT, 'vnl_map', (2, 3), '3 · Medium (VNL)'),
    (Mode.VNL, 'kz_hard', (2, 10), '2 · Easy (KZT)'),
    (Mode.VNL, 'kz_hard', (2, 3), '3 · Medium (VNL)'),
])
async def test_map_impossible_in_own_mode(mode: Mode, name: str,
                                          tiers: tuple[int, int],
                                          expected: str) -> None:
    async with _running(mode=mode) as bot:
        await _add_csgo_map(name, 1, tier=tiers[0], vnl_tier=tiers[1])
        reply = await bot.command('map', {'map': name})
        assert expected in reply.text

@pytest.mark.parametrize(('option', 'expected'), [
    ({}, '2 · Easy (VNL)'),
    ({'mode': 'CKZ'}, '10 · Impossible (CKZ)'),
])
async def test_map_impossible_on_cs2(option: dict[str, str],
                                     expected: str) -> None:
    async with _running(mode=Mode.CKZ) as bot:
        await _add_cs2_map('kz_hard', 3, tier=10, vnl_tier=2)
        reply = await bot.command('map', {'map': 'kz_hard', **option})
        assert expected in reply.text

async def test_map_impossible_in_both_modes_keeps_own() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        await _add_cs2_map('kz_hard', 3, tier=10, vnl_tier=10)
        reply = await bot.command('map', {'map': 'kz_hard'})
        assert '10 · Impossible (CKZ)' in reply.text

@pytest.mark.parametrize('command', ['map', 'pb'])
async def test_map_not_found(command: str) -> None:
    async with _running() as bot:
        bot.web.respond(f'{_GLOBAL}/maps/name/kz_nothing', 'null')
        reply = await bot.command(command, {'map': 'kz_nothing'})
        _assert_private(reply, 'Map not found')

@pytest.mark.parametrize(('count', 'expected'), [
    (10, 'Multiple maps found: ' + ', '.join(f'kz_x{i:02}'
                                             for i in range(10))),
    (11, 'More than 10 maps found'),
])
async def test_ambiguous_map(count: int, expected: str) -> None:
    async with _running() as bot:
        for i in reversed(range(count)):
            await _add_csgo_map(f'kz_x{i:02}', i + 1)
        _assert_private(await bot.command('map', {'map': 'kz_x'}), expected)

@pytest.mark.parametrize(('mode', 'map_name', 'option', 'expected'), [
    (Mode.KZT, _CSGO_MAP, {'course': 'Main'},
     "Courses aren't supported on CS:GO. Did you mean to specify a bonus?"),
    (Mode.CKZ, _CS2_MAP, {'bonus': 1},
     "Bonuses aren't supported on CS2. Did you mean to specify a course?"),
])
async def test_option_of_the_other_game(mode: Mode, map_name: str,
                                        option: dict[str, str | int],
                                        expected: str) -> None:
    async with _running(mode=mode) as bot:
        reply = await bot.command('map', {'map': map_name, **option})
        _assert_private(reply, expected)

@pytest.mark.parametrize(('option', 'url', 'mode'), [
    ({}, 'https://kzgo.eu/players/76561198000000001?kzt', 'KZT'),
    ({'mode': 'VNL (CSGO)'}, 'https://vnlkz.com/#/stats/76561198000000001',
     'VNL (CSGO)'),
])
async def test_profile(option: dict[str, str], url: str, mode: str) -> None:
    async with _running() as bot:
        bot.web.respond_query(
            _CSGO_RANKS, {'steamid64s': str(_STEAMID64)},
            fixture('kztimerglobal/player_ranks.json'))
        reply = await bot.command('profile', option)
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        assert f'## [Cat]({url})' in reply.text
        assert f'**Mode**: {mode}\n' in reply.text
        assert '**Rank**: Legend' in reply.text
        assert '**Points**: 1,589,672' in reply.text
        assert '**Average**: 893' in reply.text

async def test_profile_completions() -> None:
    async with _running() as bot:
        for map_id in range(1, 12):
            await _add_csgo_map(f'kz_{map_id}', map_id, tier=1)
        bot.web.respond_query(
            _CSGO_RANKS, {'steamid64s': str(_STEAMID64)},
            fixture('kztimerglobal/player_ranks.json'))
        pro_points = [1000, 999, 900, 899, 800, 799, 605, 605, 605, 605, 605]
        pros = [record for map_id, points in enumerate(pro_points, start=1)
                for record in json.loads(_csgo_records(
                    'record_pro', map_id=map_id, points=points))]
        query = {'steamid64': str(_STEAMID64), 'stage': '0'}
        bot.web.respond_query(
            _CSGO_RECORDS, {**query, 'has_teleports': 'true'},
            _csgo_records('record_tp', map_id=1, points=90))
        bot.web.respond_query(_CSGO_RECORDS,
                              {**query, 'has_teleports': 'false'},
                              json.dumps(pros))
        reply = await bot.command('profile')
        assert ('-# **TP** · 1/12 · 90 pts · 90 avg\n'
                f'-# `T1` ` 1/11` \U0001f7e9{'\u2b1b' * 9} ` 90 avg`\n'
                f'-# `T2` `  0/1` {'\u2b1b' * 10} `  0 avg`\n'
                '-# **PRO** · 11/12 · 8,422 pts · 765 avg\n'
                '-# :first_place: WRs: 1 · :fire: 900+: 2 · '
                ':sparkles: 800+: 2\n'
                f'-# `T1` `11/11` {'\U0001f7e9' * 10} `765 avg`\n'
                f'-# `T2` `  0/1` {'\u2b1b' * 10} `  0 avg`') in reply.text

async def test_profile_completions_on_cs2() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        for tier in (7, 8):
            await Course.create(name=f'T{tier}', course_id=tier, map_id=2,
                                tier=tier, pro_tier=tier, state='ranked')
        runs = [run for name, points in (('T7', 500.9), ('T8', 9000.9))
                for run in json.loads(_cs2_records(
                    'record_tp', course={'name': name},
                    nub_points=points))['values']]
        bot.web.respond_query(_CS2_RECORDS, {'has_teleports': None},
                              json.dumps({'values': runs}))
        bot.web.respond_query(_CS2_RECORDS, {'has_teleports': 'false'},
                              '{"values": []}')
        reply = await bot.command('profile')
        assert ('-# **Overall** · 2/2 · 4,750 avg\n'
                '-# :first_place: WRs: 0 · :fire: 9,000+: 1 · '
                ':sparkles: 8,000+: 0\n'
                f'-# `T7` `1/1` {'\U0001f7e5' * 10} ` 500 avg`\n'
                f'-# `T8` `1/1` {'\U0001f7ea' * 10} `9000 avg`') in reply.text

async def test_profile_without_completions() -> None:
    async with _running() as bot:
        bot.web.respond(_CSGO_RANKS, fixture('kztimerglobal/player_ranks.json'))
        bot.web.respond(_CSGO_RECORDS, status=503)
        reply = await bot.command('profile')
        assert '**Points**: 1,589,672' in reply.text
        assert 'avg' not in reply.text

async def test_profile_on_cs2() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        bot.web.respond(_CS2_PLAYER, fixture('cs2kz/player.json'))
        reply = await bot.command('profile')
        assert '**Mode**: CKZ\n**Rank**: Legend\n' in reply.text
        assert '**Points**: 38,598' in reply.text
        assert 'Average' not in reply.text

async def test_profile_of_another_player() -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64, Mode.VNL2)
        _serve_profile(bot, _OTHER_STEAMID64, 'Kitty')
        reply = await bot.command('profile', player=OTHER)
        assert '## [Kitty](' in reply.text
        assert '**Mode**: VNL (CS2)\n**Rank**: Unknown' in reply.text

async def test_profile_without_steam_uses_discord_name() -> None:
    async with _running(mode=Mode.CKZ) as bot:
        bot.web.respond(_PROFILE, status=503)
        reply = await bot.command('profile')
        assert f'## [{CALLER.name}](' in reply.text

async def test_profile_of_another_player_without_steam() -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64, Mode.CKZ)
        bot.web.respond(f'https://steamcommunity.com/profiles/'
                        f'{_OTHER_STEAMID64}', status=503)
        reply = await bot.command('profile', player=OTHER)
        assert f'## [{OTHER.name}](' in reply.text

@pytest.mark.parametrize(('profile', 'text', 'status', 'expected'), [
    (_PROFILE, fixture('steam/not_found.xml'), 200,
     'Steam profile not found'),
    ('https://example.com/id/cat', '', 200, 'Invalid Steam profile URL'),
    (_PROFILE, '', 503, "Couldn't access Steam API"),
])
async def test_register_errors(profile: str, text: str, status: int,
                               expected: str) -> None:
    async with _running(mode=None) as bot:
        bot.web.respond(_PROFILE, text, status, content_type='text/xml')
        reply = await bot.command('register', {'profile': profile,
                                               'mode': 'KZT'})
        _assert_private(reply, expected)
        assert await Player.all() == []

@pytest.mark.parametrize(('command', 'mode', 'options', 'url'), [
    ('pb', Mode.KZT, {'map': _CSGO_MAP}, _CSGO_RECORDS),
    ('pb', Mode.CKZ, {'map': _CS2_MAP}, _CS2_RECORDS),
    ('latest', Mode.KZT, {}, _CSGO_RECORDS),
    ('latest', Mode.CKZ, {}, _CS2_RECORDS),
    ('recent', Mode.KZT, {}, _CSGO_RECORDS),
    ('profile', Mode.KZT, {}, _CSGO_RANKS),
    ('map', Mode.KZT, {'map': 'kz_nothing', 'mode': 'KZT'},
     f'{_GLOBAL}/maps/name/kz_nothing'),
])
async def test_global_api_unavailable(command: str, mode: Mode,
                                      options: dict[str, str],
                                      url: str) -> None:
    async with _running(mode=mode) as bot:
        bot.web.respond(url, status=503)
        _assert_private(await bot.command(command, options),
                        "Couldn't access global API")

async def test_only_friendly_error_is_sent() -> None:
    async with _running() as bot:
        followups = bot.followups()
        bot.web.respond(_CSGO_RANKS, status=503)
        await bot.command('profile')
        followup = asyncio.create_task(followups.get())
        done, _ = await asyncio.wait([followup], timeout=0.5)
        followup.cancel()
        assert not done

async def test_reply_only_links_to_images() -> None:
    async with _running() as bot:
        _serve_wrs(bot)
        reply = await bot.command('map', {'map': _CSGO_MAP})
        assert _CSGO_IMAGE in json.dumps(reply.data)
        assert _CSGO_IMAGE not in [url for _, url in bot.web.requests]

async def test_slow_replies_are_deferred() -> None:
    async with _running() as bot:
        profile = _hold(bot, 'https://steamcommunity.com/id/cat',
                        fixture('steam/profile.xml'), 'text/xml')
        records = _hold(bot, _CSGO_RECORDS, '[]', 'application/json')
        register_followups = bot.followups('register')
        pb_followups = bot.followups('pb')

        register, pb = await asyncio.gather(
            bot.command('register',
                        {'profile': 'https://steamcommunity.com/id/cat',
                         'mode': 'SKZ'}, interaction='register'),
            bot.command('pb', {'map': _CSGO_MAP}, interaction='pb'))
        assert (register.type, register.ephemeral) == (DEFERRED, True)
        assert (pb.type, pb.ephemeral) == (DEFERRED, False)

        profile.set()
        records.set()
        async with asyncio.timeout(5):
            assert (await register_followups.get()).text == 'Registered'
            assert (await pb_followups.get()).text == 'No times found'
        assert await _mode() == Mode.SKZ

async def test_survives_refused_deferred_replies() -> None:
    async with _running() as bot:
        records = _hold(bot, _CSGO_RECORDS, '[]', 'application/json')
        forbidden = bot.followups('forbidden', status=403)
        not_found = bot.followups('not_found', status=404)

        replies = await asyncio.gather(*(
            bot.command('pb', {'map': _CSGO_MAP}, interaction=name)
            for name in ('forbidden', 'not_found')))
        assert [r.type for r in replies] == [DEFERRED, DEFERRED]

        records.set()
        async with asyncio.timeout(5):
            assert (await forbidden.get()).text == 'No times found'
            assert (await not_found.get()).text == 'No times found'
        _assert_private(await bot.command('mode'), 'Mode set to KZT')

async def test_rejects_bad_signature() -> None:
    async with _running() as bot:
        status, _ = await bot.post(COMMAND, 'unregister', [], signed=False)
        assert status == 400
        assert await Player.exists(user_id=CALLER.id)

@pytest.mark.parametrize(('value', 'expected'), [
    ('zzz', []),
    ('gr', ['kz_grotto (CSGO)', 'kz_grotto (CS2)', 'kz_grove (CS2)']),
    ('GRO', ['kz_grotto (CSGO)', 'kz_grotto (CS2)', 'kz_grove (CS2)']),
    ('kz_grove (CKZ T4)', ['kz_grove (CS2)']),
    ('apr', [f'{_CSGO_MAP} (CSGO)']),
])
async def test_autocomplete_map(value: str, expected: list[str]) -> None:
    async with _running() as bot:
        await _add_cs2_map('kz_grove', 3)
        await _add_csgo_map(_CS2_MAP, 1)
        assert await bot.autocomplete('map', 'map', value) == expected

@pytest.mark.parametrize(('value', 'expected'), [
    ('', ['kz_grove (CS2)', 'kz_grotto (CS2)', 'kz_new (CSGO)',
          f'{_CSGO_MAP} (CSGO)']),
    ('KZ', ['kz_grove (CS2)', 'kz_grotto (CS2)', 'kz_new (CSGO)',
            f'{_CSGO_MAP} (CSGO)']),
    ('bkz_', [f'{_CSGO_MAP} (CSGO)']),
])
async def test_autocomplete_newest_maps(value: str,
                                        expected: list[str]) -> None:
    async with _running(mode=Mode.CKZ) as bot:
        await _add_cs2_map('kz_grove', 3)
        await _add_csgo_map('kz_new', 201)
        assert await bot.autocomplete('map', 'map', value) == expected

@pytest.mark.parametrize(('options', 'expected'), [
    ({'mode': Mode.CKZ}, ['kz_grotto (T4)']),
    ({'mode': Mode.VNL2}, ['kz_grotto (T6)']),
    ({'mode': Mode.KZT}, ['kz_grove (T2)']),
    ({'mode': Mode.SKZ}, ['kz_grove (T2)']),
    ({'mode': Mode.VNL}, ['kz_grove (T3)']),
    ({'mode': 'C'}, ['kz_grotto (CKZ T4)', 'kz_grove (T2)']),
    ({'course': 'Main'}, ['kz_grotto (CKZ T4)']),
    ({'bonus': '1'}, ['kz_grove (T2)']),
    ({'player': str(OTHER.id)}, ['kz_grotto (T6)', 'kz_grove (CSGO VNL T3)']),
    ({'player': 'cat'}, ['kz_grotto (CKZ T4)', 'kz_grove (T2)']),
])
async def test_autocomplete_map_for_options(options: dict[str, str],
                                            expected: list[str]) -> None:
    async with _running() as bot:
        await _register(OTHER, _OTHER_STEAMID64, Mode.VNL2)
        await _add_csgo_map('kz_grove', 201)
        assert list(await bot.autocomplete_choices('pb', 'map', 'gro', options)
                    ) == expected

@pytest.mark.parametrize(('mode', 'expected'), [
    (Mode.KZT, {'kz_grotto (T2)': 'kz_grotto (CSGO)',
                'kz_grotto (CKZ T4)': 'kz_grotto (CS2)'}),
    (Mode.VNL2, {'kz_grotto (T6)': 'kz_grotto (CS2)',
                 'kz_grotto (CSGO VNL T3)': 'kz_grotto (CSGO)'}),
    (Mode.VNL, {'kz_grotto (T3)': 'kz_grotto (CSGO)',
                'kz_grotto (CS2 VNL T6)': 'kz_grotto (CS2)'}),
    (None, {'kz_grotto (T2)': 'kz_grotto (CSGO)',
            'kz_grotto (CKZ T4)': 'kz_grotto (CS2)'}),
])
async def test_autocomplete_map_in_both_games(mode: Mode | None,
                                              expected: dict[str, str]
                                              ) -> None:
    async with _running(mode=mode) as bot:
        await _add_csgo_map(_CS2_MAP, 1)
        choices = await bot.autocomplete_choices('map', 'map', 'gro')
        assert list(choices.items()) == list(expected.items())

@pytest.mark.parametrize(('mode', 'options', 'expected'), [
    (Mode.VNL, {}, ['kz_hard (KZT T2)', 'kz_harder (CKZ T4)']),
    (Mode.VNL2, {}, ['kz_hard (KZT T2)', 'kz_harder (CKZ T4)']),
    (Mode.KZT, {'mode': Mode.VNL}, ['kz_hard (T10)']),
])
async def test_autocomplete_impossible_map(mode: Mode, options: dict[str, str],
                                           expected: list[str]) -> None:
    async with _running(mode=mode) as bot:
        await _add_csgo_map('kz_hard', 201, vnl_tier=10)
        await _add_cs2_map('kz_harder', 3, vnl_tier=10)
        assert list(await bot.autocomplete_choices('map', 'map', 'hard',
                                                   options)) == expected

async def test_autocomplete_map_with_different_tiers() -> None:
    async with _running() as bot:
        await Map.filter(name=_CSGO_MAP).update(pro_tier=3)
        assert list(await bot.autocomplete_choices('map', 'map', 'apricity')
                    ) == [f'{_CSGO_MAP} (T2/T3)']

@pytest.mark.parametrize('mode', [Mode.VNL, Mode.VNL2])
async def test_autocomplete_impossible_course(mode: Mode) -> None:
    async with _running(mode=mode) as bot:
        await Course.filter(name='Garden').update(vnl_tier=10, vnl_pro_tier=10)
        assert await bot.autocomplete_choices(
            'map', 'course', '', {'map': 'kz_grotto (CS2)'}) == {
                'Garden (CKZ T4)': 'Garden', 'Main (T6)': 'Main'}
        # Only the course's name is searched, unless it was already picked.
        assert await bot.autocomplete('map', 'course', 'ckz',
                                      {'map': _CS2_MAP}) == []
        assert await bot.autocomplete('map', 'course', 'Garden (CKZ T4)',
                                      {'map': _CS2_MAP}) == ['Garden']

@pytest.mark.parametrize(('map_name', 'value', 'expected'), [
    ('KZ_Grotto', '', ['Garden', 'Main']),
    (_CS2_MAP, 'gar', ['Garden']),
    ('kz_grotto (CS2)', '', ['Garden', 'Main']),
    ('kz_grotto (CSGO)', '', []),
    (_CSGO_MAP, '', []),
    ('', '', []),
])
async def test_autocomplete_course(map_name: str, value: str,
                                   expected: list[str]) -> None:
    async with _running() as bot:
        assert await bot.autocomplete('map', 'course', value,
                                      {'map': map_name}) == expected

@pytest.mark.parametrize('value', ['ПУТЬ', 'пут', 'STRASSE'])
async def test_autocomplete_course_ignores_case(value: str) -> None:
    async with _running() as bot:
        await Course.create(name='Путь Straße', course_id=3, map_id=2)
        assert await bot.autocomplete('map', 'course', value,
                                      {'map': _CS2_MAP}) == ['Путь Straße']

@pytest.mark.parametrize(('options', 'expected'), [
    ({'mode': Mode.VNL2}, ['Garden', 'Main']),
    ({'mode': Mode.KZT}, []),
    ({'bonus': '1'}, []),
])
async def test_autocomplete_course_for_options(options: dict[str, str],
                                               expected: list[str]) -> None:
    async with _running() as bot:
        assert await bot.autocomplete('map', 'course', '',
                                      {'map': _CS2_MAP, **options}) == expected

async def test_autocomplete_course_without_map() -> None:
    async with _running() as bot:
        assert await bot.autocomplete('pb', 'course', '') == []

@pytest.mark.parametrize(('value', 'expected'), [
    ('', ['z.example', 'a.example:27016', 'b.example']),
    ('B.', ['b.example']),
    ('путь', ['a.example:27016']),
    ('Climb (b.example)', ['b.example']),
    ('bird', []),
])
async def test_autocomplete_address(value: str,
                                    expected: list[str]) -> None:
    async with _running() as bot:
        await _add_server('b.example', name='Climb')
        await _add_server('a.example:27016', name='Путь')
        await _add_server('z.example', is_default=True)
        await _add_server('c.example', server_id=8)
        assert (await bot.autocomplete('server', 'address', value)
                == expected)

async def test_autocomplete_address_with_long_name() -> None:
    async with _running() as bot:
        await _add_server('a.example', name='a' * 255)
        await _add_server('b.example', is_default=True)
        assert await bot.autocomplete_choices('server', 'address', '') == {
            'Saved (b.example, default)': 'b.example',
            f'{'a' * 60} (a.example)': 'a.example'}

async def test_server_default() -> None:
    async with (_running() as bot,
                run_a2s_server(A2SServer(name='Fun',
                                         players=[('cat', 90.0)])) as game):
        await _add_server('127.0.0.1:1', server_id=8, is_default=True)
        await _add_server('127.0.0.1:2')
        await _add_server(game.address, is_default=True)
        reply = await bot.command('server')
        assert (reply.type, reply.ephemeral) == (MESSAGE, False)
        assert f'## Fun (CS2)\n\n**IP**: {game.address} (Testville)' in (
            reply.text)
        assert ('**Map**: [kz_grotto](https://cs2kz.org/maps/kz_grotto) '
                '(CKZ T4)') in reply.text
        assert '**Players**: 1/10\n- cat (1:30)' in reply.text
        assert reply.text.endswith('-# CS2 API ✅')
        assert '<t:' not in reply.text
        assert 'steam' not in reply.text

@pytest.mark.parametrize(('connected', 'status'), [
    (True, 'Global ☑️'),
    (False, 'Global ❌'),
])
@pytest.mark.parametrize('saved_id', [None, 4])
async def test_server_connection_to_api(connected: bool, status: str,
                                        saved_id: int | None) -> None:
    async with _running() as bot, run_a2s_server(A2SServer()) as game:
        await _add_server(game.address, cs2_server_id=saved_id)
        # A saved ID is enough to find the server, whatever its address.
        _serve_api_server(bot, game.port if saved_id is None else 1,
                          connected)
        reply = await bot.command('server', {'address': game.address})
        assert reply.text.endswith(f'-# {status} · CS2 API ✅')

@pytest.mark.parametrize(('command', 'limit'), [('mode', 10), ('server', 5)])
async def test_cooldown(command: str, limit: int) -> None:
    async with _running() as bot:
        for _ in range(limit):
            reply = await bot.command(command)
            assert 'Too many commands' not in reply.text
        reply = await bot.command(command)
        assert reply.ephemeral
        assert re.fullmatch(r'Too many commands, try again in \d+s',
                            reply.text)

async def test_server_cooldown_leaves_other_commands() -> None:
    async with _running() as bot:
        replies = [await bot.command('server') for _ in range(6)]
        assert 'Too many commands' in replies[-1].text
        reply = await bot.command('mode')
        assert 'Too many commands' not in reply.text

async def test_reuses_recent_map_and_profile_results() -> None:
    async with _running() as bot:
        _serve_wrs(bot)
        bot.web.respond(_CSGO_RANKS,
                        fixture('kztimerglobal/player_ranks.json'))
        bot.web.respond_query(_CSGO_RECORDS, {'steamid64': str(_STEAMID64)},
                              '[]')
        commands: list[tuple[str, dict[str, str]]] = [
            ('map', {'map': _CSGO_MAP}), ('profile', {})]
        replies = [await bot.command(name, options)
                   for name, options in commands * 2]
        assert replies[:2] == replies[2:]
        urls = [url for _, url in bot.web.requests]
        # The WRs and the player's PBs, with a TP and a PRO request each
        assert urls.count(_CSGO_RECORDS) == 4
        assert urls.count(_CSGO_RANKS) == 1
        assert urls.count(_PROFILE) == 1

async def test_server_with_saved_id_when_api_is_down() -> None:
    async with _running() as bot, run_a2s_server(A2SServer()) as game:
        await _add_server(game.address, cs2_server_id=4)
        bot.web.respond('https://api.cs2kz.org/maps', status=503)
        reply = await bot.command('server', {'address': game.address})
        assert reply.text.endswith('-# Global ❌ · CS2 API ❌')

async def test_server_by_address_not_in_database() -> None:
    async with _running() as bot, run_a2s_server(A2SServer()) as game:
        await _add_server(game.address, server_id=8)
        reply = await bot.command('server', {'address': game.address})
        assert f'**IP**: {game.address}\n' in reply.text
        assert reply.text.endswith('-# CS2 API ✅')

@pytest.mark.parametrize('by_address', [False, True])
async def test_server_in_preferred_mode(by_address: bool) -> None:
    async with _running() as bot, run_a2s_server(A2SServer()) as game:
        await _add_server(game.address, is_default=True,
                          preferred_mode=Mode.VNL2)
        options = {'address': game.address} if by_address else {}
        reply = await bot.command('server', options)
        assert '(VNL T6)' in reply.text

async def test_server_on_csgo() -> None:
    async with _running() as bot, run_a2s_server(_csgo_server()) as game:
        reply = await bot.command('server', {'address': game.address})
        assert '## Test server (CSGO)' in reply.text
        assert '(KZT T2)' in reply.text
        assert reply.text.endswith('-# CSGO API ✅')
        assert 'Global' not in reply.text

@pytest.mark.parametrize('csgo', [False, True])
async def test_server_connect_link(csgo: bool) -> None:
    server = _csgo_server() if csgo else A2SServer()
    async with (_running(public_url=_PUBLIC_URL) as bot,
                run_a2s_server(server) as game):
        await _add_server(game.address)
        reply = await bot.command('server', {'address': game.address})
        link = f'{_PUBLIC_URL}/connect/{game.address}'
        assert f'**IP**: [{game.address}]({link}) (Testville)' in reply.text
        assert ("*If CSGO isn't already open" in reply.text) == csgo

@pytest.mark.parametrize('in_dm', [False, True])
async def test_server_connect_link_if_saved_elsewhere(in_dm: bool) -> None:
    async with (_running(public_url=_PUBLIC_URL) as bot,
                run_a2s_server(A2SServer()) as game):
        await _add_server(game.address, server_id=8)
        bot.in_dm = in_dm
        reply = await bot.command('server', {'address': game.address})
        link = f'{_PUBLIC_URL}/connect/{game.address}'
        assert f'**IP**: [{game.address}]({link})\n' in reply.text

async def test_server_saves_query_for_connect_link() -> None:
    async with _running() as bot, run_a2s_server(_csgo_server()) as game:
        await _add_server(game.address)
        await _add_server(game.address, server_id=8)
        await bot.command('server', {'address': game.address})
        db_servers = await Server.all()
        assert len(db_servers) == 2
        for db_server in db_servers:
            assert db_server.last_query is not None
            server = QueryServer.from_dict(db_server.last_query)
            assert server.connect_url() == (
                f'steam://run/4465480//+connect%20{game.address}')

async def test_server_without_connect_link_if_not_saved() -> None:
    async with (_running(public_url=_PUBLIC_URL) as bot,
                run_a2s_server(_csgo_server()) as game):
        reply = await bot.command('server', {'address': game.address})
        assert _PUBLIC_URL not in reply.text
        assert "CSGO isn't already open" not in reply.text

async def test_no_default_server() -> None:
    async with _running() as bot:
        await _add_server('a.example')
        _assert_private(await bot.command('server'), 'No default server')

async def test_server_invalid_address() -> None:
    async with _running() as bot:
        _assert_private(await bot.command('server', {'address': 'a b'}),
                        'Invalid address')

async def test_server_timed_out() -> None:
    async with (_running() as bot,
                run_a2s_server(A2SServer(is_up=False)) as game):
        _assert_private(
            await bot.command('server', {'address': game.address}),
            'Server query timed out')

async def test_registration_applies_in_dms() -> None:
    async with _running(mode=None) as bot:
        await bot.command('register', {'profile': _PROFILE, 'mode': 'SKZ'})
        bot.in_dm = True
        _assert_private(await bot.command('mode'), 'Mode set to SKZ')
        await bot.command('register', {
            'profile': _PROFILE, 'mode': 'VNL (CSGO)'})
        bot.in_dm = False
        _assert_private(await bot.command('mode'), 'Mode set to VNL (CSGO)')
        bot.in_dm = True
        _assert_private(await bot.command('unregister'), 'Unregistered')
        assert await Player.all() == []

@pytest.mark.parametrize('player', [None, OTHER])
async def test_pb_in_dm(player: User | None) -> None:
    async with _running() as bot:
        bot.in_dm = True
        await _register(OTHER, _OTHER_STEAMID64)
        steamid64 = _STEAMID64 if player is None else _OTHER_STEAMID64
        bot.web.respond_query(_CSGO_RECORDS, {'steamid64': str(steamid64)},
                              _csgo_records('record_pro', player_name=None))
        _serve_places(bot)
        reply = await bot.command('pb', {'map': _CSGO_MAP}, player=player)
        assert f'[{(player or CALLER).name}](' in reply.text

async def test_server_in_dm() -> None:
    async with (_running() as bot,
                run_a2s_server(A2SServer(name='Fun')) as game):
        await _add_server('a.example', is_default=True)
        bot.in_dm = True
        assert await bot.autocomplete('server', 'address', '') == []
        _assert_private(await bot.command('server'), 'No default server')
        reply = await bot.command('server', {'address': game.address})
        assert '## Fun (CS2)' in reply.text
