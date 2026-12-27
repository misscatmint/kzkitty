"""The CS2KZ API client"""

import json
from contextlib import asynccontextmanager
from dataclasses import astuple
from datetime import datetime, timedelta, UTC
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from pydantic import JsonValue

import pytest

from kzkitty.api.kz._base import (APIDataError, APIHTTPError, APIMap,
                                  APIMapAmbiguousError, APIMapError,
                                  APIMapNotFoundError, APIMapper, Rank,
                                  Server)
from kzkitty.api.kz.cs2 import CS2API
from kzkitty.models import Course, Map, Mapper, Mode, Type
from tests.db import open_db
from tests.fake_dns import fake_dns
from tests.web import FakeWeb, fixture, run_fake_web

_MAPS_URL = 'https://api.cs2kz.org/maps'
_MAP_URL = 'https://api.cs2kz.org/maps/kz_grotto'
_RECORDS_URL = 'https://api.cs2kz.org/records'
_SERVERS_URL = 'https://api.cs2kz.org/servers'
_STEAMID64 = 76561198000000001
_PLAYER_URL = f'https://api.cs2kz.org/players/{_STEAMID64}'
_THUMBNAIL_URL = ('https://raw.githubusercontent.com/jonahbearde/'
                  'cs2kz-workshop-images/main/images/kz_grotto.jpg')

@asynccontextmanager
async def _running(timeout: int | None=None
                   ) -> AsyncGenerator[tuple[CS2API, FakeWeb]]:
    """Set up a client with an empty map database"""
    async with run_fake_web() as web, open_db():
        api = CS2API(timeout=timeout)
        try:
            yield api, web
        finally:
            await api.close()

async def _add_map(name: str='kz_grotto', map_id: int=2) -> None:
    """Add a map with two courses, with tiers unlike the API fixture's"""
    await Map.create(name=name, map_id=map_id, is_cs2=True)
    await Course.create(name='Main', course_id=1, map_id=map_id, tier=4,
                        pro_tier=5, vnl_tier=6, vnl_pro_tier=7)
    await Course.create(name='Main Extra', course_id=2, map_id=map_id,
                        tier=9, pro_tier=10, vnl_tier=8, vnl_pro_tier=9)

def _api_map(mode: Mode=Mode.CKZ, course: str | None='Main') -> APIMap:
    """Build the map that records are looked up for"""
    return APIMap(name='kz_grotto', mode=mode, bonus=None, course=course,
                  is_main_course=True,
                  tier=2, tier_name='Easy', pro_tier=3,
                  pro_tier_name='Medium', max_tier=10, mappers=(),
                  impossible=False,
                  has_tp_wrs=False, url='', thumbnail_url='')

def _records(name: str, **changes: JsonValue) -> str:
    """Get a recorded record response, with fields of the record changed"""
    data: dict[str, list[dict[str, JsonValue]]] = json.loads(
        fixture(f'cs2kz/{name}.json'))
    data['values'][0].update(changes)
    return json.dumps(data)

@pytest.mark.parametrize(('status', 'expected'), [(200, True), (503, False)])
async def test_is_up(status: int, expected: bool) -> None:
    async with _running() as (api, web):
        web.respond(_MAPS_URL, '{}', status)
        assert await api.is_up() is expected

async def test_is_not_up_when_unreachable() -> None:
    async with _running() as (api, _):
        del fake_dns().https_ports['api.cs2kz.org']
        assert await api.is_up() is False

async def test_get_servers() -> None:
    async with _running() as (api, web):
        web.respond(_SERVERS_URL, fixture('cs2kz/servers.json'))
        assert await api.get_servers() == [
            Server(2, '79.127.234.193', 26689, False),
            Server(4, 'eu.femboykz.com', 27015, True),
            Server(5, 'eu.femboykz.com', 27016, True),
        ]

@pytest.mark.parametrize(('mode', 'tier', 'pro_tier', 'url'), [
    (Mode.CKZ, (4, 'Advanced'), (5, 'Hard'),
     'https://cs2kz.org/maps/kz_grotto'),
    (Mode.VNL2, (6, 'Very Hard'), (7, 'Extreme'),
     'https://cs2kz.org/maps/kz_grotto?mode=vanilla'),
])
async def test_get_map_from_database(mode: Mode, tier: tuple[int, str],
                                     pro_tier: tuple[int, str], url: str
                                     ) -> None:
    async with _running() as (api, web):
        await _add_map()
        assert await api.get_map('KZ_Grotto', mode) == APIMap(
            name='kz_grotto', mode=mode, bonus=None, course='Main',
            is_main_course=True,
            tier=tier[0], tier_name=tier[1], pro_tier=pro_tier[0],
            pro_tier_name=pro_tier[1], max_tier=10, mappers=(),
            impossible=False,
            has_tp_wrs=False, url=url,
            thumbnail_url=('https://raw.githubusercontent.com/KZGlobalTeam/'
                           'cs2kz-images/public/webp/full/kz_grotto/1.webp'))
        assert web.requests == []

@pytest.mark.parametrize(('course', 'expected', 'number'), [
    ('MAIN', 'Main', 1),
    ('main extra', 'Main Extra', 2),
    ('extra', 'Main Extra', 2),
    ('ai', 'Main', 1),
])
async def test_get_map_course_from_database(course: str, expected: str,
                                            number: int) -> None:
    async with _running() as (api, web):
        await _add_map()
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course=course)
        assert api_map.course == expected
        assert api_map.thumbnail_url.endswith(f'/{number}.webp')
        assert web.requests == []

@pytest.mark.parametrize(('mode', 'tiers', 'url'), [
    (Mode.CKZ, (2, 'Easy', 3, 'Medium'), 'https://cs2kz.org/maps/kz_grotto'),
    (Mode.VNL2, (3, 'Medium', 4, 'Advanced'),
     'https://cs2kz.org/maps/kz_grotto?mode=vanilla'),
])
async def test_get_map_from_api(mode: Mode, tiers: tuple[int, str, int, str],
                                url: str) -> None:
    async with _running() as (api, web):
        web.respond(_MAP_URL, fixture('cs2kz/map_kz_grotto.json'))
        api_map = await api.get_map('kz_grotto', mode)
        assert (api_map.tier, api_map.tier_name, api_map.pro_tier,
                api_map.pro_tier_name) == tiers
        assert (api_map.name, api_map.course, api_map.impossible,
                api_map.url) == ('kz_grotto', 'Main', False, url)
        assert api_map.thumbnail_url.endswith('/kz_grotto/1.webp')

@pytest.mark.parametrize(('course', 'expected', 'number', 'query'), [
    ('GARDEN', 'Garden', 2, 'Garden'),
    ('backyard', "word's backyard", 3, 'word%27s+backyard'),
    ('grotto', 'Old grotto (hard)', 4, 'Old+grotto+%28hard%29'),
])
async def test_get_map_course_from_api(course: str, expected: str,
                                       number: int, query: str) -> None:
    async with _running() as (api, web):
        web.respond(_MAP_URL, fixture('cs2kz/map_kz_grotto.json'))
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course=course)
        assert api_map.course == expected
        assert api_map.url.endswith(f'/kz_grotto?course={query}')
        assert api_map.thumbnail_url.endswith(f'/{number}.webp')

async def test_get_maps_by() -> None:
    async with _running() as (api, web):
        await _add_map('kz_old', 1)
        await _add_map('kz_main', 2)
        await _add_map('kz_new', 3)
        for map_id, course_id, name in ((1, 2, 'Cat'), (2, 1, 'Cat'),
                                        (2, 2, 'Kitty'), (3, 1, 'Dog'),
                                        (3, 2, 'Cat')):
            await Mapper.create(map_id=map_id, is_cs2=True, name=name,
                                course_id=course_id,
                                steamid64=None if name == 'Dog' else 1)
        await Mapper.create(map_id=3, is_cs2=False, name='Cat', course_id=0,
                            steamid64=1)
        maps = await api.get_maps_by(APIMapper('Cat', 1), Mode.CKZ)
        assert [(m.name, m.course, m.is_main_course, m.tier)
                for m in maps] == [('kz_new', 'Main Extra', False, 9),
                                   ('kz_main', 'Main', True, 4),
                                   ('kz_old', 'Main Extra', False, 9)]
        assert web.requests == []

async def test_get_map_course_ignores_case() -> None:
    async with _running() as (api, _):
        await _add_map()
        await Course.create(name='Straße', course_id=3, map_id=2)
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course='STRASSE')
        assert api_map.course == 'Straße'

async def test_get_map_prefers_exact_course_name_from_api() -> None:
    data: dict[str, JsonValue] = json.loads(
        fixture('cs2kz/map_kz_grotto.json'))
    courses = data['courses']
    assert isinstance(courses, list)
    main = courses[0]
    assert isinstance(main, dict)
    courses.insert(0, main | {'name': 'Main Extra'})
    async with _running() as (api, web):
        web.respond_json(_MAP_URL, data)
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course='main')
        assert api_map.course == 'Main'

async def test_get_map_prefers_exact_course_name_from_database() -> None:
    async with _running() as (api, _):
        await Map.create(name='kz_grotto', map_id=2, is_cs2=True)
        await Course.create(name='Main Extra', course_id=1, map_id=2)
        await Course.create(name='Main', course_id=2, map_id=2)
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course='main')
        assert api_map.course == 'Main'

async def test_get_map_asks_api_for_course_missing_from_database() -> None:
    async with _running() as (api, web):
        await _add_map()
        web.respond(_MAP_URL, fixture('cs2kz/map_kz_grotto.json'))
        api_map = await api.get_map('kz_grotto', Mode.CKZ, course='garden')
        assert api_map.course == 'Garden'

@pytest.mark.parametrize(('tier', 'pro_tier', 'impossible'), [
    (8, 9, False),
    (9, 8, False),
    (9, 9, True),
    (None, 9, None),
])
async def test_get_map_impossible(tier: int | None, pro_tier: int,
                                  impossible: bool | None) -> None:
    async with _running() as (api, _):
        await Map.create(name='kz_hard', map_id=3, is_cs2=True)
        await Course.create(name='Main', course_id=1, map_id=3, tier=tier,
                            pro_tier=pro_tier)
        api_map = await api.get_map('kz_hard', Mode.CKZ)
        assert api_map.impossible is impossible
        assert (api_map.tier_name == 'Unknown') is (tier is None)

async def test_get_map_searches_database() -> None:
    async with _running() as (api, web):
        await _add_map()
        api_map = await api.get_map('grot', Mode.CKZ, search=True)
        assert api_map.name == 'kz_grotto'
        with pytest.raises(APIMapNotFoundError):
            await api.get_map('grot', Mode.CKZ)
        assert web.requests == [('GET', f'{_MAPS_URL}/grot')]

        await _add_map('kz_grotesque', 3)
        with pytest.raises(APIMapAmbiguousError) as e:
            await api.get_map('grot', Mode.CKZ, search=True)
        assert {m.name for m in e.value.db_maps} == {'kz_grotto',
                                                     'kz_grotesque'}

async def test_get_map_ignores_csgo_maps() -> None:
    async with _running() as (api, _):
        await Map.create(name='kz_grotto', map_id=2, is_cs2=False)
        with pytest.raises(APIMapNotFoundError):
            await api.get_map('kz_grotto', Mode.CKZ, search=True)

async def test_get_map_uses_api_name() -> None:
    async with _running() as (api, web):
        web.respond(f'{_MAPS_URL}/KZ_Grotto',
                    fixture('cs2kz/map_kz_grotto.json'))
        api_map = await api.get_map('KZ_Grotto', Mode.CKZ)
        assert api_map.name == 'kz_grotto'

@pytest.mark.parametrize(('name', 'course', 'bonus', 'message'), [
    ('kz grotto', None, None, 'Invalid map name'),
    ('../servers', None, None, 'Invalid map name'),
    ('kz_grotto', None, 1, "Bonuses aren't supported"),
    ('kz_grotto', 'attic', None, 'Map course not found'),
])
async def test_get_map_refuses(name: str, course: str | None,
                               bonus: int | None, message: str) -> None:
    async with _running() as (api, web):
        web.respond(_MAP_URL, fixture('cs2kz/map_kz_grotto.json'))
        with pytest.raises(APIMapError, match=message):
            await api.get_map(name, Mode.CKZ, course=course, bonus=bonus)

async def test_get_map_without_courses() -> None:
    data: dict[str, JsonValue] = json.loads(
        fixture('cs2kz/map_kz_grotto.json'))
    async with _running() as (api, web):
        web.respond_json(_MAP_URL, data | {'courses': []})
        with pytest.raises(APIMapError, match='Map has no courses'):
            await api.get_map('kz_grotto', Mode.CKZ)

@pytest.mark.parametrize('bonus', [None, 1])
async def test_get_map_not_found(bonus: int | None) -> None:
    async with _running() as (api, _):
        with pytest.raises(APIMapNotFoundError):
            await api.get_map('kz_missing', Mode.CKZ, bonus=bonus)

@pytest.mark.parametrize(('mode', 'tp_type', 'has_teleports'), [
    (Mode.CKZ, Type.ANY, None),
    (Mode.CKZ, Type.TP, 'true'),
    (Mode.VNL2, Type.PRO, 'false'),
])
async def test_get_pb(mode: Mode, tp_type: Type,
                      has_teleports: str | None) -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {
            'mode': 'classic' if mode == Mode.CKZ else 'vanilla',
            'top': 'true', 'limit': '1', 'player': str(_STEAMID64),
            'map': 'kz_grotto', 'course': 'Main',
            'has_teleports': has_teleports,
        }, fixture('cs2kz/record_tp.json'))
        api_map = _api_map(mode)
        pb = await api.get_pb(_STEAMID64, api_map, tp_type)
        assert pb is not None
        assert pb.id == 0x0194f101_2660_7202_9914_53f44a695daa
        assert pb.steamid64 == 76561198000000002
        assert pb.player_name == 'Kitty'
        assert pb.player_url == f'https://cs2kz.org/profile/{pb.steamid64}'
        assert pb.map is api_map
        assert pb.time == timedelta(seconds=78.765625)
        assert (pb.teleports, pb.points, pb.point_scale, pb.place) == (
            2, 9462.150353191433, 10000, 11)
        assert pb.date == datetime(2025, 2, 10, 17, 56, 12, tzinfo=UTC)
        assert pb.server == 'BounceHouse'

@pytest.mark.parametrize(('steam_id', 'steamid64'), [
    ('STEAM_1:0:19867137', 76561198000000002),
    ('STEAM_1:1:19867136', 76561198000000001),
])
async def test_get_pb_converts_steam_id(steam_id: str,
                                        steamid64: int) -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, _records(
            'record_tp', player={'id': steam_id, 'name': 'Kitty'}))
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert pb.steamid64 == steamid64

async def test_get_pb_of_pro_run_uses_pro_rank() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, _records('record_pro', nub_rank=7,
                                           nub_points=5.0))
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert (pb.teleports, pb.points, pb.place) == (0, 10000, 1)

async def test_get_pb_without_record() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, '{"values": []}')
        assert await api.get_pb(_STEAMID64, _api_map()) is None

@pytest.mark.parametrize('text', [
    _records('record_tp', player={'id': 'STEAM_1', 'name': 'Kitty'}),
    _records('record_tp', player={'id': 'STEAM_1:0:x', 'name': 'Kitty'}),
    _records('record_tp', nub_rank=None),
    _records('record_tp', nub_points=None),
])
async def test_get_pb_rejects_bad_record(text: str) -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, text)
        with pytest.raises(APIDataError):
            await api.get_pb(_STEAMID64, _api_map())

async def test_get_pb_rejects_map_without_course() -> None:
    async with _running() as (api, web):
        with pytest.raises(APIDataError):
            await api.get_pb(_STEAMID64, _api_map(course=None))
        assert web.requests == []

@pytest.mark.parametrize(('tp_type', 'has_teleports'), [
    (Type.ANY, None),
    (Type.TP, 'true'),
    (Type.PRO, 'false'),
])
async def test_get_latest(tp_type: Type, has_teleports: str | None) -> None:
    async with _running() as (api, web):
        await _add_map()
        web.respond_query(_RECORDS_URL, {
            'mode': 'vanilla', 'top': 'true', 'limit': '1',
            'player': str(_STEAMID64), 'map': None, 'course': None,
            'has_teleports': has_teleports, 'sort_by': 'submission-date',
            'sort_order': 'descending',
        }, _records('record_tp', course={'name': 'Main Extra'}))
        pb = await api.get_latest(_STEAMID64, Mode.VNL2, tp_type)
        assert pb is not None
        assert (pb.map.name, pb.map.course, pb.map.mode, pb.map.tier) == (
            'kz_grotto', 'Main Extra', Mode.VNL2, 8)

async def test_get_recent() -> None:
    async with _running() as (api, web):
        await _add_map()
        values = [json.loads(text)['values'][0] for text in (
            _records('record_pro', course={'name': 'Main Extra'}),
            _records('record_tp'))]
        web.respond_query(_RECORDS_URL, {
            'mode': 'classic', 'top': 'true', 'limit': '3',
            'player': str(_STEAMID64), 'has_teleports': None,
            'sort_by': 'submission-date', 'sort_order': 'descending',
        }, json.dumps({'values': values}))
        pbs = await api.get_recent(_STEAMID64, Mode.CKZ, 3)
        assert [(pb.map.course, pb.teleports, pb.place) for pb in pbs] == [
            ('Main Extra', 0, 1), ('Main', 2, 11)]

async def test_get_latest_without_record() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, '{"values": []}')
        assert await api.get_latest(_STEAMID64, Mode.CKZ) is None

def _wr_query(has_teleports: str | None) -> dict[str, str | None]:
    """Get the query for a world record of the test map"""
    return {'mode': 'classic', 'top': 'true', 'limit': '1', 'player': None,
            'map': 'kz_grotto', 'course': 'Main', 'sort_by': 'time',
            'sort_order': 'ascending', 'has_teleports': has_teleports}

async def test_get_wrs_with_pro_overall_record() -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, _wr_query(None),
                          fixture('cs2kz/record_pro.json'))
        [wr] = await api.get_wrs(_api_map())
        assert (wr.player_name, wr.teleports, wr.place) == ('Cat', 0, 1)
        assert len(web.requests) == 1

async def test_get_wrs_with_tp_overall_record() -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, _wr_query(None),
                          fixture('cs2kz/record_tp.json'))
        web.respond_query(_RECORDS_URL, _wr_query('false'),
                          fixture('cs2kz/record_pro.json'))
        wrs = await api.get_wrs(_api_map())
        assert [(wr.player_name, wr.teleports, wr.place) for wr in wrs] == [
            ('Kitty', 2, 11), ('Cat', 0, 1)]

async def test_get_wrs_without_pro_record() -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, _wr_query(None),
                          fixture('cs2kz/record_tp.json'))
        web.respond_query(_RECORDS_URL, _wr_query('false'), '{"values": []}')
        [wr] = await api.get_wrs(_api_map())
        assert wr.player_name == 'Kitty'

async def test_get_wrs_without_records() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, '{"values": []}')
        assert await api.get_wrs(_api_map()) == []

@pytest.mark.parametrize(('mode', 'rating', 'rank'), [
    (Mode.CKZ, -1.0, Rank.NEW),
    (Mode.CKZ, 0.0, Rank.BEGINNER),
    (Mode.CKZ, 4999.9, Rank.BEGINNER),
    (Mode.CKZ, 5000.0, Rank.CASUAL),
    (Mode.CKZ, 10000.0, Rank.REGULAR),
    (Mode.CKZ, 15000.0, Rank.SKILLED),
    (Mode.CKZ, 20000.0, Rank.EXPERT),
    (Mode.CKZ, 25000.0, Rank.SEMIPRO),
    (Mode.CKZ, 30000.0, Rank.PRO),
    (Mode.CKZ, 35000.0, Rank.MASTER),
    (Mode.CKZ, 37500.0, Rank.LEGEND),
    (Mode.VNL2, 15000.0, Rank.SKILLED),
])
async def test_get_profile(mode: Mode, rating: float, rank: Rank) -> None:
    data: dict[str, JsonValue] = json.loads(fixture('cs2kz/player.json'))
    data['ckz_rating' if mode == Mode.CKZ else 'vnl_rating'] = rating
    async with _running() as (api, web):
        web.respond_json(_PLAYER_URL, data)
        profile = await api.get_profile(_STEAMID64, mode)
        assert (profile.name, profile.mode, profile.rank, profile.points,
                profile.average) == ('Cat', mode, rank, rating, None)
        assert profile.url == f'https://cs2kz.org/profile/{_STEAMID64}'

@pytest.mark.parametrize(('mode', 'expected'), [
    (Mode.CKZ, [(2, 'Main', 4, 5)]),
    (Mode.VNL2, [(2, 'Main Extra', 8, 9)]),
])
async def test_get_courses(mode: Mode,
                           expected: list[tuple[int, str, int, int]]) -> None:
    async with _running() as (api, web):
        await _add_map()
        await Course.filter(name='Main').update(state='ranked',
                                                vnl_state='unranked')
        await Course.filter(name='Main Extra').update(state='unranked',
                                                      vnl_state='ranked')
        assert [astuple(c) for c in await api.get_courses(mode)] == expected
        assert web.requests == []

@pytest.mark.parametrize(('tp_type', 'has_teleports', 'points'), [
    (Type.ANY, None, 9000.5),
    (Type.TP, 'true', 9000.5),
    (Type.PRO, 'false', 7000.5),
])
@pytest.mark.parametrize(('mode', 'api_mode'), [
    (Mode.CKZ, 'classic'),
    (Mode.VNL2, 'vanilla'),
])
async def test_get_pbs(mode: Mode, api_mode: str, tp_type: Type,
                       has_teleports: str | None, points: float) -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {
            'player': str(_STEAMID64), 'mode': api_mode, 'top': 'true',
            'has_teleports': has_teleports,
        }, _records('record_pro', nub_points=9000.5, pro_points=7000.5))
        [pb] = await api.get_pbs(_STEAMID64, mode, tp_type)
        assert (pb.map_id, pb.map_name, pb.course, pb.time, pb.teleports,
                pb.points) == (2, 'kz_grotto', 'Main',
                               timedelta(seconds=71.71875), 0, points)

async def test_get_pbs_with_run_without_points() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, _records('record_tp', nub_points=None))
        [pb] = await api.get_pbs(_STEAMID64, Mode.CKZ, Type.TP)
        assert pb.points == 0

async def test_get_profile_of_unknown_player() -> None:
    async with _running() as (api, _):
        profile = await api.get_profile(_STEAMID64, Mode.CKZ)
        assert (profile.name, profile.rank, profile.points) == (
            None, Rank.UNKNOWN, 0)

@pytest.mark.parametrize(('status', 'expected'), [
    (200, _THUMBNAIL_URL),
    (404, None),
])
async def test_get_workshop_thumbnail_url(status: int,
                                          expected: str | None) -> None:
    async with _running() as (api, web):
        web.respond(_THUMBNAIL_URL, status=status, content_type='image/jpeg')
        assert await api.get_workshop_thumbnail_url('kz_grotto') == expected
        assert web.requests == [('HEAD', _THUMBNAIL_URL)]

async def test_get_workshop_thumbnail_url_when_unreachable() -> None:
    async with _running() as (api, _):
        del fake_dns().https_ports['raw.githubusercontent.com']
        with pytest.raises(APIHTTPError):
            await api.get_workshop_thumbnail_url('kz_grotto')

_REQUESTS: list[tuple[str, Callable[[CS2API], Awaitable[object]]]] = [
    (_SERVERS_URL, lambda api: api.get_servers()),
    (_MAP_URL, lambda api: api.get_map('kz_grotto', Mode.CKZ)),
    (_RECORDS_URL, lambda api: api.get_pb(_STEAMID64, _api_map())),
    (_RECORDS_URL, lambda api: api.get_latest(_STEAMID64, Mode.CKZ)),
    (_RECORDS_URL, lambda api: api.get_wrs(_api_map())),
    (_PLAYER_URL, lambda api: api.get_profile(_STEAMID64, Mode.CKZ)),
    (_RECORDS_URL, lambda api: api.get_pbs(_STEAMID64, Mode.CKZ)),
]

@pytest.mark.parametrize(('url', 'call'), _REQUESTS)
@pytest.mark.parametrize(('text', 'status', 'error'), [
    ('', 500, APIHTTPError),
    ('{', 200, APIDataError),
])
async def test_bad_response(url: str,
                            call: Callable[[CS2API], Awaitable[object]],
                            text: str, status: int,
                            error: type[Exception]) -> None:
    async with _running() as (api, web):
        web.respond(url, text, status)
        with pytest.raises(error):
            await call(api)

async def test_timeout() -> None:
    async with _running(timeout=1) as (api, web):
        web.stall(_SERVERS_URL)
        with pytest.raises(APIHTTPError):
            await api.get_servers()
