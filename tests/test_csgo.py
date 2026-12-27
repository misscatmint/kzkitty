"""The CS:GO global API client"""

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
                                  APIMapNotFoundError, APIMapper, Rank)
from kzkitty.api.kz.csgo import CSGOAPI
from kzkitty.models import Map, Mapper, Mode, Type
from tests.db import open_db
from tests.fake_dns import fake_dns
from tests.web import FakeWeb, fixture, run_fake_web

_API = 'https://kztimerglobal.com/api/v2.0'
_MAPS_URL = f'{_API}/maps'
_NAME = 'bkz_apricity_v3'
_MAP_URL = f'{_API}/maps/name/{_NAME}'
_FILTERS_URL = f'{_API}/record_filters'
_RECORDS_URL = f'{_API}/records/top'
_PLACE_URL = f'{_API}/records/place'
_RANKS_URL = f'{_API}/player_ranks'
_VNL_URL = f'https://vnlkz.com/api/maps/{_NAME}'
_STEAMID64 = 76561198000000001
_TP_ID = 5015335
_PRO_ID = 14351549
_MAPPERS = (APIMapper('Badges', 76561197983438223),
            APIMapper('Zach47', 76561197983014207))

@asynccontextmanager
async def _running(timeout: int | None=None
                   ) -> AsyncGenerator[tuple[CSGOAPI, FakeWeb]]:
    """Set up a client with an empty map database"""
    async with run_fake_web() as web, open_db():
        api = CSGOAPI(timeout=timeout)
        try:
            yield api, web
        finally:
            await api.close()

def _serve_map(web: FakeWeb, filters: str | None=None) -> None:
    """Serve the map and its SKZ record filter"""
    web.respond(_MAP_URL, fixture('kztimerglobal/map.json'))
    web.respond_query(_FILTERS_URL, {
        'map_ids': '200', 'mode_ids': '201', 'stages': '0',
        'tickrates': '128', 'has_teleports': 'false',
    }, fixture('kztimerglobal/record_filter.json')
        if filters is None else filters)

async def _add_map(name: str=_NAME, map_id: int=200,
                   vnl_tier: int | None=9,
                   skz_possible: bool | None=False) -> None:
    """Add a map, with a tier unlike the API fixture's"""
    await Map.create(name=name, map_id=map_id, is_cs2=False, tier=3,
                     pro_tier=4, vnl_tier=vnl_tier, vnl_pro_tier=vnl_tier,
                     skz_possible=skz_possible)

def _api_map(mode: Mode=Mode.KZT, bonus: int | None=None) -> APIMap:
    """Build the map that records are looked up for"""
    return APIMap(name=_NAME, mode=mode, bonus=bonus, course=None,
                  is_main_course=bonus is None, tier=5,
                  tier_name='Very Hard', pro_tier=5,
                  pro_tier_name='Very Hard', max_tier=7, mappers=(),
                  impossible=False,
                  has_tp_wrs=True, url='', thumbnail_url='')

def _record(name: str, **changes: JsonValue) -> str:
    """Get a recorded record response, with fields of the record changed"""
    data: list[dict[str, JsonValue]] = json.loads(
        fixture(f'kztimerglobal/{name}.json'))
    data[0].update(changes)
    return json.dumps(data)

def _join(*responses: str) -> str:
    """Join record responses into one"""
    records: list[JsonValue] = []
    for response in responses:
        records += json.loads(response)
    return json.dumps(records)

@pytest.mark.parametrize(('status', 'expected'), [(200, True), (503, False)])
async def test_is_up(status: int, expected: bool) -> None:
    async with _running() as (api, web):
        web.respond(_MAPS_URL, '[]', status)
        assert await api.is_up() is expected

async def test_is_not_up_when_unreachable() -> None:
    async with _running() as (api, _):
        del fake_dns().https_ports['kztimerglobal.com']
        assert await api.is_up() is False

async def test_has_no_servers_or_workshop_thumbnails() -> None:
    async with _running() as (api, web):
        assert await api.get_servers() == []
        assert await api.get_workshop_thumbnail_url(_NAME) is None
        assert web.requests == []

async def test_get_map_from_api() -> None:
    async with _running() as (api, web):
        _serve_map(web)
        assert await api.get_map(_NAME, Mode.KZT) == APIMap(
            name=_NAME, mode=Mode.KZT, bonus=None, course=None,
            is_main_course=True, tier=5,
            tier_name='Very Hard', pro_tier=5, pro_tier_name='Very Hard',
            max_tier=7, mappers=_MAPPERS, impossible=False,
            has_tp_wrs=True,
            url=f'https://kzgo.eu/maps/{_NAME}?kzt',
            thumbnail_url=('https://raw.githubusercontent.com/KZGlobalTeam/'
                           f'map-images/public/webp/{_NAME}.webp'))

@pytest.mark.parametrize(('bonus', 'expected'), [
    (None, ('Cat', 'Kitty')), (1, ('Cat', 'Kitty')), (2, ('Kitten',))])
async def test_mappers_of_bonus(bonus: int | None,
                                expected: tuple[str, ...]) -> None:
    async with _running() as (api, _):
        await _add_map()
        for course_id, name, is_cs2 in [
                (0, 'Cat', False), (0, 'Kitty', False), (2, 'Kitten', False),
                (0, 'Other', True)]:
            await Mapper.create(map_id=200, is_cs2=is_cs2, name=name,
                                course_id=course_id)
        api_map = await api.get_map(_NAME, Mode.KZT, bonus=bonus)
        assert tuple(m.name for m in api_map.mappers) == expected

async def test_get_map_uses_api_name() -> None:
    async with _running() as (api, web):
        _serve_map(web)
        web.respond(f'{_API}/maps/name/BKZ_Apricity_V3',
                    fixture('kztimerglobal/map.json'))
        api_map = await api.get_map('BKZ_Apricity_V3', Mode.KZT)
        assert api_map.name == _NAME

async def test_get_maps_by() -> None:
    async with _running() as (api, web):
        await _add_map('kz_bonuses', 201)
        await _add_map('kz_main', 202)
        await _add_map('kz_other', 203)
        for map_id, bonus, steamid64 in ((201, 1, None), (201, 2, None),
                                         (202, 0, None), (202, 1, None),
                                         (203, 0, 1)):
            await Mapper.create(map_id=map_id, is_cs2=False, name='Cat',
                                course_id=bonus, steamid64=steamid64)
        maps = await api.get_maps_by(APIMapper('Cat', None), Mode.KZT)
        assert [(m.name, m.bonus, m.is_main_course, m.tier)
                for m in maps] == [('kz_main', None, True, 3),
                                   ('kz_bonuses', 1, False, None),
                                   ('kz_bonuses', 2, False, None)]
        assert web.requests == []

async def test_get_map_from_database() -> None:
    async with _running() as (api, web):
        await _add_map()
        api_map = await api.get_map('BKZ_Apricity_V3', Mode.KZT)
        assert (api_map.name, api_map.tier, api_map.tier_name,
                api_map.pro_tier, api_map.pro_tier_name) == (
            _NAME, 3, 'Medium', 4, 'Hard')
        assert web.requests == []

async def test_get_map_searches_database() -> None:
    async with _running() as (api, web):
        await _add_map()
        api_map = await api.get_map('apricity', Mode.KZT, search=True)
        assert api_map.name == _NAME
        web.respond(f'{_API}/maps/name/apricity', 'null')
        with pytest.raises(APIMapNotFoundError):
            await api.get_map('apricity', Mode.KZT)

        await _add_map('kz_apricity', 201)
        with pytest.raises(APIMapAmbiguousError) as e:
            await api.get_map('apricity', Mode.KZT, search=True)
        assert {m.name for m in e.value.db_maps} == {_NAME, 'kz_apricity'}

async def test_get_map_not_found() -> None:
    async with _running() as (api, web):
        await Map.create(name=_NAME, map_id=200, is_cs2=True)
        web.respond(_MAP_URL, 'null')
        with pytest.raises(APIMapNotFoundError):
            await api.get_map(_NAME, Mode.KZT, search=True)

async def test_get_map_not_found_with_course() -> None:
    """Only a missing map makes the bot look for a CS2 map instead"""
    async with _running() as (api, web):
        web.respond(_MAP_URL, 'null')
        with pytest.raises(APIMapNotFoundError):
            await api.get_map(_NAME, Mode.KZT, course='Main')

@pytest.mark.parametrize(('name', 'course', 'message'), [
    ('bkz apricity', None, 'Invalid map name'),
    ('../maps', None, 'Invalid map name'),
    (_NAME, 'Main', "Courses aren't supported"),
])
async def test_get_map_refuses(name: str, course: str | None,
                               message: str) -> None:
    async with _running() as (api, web):
        _serve_map(web)
        with pytest.raises(APIMapError, match=message):
            await api.get_map(name, Mode.KZT, course=course)

@pytest.mark.parametrize(('mode', 'url'), [
    (Mode.KZT, f'https://kzgo.eu/maps/{_NAME}?kzt&bonus=2'),
    (Mode.VNL, f'https://kzgo.eu/maps/{_NAME}?vnl&bonus=2'),
])
async def test_get_map_bonus(mode: Mode, url: str) -> None:
    async with _running() as (api, _):
        await _add_map()
        api_map = await api.get_map(_NAME, mode, bonus=2)
        assert (api_map.bonus, api_map.url) == (2, url)
        assert (api_map.tier, api_map.tier_name, api_map.pro_tier,
                api_map.pro_tier_name, api_map.impossible) == (None,) * 5

async def test_get_map_bonus_zero_is_main_course() -> None:
    async with _running() as (api, _):
        await _add_map()
        api_map = await api.get_map(_NAME, Mode.KZT, bonus=0)
        assert (api_map.bonus, api_map.tier) == (None, 3)

async def test_get_map_vnl_from_database() -> None:
    async with _running() as (api, web):
        await _add_map()
        api_map = await api.get_map(_NAME, Mode.VNL)
        assert (api_map.tier, api_map.tier_name, api_map.pro_tier,
                api_map.max_tier, api_map.impossible) == (
            9, 'Unfeasible', 9, 10, True)
        assert api_map.url == f'https://vnlkz.com/#/map/{_NAME}'
        assert web.requests == []

@pytest.mark.parametrize(('tp_tier', 'pro_tier', 'names', 'impossible'), [
    (6, 9, ('Very Hard', 'Unfeasible'), False),
    (9, 8, ('Unfeasible', 'Death'), False),
])
async def test_get_map_vnl_tiers_from_vnlkz(
        tp_tier: int, pro_tier: int, names: tuple[str, str],
        impossible: bool) -> None:
    data: dict[str, JsonValue] = json.loads(fixture('vnlkz/map.json'))
    data |= {'tpTier': tp_tier, 'proTier': pro_tier}
    async with _running() as (api, web):
        await _add_map('bkz_impulse', 213, vnl_tier=None)
        web.respond_json('https://vnlkz.com/api/maps/bkz_impulse', data)
        api_map = await api.get_map('bkz_impulse', Mode.VNL)
        assert (api_map.tier, api_map.pro_tier) == (tp_tier, pro_tier)
        assert (api_map.tier_name, api_map.pro_tier_name) == names
        assert api_map.impossible is impossible

async def test_get_map_unknown_to_vnlkz() -> None:
    async with _running() as (api, web):
        _serve_map(web)
        api_map = await api.get_map(_NAME, Mode.VNL)
        assert (api_map.tier, api_map.pro_tier, api_map.impossible) == (
            10, 10, True)
        assert ('GET', _VNL_URL) in web.requests

@pytest.mark.parametrize(('text', 'status'), [('', 500), ('{', 200)])
async def test_get_map_when_vnlkz_fails(text: str, status: int) -> None:
    async with _running() as (api, web):
        _serve_map(web)
        web.respond(_VNL_URL, text, status)
        api_map = await api.get_map(_NAME, Mode.VNL)
        assert (api_map.tier, api_map.tier_name, api_map.pro_tier,
                api_map.pro_tier_name, api_map.impossible) == (
            None, 'Unknown', None, 'Unknown', None)

@pytest.mark.parametrize(('filters', 'impossible'), [
    (None, False),
    ('[]', True),
])
async def test_get_map_skz_filter(filters: str | None,
                                  impossible: bool) -> None:
    async with _running() as (api, web):
        _serve_map(web, filters)
        api_map = await api.get_map(_NAME, Mode.SKZ)
        assert api_map.impossible is impossible

@pytest.mark.parametrize(('text', 'status'), [('', 500), ('{', 200)])
async def test_get_map_when_skz_filter_fails(text: str, status: int) -> None:
    async with _running() as (api, web):
        web.respond(_MAP_URL, fixture('kztimerglobal/map.json'))
        web.respond(_FILTERS_URL, text, status)
        api_map = await api.get_map(_NAME, Mode.SKZ)
        assert (api_map.tier, api_map.impossible) == (5, None)

@pytest.mark.parametrize(('skz_possible', 'impossible'), [
    (True, False),
    (False, True),
    (None, None),
])
async def test_get_map_skz_from_database(skz_possible: bool | None,
                                         impossible: bool | None) -> None:
    async with _running() as (api, _):
        await _add_map(skz_possible=skz_possible)
        api_map = await api.get_map(_NAME, Mode.SKZ)
        assert api_map.impossible is impossible

@pytest.mark.parametrize(('name', 'mode', 'impossible'), [
    ('vnl_map', Mode.KZT, True),
    ('vnl_map', Mode.SKZ, True),
    ('skz_map', Mode.KZT, True),
    ('skz_map', Mode.SKZ, False),
])
async def test_get_map_impossible_by_prefix(name: str, mode: Mode,
                                            impossible: bool) -> None:
    async with _running() as (api, _):
        await _add_map(name, skz_possible=True)
        api_map = await api.get_map(name, mode)
        assert api_map.impossible is impossible

@pytest.mark.parametrize(('tp_type', 'teleports', 'place'), [
    (Type.ANY, 0, 1),
    (Type.PRO, 0, 1),
    (Type.TP, 5, 3),
])
async def test_get_pb(tp_type: Type, teleports: int, place: int) -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {
            'steamid64': str(_STEAMID64), 'tickrate': '128',
            'modes_list_string': 'kz_timer', 'map_name': _NAME, 'stage': '0',
            'has_teleports': None, 'limit': '2',
        }, _join(fixture('kztimerglobal/record_tp.json'),
                 fixture('kztimerglobal/record_pro.json')))
        web.respond(f'{_PLACE_URL}/{_TP_ID}', '3')
        web.respond(f'{_PLACE_URL}/{_PRO_ID}',
                    fixture('kztimerglobal/place.json'))
        api_map = _api_map()
        pb = await api.get_pb(_STEAMID64, api_map, tp_type)
        assert pb is not None
        assert pb.map is api_map
        assert (pb.teleports, pb.place) == (teleports, place)

async def test_get_pb_fields() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, fixture('kztimerglobal/record_tp.json'))
        web.respond(f'{_PLACE_URL}/{_TP_ID}', '3')
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert (pb.id, pb.steamid64, pb.player_name) == (
            _TP_ID, 76561198000000002, 'Kitty')
        assert pb.player_url == ('https://kzgo.eu/players/'
                                 '76561198000000002?kzt')
        assert pb.time == timedelta(seconds=179.953)
        assert (pb.points, pb.point_scale) == (1000, 1000)
        assert pb.date == datetime(2020, 2, 19, 12, 32, 44, tzinfo=UTC)
        assert pb.server == 'cat paradise\n'

async def test_get_pb_of_bonus() -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {
            'stage': '2', 'modes_list_string': 'kz_vanilla',
        }, fixture('kztimerglobal/record_tp.json'))
        pb = await api.get_pb(_STEAMID64, _api_map(Mode.VNL, bonus=2))
        assert pb is not None
        assert pb.player_url == ('https://vnlkz.com/#/stats/'
                                 '76561198000000002')

async def test_get_pb_picks_fastest() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, _join(
            _record('record_tp', time=100.0),
            fixture('kztimerglobal/record_pro.json')))
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert pb.id == _TP_ID

@pytest.mark.parametrize(('records', 'tp_type'), [
    ('[]', Type.ANY),
    (fixture('kztimerglobal/record_tp.json'), Type.PRO),
    (fixture('kztimerglobal/record_pro.json'), Type.TP),
])
async def test_get_pb_without_record(records: str, tp_type: Type) -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, records)
        assert await api.get_pb(_STEAMID64, _api_map(), tp_type) is None

@pytest.mark.parametrize(('text', 'status'), [('', 500), ('{', 200)])
async def test_get_pb_without_place(text: str, status: int) -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, fixture('kztimerglobal/record_tp.json'))
        web.respond(f'{_PLACE_URL}/{_TP_ID}', text, status)
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert (pb.id, pb.place) == (_TP_ID, None)

def _serve_latest(web: FakeWeb, tps: str, pros: str) -> None:
    """Serve a player's TP and PRO records, together and by type"""
    for has_teleports, records in ((None, _join(tps, pros)), ('true', tps),
                                   ('false', pros)):
        web.respond_query(_RECORDS_URL, {
            'steamid64': str(_STEAMID64), 'tickrate': '128',
            'modes_list_string': 'kz_timer', 'map_name': None, 'stage': '0',
            'has_teleports': has_teleports, 'limit': '9999',
        }, records)

@pytest.mark.parametrize(('tp_type', 'tp_date', 'teleports', 'place'), [
    (Type.ANY, '2020-02-19T12:32:44', 0, 1),
    (Type.ANY, '2022-02-19T12:32:44', 5, 3),
    (Type.TP, '2020-02-19T12:32:44', 5, 3),
    (Type.PRO, '2022-02-19T12:32:44', 0, 1),
])
async def test_get_latest(tp_type: Type, tp_date: str, teleports: int,
                          place: int) -> None:
    async with _running() as (api, web):
        await _add_map()
        _serve_latest(web, _record('record_tp', created_on=tp_date),
                      fixture('kztimerglobal/record_pro.json'))
        web.respond(f'{_PLACE_URL}/{_TP_ID}', '3')
        web.respond(f'{_PLACE_URL}/{_PRO_ID}', '1')
        pb = await api.get_latest(_STEAMID64, Mode.KZT, tp_type)
        assert pb is not None
        assert (pb.teleports, pb.place) == (teleports, place)
        assert (pb.map.name, pb.map.tier) == (_NAME, 3)

async def test_get_latest_picks_newest_of_one_type() -> None:
    async with _running() as (api, web):
        await _add_map()
        _serve_latest(web, _join(
            _record('record_tp', id=1, created_on='2019-01-01T00:00:00'),
            fixture('kztimerglobal/record_tp.json')), '[]')
        pb = await api.get_latest(_STEAMID64, Mode.KZT)
        assert pb is not None
        assert (pb.id, pb.place) == (_TP_ID, None)

async def test_get_recent() -> None:
    async with _running() as (api, web):
        await _add_map()
        web.respond(_RECORDS_URL, _join(*(
            _record('record_tp', id=i, created_on=f'202{i}-01-01T00:00:00',
                    map_name=None if i == 4 else _NAME)
            for i in (2, 5, 1, 4, 3))))
        pbs = await api.get_recent(_STEAMID64, Mode.KZT, 3)
        assert [(pb.id, pb.map.tier, pb.place) for pb in pbs] == [
            (5, 3, None), (3, 3, None), (2, 3, None)]
        # Places aren't looked up.
        assert len(web.requests) == 1

async def test_get_latest_without_record() -> None:
    async with _running() as (api, web):
        _serve_latest(web, '[]', '[]')
        assert await api.get_latest(_STEAMID64, Mode.KZT) is None

async def test_get_latest_skips_records_without_map_name() -> None:
    unnamed = _record('record_tp', created_on='2022-01-01T00:00:00',
                      map_name=None)
    async with _running() as (api, web):
        await _add_map()
        _serve_latest(web, unnamed, fixture('kztimerglobal/record_pro.json'))
        pb = await api.get_latest(_STEAMID64, Mode.KZT)
        assert pb is not None
        assert pb.id == _PRO_ID
        assert await api.get_latest(_STEAMID64, Mode.KZT, Type.TP) is None

async def test_get_pb_without_server_name() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, _record('record_tp', server_name=None))
        pb = await api.get_pb(_STEAMID64, _api_map())
        assert pb is not None
        assert pb.server == 'unknown server'

async def test_get_latest_on_unknown_map() -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, fixture('kztimerglobal/record_tp.json'))
        web.respond(_MAP_URL, 'null')
        with pytest.raises(APIDataError):
            await api.get_latest(_STEAMID64, Mode.KZT, Type.TP)

@pytest.mark.parametrize(('bonus', 'stage'), [(None, '0'), (2, '2')])
async def test_get_wrs(bonus: int | None, stage: str) -> None:
    async with _running() as (api, web):
        for has_teleports, name in (('true', 'record_tp'),
                                    ('false', 'record_pro')):
            web.respond_query(_RECORDS_URL, {
                'map_name': _NAME, 'stage': stage, 'limit': '1',
                'modes_list_string': 'kz_simple', 'steamid64': None,
                'has_teleports': has_teleports,
            }, fixture(f'kztimerglobal/{name}.json'))
        wrs = await api.get_wrs(_api_map(Mode.SKZ, bonus))
        assert [(wr.player_name, wr.teleports, wr.place) for wr in wrs] == [
            ('Kitty', 5, 1), ('Cat', 0, 1)]

async def test_get_wrs_without_tp_record() -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {'has_teleports': 'true'}, '[]')
        web.respond_query(_RECORDS_URL, {'has_teleports': 'false'},
                          fixture('kztimerglobal/record_pro.json'))
        [wr] = await api.get_wrs(_api_map())
        assert wr.player_name == 'Cat'

@pytest.mark.parametrize(('mode', 'mode_id', 'points', 'rank'), [
    (Mode.KZT, '200', 0, Rank.NEW),
    (Mode.KZT, '200', 1, Rank.BEGINNER_MINUS),
    (Mode.KZT, '200', 119999, Rank.SKILLED_MINUS),
    (Mode.KZT, '200', 120000, Rank.SKILLED),
    (Mode.KZT, '200', 600000, Rank.PRO),
    (Mode.KZT, '200', 800000, Rank.MASTER),
    (Mode.KZT, '200', 1000000, Rank.LEGEND),
    (Mode.SKZ, '201', 600000, Rank.MASTER),
    (Mode.SKZ, '201', 800000, Rank.LEGEND),
    (Mode.VNL, '202', 600000, Rank.LEGEND),
    (Mode.VNL, '202', 180000, Rank.EXPERT),
])
async def test_get_profile(mode: Mode, mode_id: str, points: int,
                           rank: Rank) -> None:
    data: list[dict[str, JsonValue]] = json.loads(
        fixture('kztimerglobal/player_ranks.json'))
    data[0]['points'] = points
    async with _running() as (api, web):
        web.respond_query(_RANKS_URL, {
            'steamid64s': str(_STEAMID64), 'stages': '0',
            'mode_ids': mode_id, 'tickrates': '128',
        }, json.dumps(data))
        profile = await api.get_profile(_STEAMID64, mode)
        assert (profile.name, profile.mode, profile.rank, profile.points,
                profile.average) == ('Cat', mode, rank, points, 893.0742)

@pytest.mark.parametrize(('mode', 'url'), [
    (Mode.KZT, f'https://kzgo.eu/players/{_STEAMID64}?kzt'),
    (Mode.SKZ, f'https://kzgo.eu/players/{_STEAMID64}?skz'),
    (Mode.VNL, f'https://vnlkz.com/#/stats/{_STEAMID64}'),
])
async def test_get_profile_without_ranks(mode: Mode, url: str) -> None:
    async with _running() as (api, web):
        web.respond(_RANKS_URL, '[]')
        profile = await api.get_profile(_STEAMID64, mode)
        assert (profile.name, profile.rank, profile.points, profile.average,
                profile.url) == (None, Rank.NEW, 0, 0, url)

@pytest.mark.parametrize(('mode', 'expected'), [
    (Mode.KZT, [(1, None, 3, 4), (2, None, 3, 4)]),
    (Mode.SKZ, [(1, None, 3, 4), (3, None, 3, 4)]),
    (Mode.VNL, [(1, None, 1, 1), (2, None, 8, 8), (3, None, 10, 10),
                (4, None, 9, 9)]),
])
async def test_get_courses(mode: Mode,
                           expected: list[tuple[int, None, int, int]]
                           ) -> None:
    async with _running() as (api, web):
        await _add_map('kz_one', 1, vnl_tier=1, skz_possible=True)
        await _add_map('kz_two', 2, vnl_tier=8, skz_possible=False)
        await _add_map('skz_three', 3, vnl_tier=10, skz_possible=True)
        await _add_map('vnl_four', 4, vnl_tier=9, skz_possible=False)
        assert [astuple(c) for c in await api.get_courses(mode)] == expected
        assert web.requests == []

@pytest.mark.parametrize(('tp_type', 'has_teleports'), [
    (Type.ANY, None),
    (Type.TP, 'true'),
    (Type.PRO, 'false'),
])
@pytest.mark.parametrize(('mode', 'api_mode'), [
    (Mode.KZT, 'kz_timer'),
    (Mode.SKZ, 'kz_simple'),
    (Mode.VNL, 'kz_vanilla'),
])
async def test_get_pbs(mode: Mode, api_mode: str, tp_type: Type,
                       has_teleports: str | None) -> None:
    async with _running() as (api, web):
        web.respond_query(_RECORDS_URL, {
            'steamid64': str(_STEAMID64), 'stage': '0',
            'modes_list_string': api_mode, 'map_name': None,
            'has_teleports': has_teleports,
        }, _join(_record('record_tp', map_id=1, points=800),
                 _record('record_pro', map_id=9, map_name=None, points=500)))
        pbs = await api.get_pbs(_STEAMID64, mode, tp_type)
        assert [(pb.id, pb.map_id, pb.map_name, pb.course, pb.points)
                for pb in pbs] == [(_TP_ID, 1, _NAME, None, 800),
                                   (_PRO_ID, 9, None, None, 500)]

_REQUESTS: list[tuple[str, Callable[[CSGOAPI], Awaitable[object]]]] = [
    (_MAP_URL, lambda api: api.get_map(_NAME, Mode.KZT)),
    (_RECORDS_URL, lambda api: api.get_pb(_STEAMID64, _api_map())),
    (_RECORDS_URL, lambda api: api.get_wrs(_api_map())),
    (_RANKS_URL, lambda api: api.get_profile(_STEAMID64, Mode.KZT)),
    (_RECORDS_URL, lambda api: api.get_pbs(_STEAMID64, Mode.KZT)),
]
_BAD_RESPONSES: list[tuple[str, int, type[Exception]]] = [
    ('', 500, APIHTTPError),
    ('{', 200, APIDataError),
]

@pytest.mark.parametrize(('url', 'call'), _REQUESTS)
@pytest.mark.parametrize(('text', 'status', 'error'), _BAD_RESPONSES)
async def test_bad_response(url: str,
                            call: Callable[[CSGOAPI], Awaitable[object]],
                            text: str, status: int,
                            error: type[Exception]) -> None:
    async with _running() as (api, web):
        web.respond(url, text, status)
        with pytest.raises(error):
            await call(api)

@pytest.mark.parametrize(('text', 'status', 'error'), _BAD_RESPONSES)
async def test_get_latest_bad_response(text: str, status: int,
                                       error: type[Exception]) -> None:
    async with _running() as (api, web):
        web.respond(_RECORDS_URL, text, status)
        with pytest.raises(error):
            await api.get_latest(_STEAMID64, Mode.KZT, Type.TP)

async def test_timeout() -> None:
    async with _running(timeout=1) as (api, web):
        web.stall(_RANKS_URL)
        with pytest.raises(APIHTTPError):
            await api.get_profile(_STEAMID64, Mode.KZT)
