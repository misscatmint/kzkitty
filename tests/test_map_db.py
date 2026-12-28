"""Refreshing the map database from the global APIs"""

import json
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TypedDict, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

import pytest
from pydantic import JsonValue, TypeAdapter

import kzkitty
from kzkitty.api.kz import close_api, init_api, refresh_map_db
from kzkitty.api.kz._base import APIDataError, APIError, APIHTTPError
from kzkitty.api.kz.cs2 import CS2API
from kzkitty.api.kz.csgo import CSGOAPI
from kzkitty.models import Course, Map, Mapper, Mode
from tests.db import open_db
from tests.fake_dns import fake_dns
from tests.web import FakeWeb, fixture, run_fake_web

_GLOBAL_MAPS = Path(kzkitty.__file__).parent / 'data/maps/global.toml'
_MAPS_URL = 'https://kztimerglobal.com/api/v2.0/maps'
_FILTERS_URL = 'https://kztimerglobal.com/api/v2.0/record_filters'
_VNL_URL = 'https://vnlkz.com/api/maps'
_CS2_URL = 'https://api.cs2kz.org/maps'

type _MapRow = tuple[str, int | None, int | None, int | None, int | None,
                     bool | None]
type _CourseRow = tuple[int, str, int, int, int, int]

_CSGO_MAPS: dict[int, _MapRow] = {
    200: ('bkz_apricity_v3', 5, 5, 10, 10, True),
    201: ('bkz_blackrockshooter_vzp', 2, 2, 3, 3, False),
    202: ('bkz_bonus_z1', 2, 2, 3, 3, False),
}
_GROTTO: list[_CourseRow] = [
    (1, 'Main', 2, 3, 3, 4),
    (2, 'Garden', 2, 2, 2, 2),
    (3, "word's backyard", 4, 4, 5, 6),
    (4, 'Old grotto (hard)', 3, 4, 6, 7),
]
_CHECKMATE: list[_CourseRow] = [(1, 'Main', 2, 2, 3, 4)]

class _Mapper(TypedDict):
    id: str
    name: str

class _Filter(TypedDict):
    nub_tier: str
    pro_tier: str
    state: str

class _Course(TypedDict):
    name: str
    mappers: list[_Mapper]
    filters: dict[str, _Filter]

class _CS2Map(TypedDict):
    id: int
    name: str
    state: str
    courses: list[_Course]

@asynccontextmanager
async def _running() -> AsyncGenerator[FakeWeb]:
    """Serve the recorded map lists, with an empty map database"""
    async with run_fake_web() as web, open_db():
        web.respond(_MAPS_URL, fixture('kztimerglobal/maps.json'))
        web.respond_query(_FILTERS_URL, {
            'mode_ids': '201', 'stages': '0', 'tickrates': '128',
            'has_teleports': 'false',
        }, fixture('kztimerglobal/record_filters.json'))
        web.respond(_VNL_URL, fixture('vnlkz/maps.json'))
        web.respond(_CS2_URL, fixture('cs2kz/maps.json'))
        yield web

async def _refresh(api_class: type[CSGOAPI | CS2API]
                   ) -> tuple[int, int, int]:
    """Refresh, and get the numbers of new, updated, and deleted maps"""
    api = api_class(timeout=1)
    try:
        return await api.refresh_map_db()
    finally:
        await api.close()

async def _maps(is_cs2: bool=False) -> dict[int, _MapRow]:
    return {m[0]: m[1:] for m in await Map.filter(is_cs2=is_cs2).values_list(
        'map_id', 'name', 'tier', 'pro_tier', 'vnl_tier', 'vnl_pro_tier',
        'skz_possible')}

async def _courses(map_id: int) -> list[_CourseRow]:
    return await Course.filter(map_id=map_id).order_by(
        'course_id').values_list('course_id', 'name', 'tier', 'pro_tier',
                                 'vnl_tier', 'vnl_pro_tier')

async def _mappers(map_id: int, is_cs2: bool=False
                   ) -> list[tuple[int, str, int | None]]:
    return await Mapper.filter(map_id=map_id, is_cs2=is_cs2).order_by(
        'id').values_list('course_id', 'name', 'steamid64')

def _changed(path: str, match: tuple[str, int], **changes: JsonValue) -> str:
    """Get a recorded list, with fields of the matching entry changed"""
    data: list[dict[str, JsonValue]] = json.loads(fixture(path))
    key, value = match
    for entry in data:
        if entry[key] == value:
            entry.update(changes)
    return json.dumps(data)

def _cs2_maps(change: Callable[[_CS2Map], None] | None=None,
              checkmate_state: str='approved') -> str:
    """Get the CS2 maps, with both approved and kz_grotto changed"""
    data: dict[str, list[_CS2Map]] = json.loads(fixture('cs2kz/maps.json'))
    checkmate, grotto = data['values'][:2]
    checkmate['state'] = checkmate_state
    if change is not None:
        change(grotto)
    return json.dumps(data)

async def test_adds_csgo_maps() -> None:
    async with _running():
        assert await _refresh(CSGOAPI) == (3, 0, 0)
        assert await _maps() == _CSGO_MAPS

async def test_refreshing_csgo_again_changes_nothing() -> None:
    async with _running():
        await _refresh(CSGOAPI)
        assert await _refresh(CSGOAPI) == (0, 0, 0)
        assert await _maps() == _CSGO_MAPS

@pytest.mark.parametrize(('url', 'text', 'expected'), [
    (_MAPS_URL,
     _changed('kztimerglobal/maps.json', ('id', 201), name='bkz_new'),
     {201: ('bkz_new', 2, 2, 3, 3, False)}),
    (_MAPS_URL,
     _changed('kztimerglobal/maps.json', ('id', 201), difficulty=6),
     {201: ('bkz_blackrockshooter_vzp', 6, 6, 3, 3, False)}),
    (_VNL_URL, _changed('vnlkz/maps.json', ('id', 201), tpTier=7),
     {201: ('bkz_blackrockshooter_vzp', 2, 2, 7, 3, False)}),
    (_VNL_URL, _changed('vnlkz/maps.json', ('id', 201), proTier=8),
     {201: ('bkz_blackrockshooter_vzp', 2, 2, 3, 8, False)}),
    (_FILTERS_URL,
     _changed('kztimerglobal/record_filters.json', ('map_id', 200),
              map_id=201),
     {200: ('bkz_apricity_v3', 5, 5, 10, 10, False),
      201: ('bkz_blackrockshooter_vzp', 2, 2, 3, 3, True)}),
], ids=['name', 'tier', 'vnl_tier', 'vnl_pro_tier', 'skz_possible'])
async def test_updates_csgo_maps(url: str, text: str,
                                 expected: dict[int, _MapRow]) -> None:
    async with _running() as web:
        await _refresh(CSGOAPI)
        web.remove(_FILTERS_URL)
        web.respond(_FILTERS_URL, fixture('kztimerglobal/record_filters.json'))
        web.respond(url, text)
        assert await _refresh(CSGOAPI) == (0, len(expected), 0)
        assert await _maps() == _CSGO_MAPS | expected

async def test_deletes_map_no_longer_validated() -> None:
    async with _running() as web:
        await _refresh(CSGOAPI)
        await Map.create(name='kz_other', map_id=201, is_cs2=True)
        web.respond(_MAPS_URL, _changed('kztimerglobal/maps.json',
                                        ('id', 201), validated=False))
        assert await _refresh(CSGOAPI) == (0, 0, 1)
        assert await _maps() == {200: _CSGO_MAPS[200], 202: _CSGO_MAPS[202]}
        assert await _mappers(201) == []
        assert await _mappers(202) != []
        assert list(await _maps(is_cs2=True)) == [201]
        assert await _refresh(CSGOAPI) == (0, 0, 0)

@pytest.mark.parametrize(('text', 'status'), [
    ('', 503), ('<html>', 200), ('[{}]', 200)])
async def test_adds_maps_without_record_filters(text: str,
                                                status: int) -> None:
    async with _running() as web:
        web.remove(_FILTERS_URL)
        web.respond(_FILTERS_URL, text, status)
        assert await _refresh(CSGOAPI) == (3, 0, 0)
        assert await _maps() == {
            map_id: (*row[:-1], None) for map_id, row in _CSGO_MAPS.items()}

async def test_keeps_skz_possible_without_record_filters() -> None:
    async with _running() as web:
        await _refresh(CSGOAPI)
        web.remove(_FILTERS_URL)
        web.respond(_FILTERS_URL, status=503)
        assert await _refresh(CSGOAPI) == (0, 0, 0)
        assert await _maps() == _CSGO_MAPS

@pytest.mark.parametrize(('text', 'status'), [
    ('', 503), ('<html>', 200), ('[{}]', 200), (None, 200)])
async def test_vnl_failure_keeps_tiers_and_updates_the_rest(
        text: str | None, status: int) -> None:
    async with _running() as web:
        await _refresh(CSGOAPI)
        if text is None:
            del fake_dns().https_ports['vnlkz.com']
        else:
            web.respond(_VNL_URL, text, status)
        web.respond(_MAPS_URL, _changed('kztimerglobal/maps.json',
                                        ('id', 201), difficulty=6))
        assert await _refresh(CSGOAPI) == (0, 1, 0)
        assert await _maps() == _CSGO_MAPS | {
            201: ('bkz_blackrockshooter_vzp', 6, 6, 3, 3, False)}

async def test_adds_maps_without_vnl_tiers() -> None:
    async with _running() as web:
        web.respond(_VNL_URL, status=503)
        assert await _refresh(CSGOAPI) == (3, 0, 0)
        assert await _maps() == {
            map_id: (*row[:3], None, None, row[5])
            for map_id, row in _CSGO_MAPS.items()}

async def test_updates_csgo_mappers() -> None:
    async with _running():
        await _refresh(CSGOAPI)
        mappers = await _mappers(200)
        assert mappers != []
        await Mapper.filter(map_id=200).update(name='Old name')
        await Mapper.create(map_id=200, is_cs2=True, course_id=1, name='Cat')
        assert await _refresh(CSGOAPI) == (0, 1, 0)
        assert await _mappers(200) == mappers
        assert await _mappers(200, is_cs2=True) == [(1, 'Cat', None)]

async def test_warns_about_mappers_of_unknown_maps(
        caplog: pytest.LogCaptureFixture) -> None:
    async with _running() as web:
        names = TypeAdapter(dict[str, object]).validate_python(
            tomllib.loads(_GLOBAL_MAPS.read_text())['csgo'])
        maps = [{'id': i, 'name': name, 'difficulty': 1, 'validated': False}
                for i, name in enumerate(names)]
        web.respond(_MAPS_URL, json.dumps(maps))
        await _refresh(CSGOAPI)
        assert 'unknown maps' not in caplog.text
        web.respond(_MAPS_URL, json.dumps(maps[1:]))
        await _refresh(CSGOAPI)
        assert f'Mappers listed for unknown maps: {maps[0]["name"]}\n' in (
            caplog.text)

async def test_adds_approved_cs2_maps() -> None:
    async with _running():
        assert await _refresh(CS2API) == (1, 0, 0)
        assert await _maps(is_cs2=True) == {
            2: ('kz_grotto', None, None, None, None, None)}
        assert await _courses(2) == _GROTTO
        assert await _courses(1) == []

async def test_refreshing_cs2_again_changes_nothing() -> None:
    async with _running() as web:
        web.respond(_CS2_URL, _cs2_maps())
        assert await _refresh(CS2API) == (2, 0, 0)
        ids = await Course.all().order_by('id').values_list('id', flat=True)
        assert await _refresh(CS2API) == (0, 0, 0)
        assert await Course.all().order_by('id').values_list(
            'id', flat=True) == ids
        assert await _courses(1) == _CHECKMATE
        assert await _courses(2) == _GROTTO

def _credit_course(grotto: _CS2Map) -> None:
    grotto['courses'][1]['mappers'] = [
        {'id': 'STEAM_1:0:2', 'name': 'Kitty'},
        {'id': 'STEAM_1:1:1', 'name': 'Cat'}]

async def test_updates_cs2_mappers() -> None:
    async with _running() as web:
        web.respond(_CS2_URL, _cs2_maps())
        await _refresh(CS2API)
        before = await _mappers(2, is_cs2=True)
        assert [course_id for course_id, *_ in before] == [1, 2, 3, 4]
        web.respond(_CS2_URL, _cs2_maps(_credit_course))
        assert await _refresh(CS2API) == (0, 1, 0)
        assert await _refresh(CS2API) == (0, 0, 0)
        assert await _mappers(2, is_cs2=True) == [
            before[0], (2, 'Kitty', 76561197960265732),
            (2, 'Cat', 76561197960265731), *before[2:]]

def _rename_map(grotto: _CS2Map) -> None:
    grotto['name'] = 'kz_new'

def _rename_course(grotto: _CS2Map) -> None:
    grotto['courses'][1]['name'] = 'Yard'

def _retier_course(grotto: _CS2Map) -> None:
    grotto['courses'][1]['filters']['vanilla']['pro_tier'] = 'death'

def _remove_course(grotto: _CS2Map) -> None:
    del grotto['courses'][1:]

def _reorder_courses(grotto: _CS2Map) -> None:
    courses = grotto['courses']
    courses[0], courses[1] = courses[1], courses[0]

def _unrank_course(grotto: _CS2Map) -> None:
    grotto['courses'][1]['filters']['vanilla']['state'] = 'unranked'

async def test_updates_whether_cs2_courses_are_ranked() -> None:
    async with _running() as web:
        web.respond(_CS2_URL, _cs2_maps())
        await _refresh(CS2API)
        web.respond(_CS2_URL, _cs2_maps(_unrank_course))
        assert await _refresh(CS2API) == (0, 1, 0)
        assert await _refresh(CS2API) == (0, 0, 0)
        course = await Course.get(map_id=2, course_id=2)
        assert (course.state, course.vnl_state) == ('ranked', 'unranked')

@pytest.mark.parametrize(('change', 'name', 'courses'), [
    (_rename_map, 'kz_new', _GROTTO),
    (_rename_course, 'kz_grotto',
     [_GROTTO[0], (2, 'Yard', 2, 2, 2, 2), *_GROTTO[2:]]),
    (_retier_course, 'kz_grotto',
     [_GROTTO[0], (2, 'Garden', 2, 2, 2, 8), *_GROTTO[2:]]),
    (_remove_course, 'kz_grotto', _GROTTO[:1]),
    (_reorder_courses, 'kz_grotto',
     [(1, 'Garden', 2, 2, 2, 2), (2, 'Main', 2, 3, 3, 4), *_GROTTO[2:]]),
])
async def test_updates_cs2_maps(change: Callable[[_CS2Map], None], name: str,
                                courses: list[_CourseRow]) -> None:
    async with _running() as web:
        web.respond(_CS2_URL, _cs2_maps())
        await _refresh(CS2API)
        web.respond(_CS2_URL, _cs2_maps(change))
        assert await _refresh(CS2API) == (0, 1, 0)
        assert (await Map.get(map_id=2)).name == name
        assert await _courses(2) == courses
        assert await _courses(1) == _CHECKMATE

async def test_deletes_cs2_map_no_longer_approved() -> None:
    async with _running() as web:
        web.respond(_CS2_URL, _cs2_maps())
        await _refresh(CS2API)
        web.respond(_CS2_URL, _cs2_maps(checkmate_state='invalid'))
        assert await _refresh(CS2API) == (0, 0, 1)
        assert list(await _maps(is_cs2=True)) == [2]
        assert await _courses(1) == []
        assert await _mappers(1, is_cs2=True) == []
        assert await _courses(2) == _GROTTO

async def test_cs2_refresh_leaves_csgo_maps_alone() -> None:
    async with _running():
        for map_id in (1, 2):
            await Map.create(name='kz_old', map_id=map_id, is_cs2=False)
        assert await _refresh(CS2API) == (1, 0, 0)
        row = ('kz_old', None, None, None, None, None)
        assert await _maps() == {1: row, 2: row}

@pytest.mark.parametrize(('api_class', 'url'), [
    (CSGOAPI, _MAPS_URL), (CS2API, _CS2_URL)])
@pytest.mark.parametrize(('text', 'status', 'error'), [
    ('', 503, APIHTTPError),
    (None, 200, APIHTTPError),
    ('<html>', 200, APIDataError),
    ('{"values": [{}]}', 200, APIDataError),
])
async def test_failed_refresh_leaves_database_alone(
        api_class: type[CSGOAPI | CS2API], url: str, text: str | None,
        status: int, error: type[APIError]) -> None:
    async with _running() as web:
        await _refresh(api_class)
        maps = await Map.all().values()
        courses = await Course.all().values()
        if text is None:
            del fake_dns().https_ports[url.split('/')[2]]
        else:
            web.respond(url, text, status)
        with pytest.raises(error):
            await _refresh(api_class)
        assert await Map.all().values() == maps
        assert await Course.all().values() == courses

@pytest.mark.parametrize(('url', 'csgo', 'cs2'), [
    (_MAPS_URL, [], [2]), (_CS2_URL, [200, 201, 202], [])])
async def test_refresh_continues_after_one_api_fails(
        url: str, csgo: list[int], cs2: list[int]) -> None:
    async with _running() as web:
        web.respond(url, status=503)
        init_api(timeout=1)
        try:
            await refresh_map_db()
        finally:
            await close_api()
        assert sorted(await _maps()) == csgo
        assert sorted(await _maps(is_cs2=True)) == cs2

@pytest.mark.parametrize('map_id', _CSGO_MAPS)
@pytest.mark.parametrize('mode', [Mode.KZT, Mode.SKZ, Mode.VNL])
async def test_csgo_map_is_the_same_before_and_after_refresh(
        mode: Mode, map_id: int) -> None:
    """Maps that aren't in the database yet are looked up in the APIs"""
    def entries(path: str, key: str) -> list[dict[str, JsonValue]]:
        data: list[dict[str, JsonValue]] = json.loads(fixture(path))
        return [entry for entry in data if entry[key] == map_id]

    [api_map] = entries('kztimerglobal/maps.json', 'id')
    name = str(api_map['name'])
    async with _running() as web:
        web.respond_json(f'{_MAPS_URL}/name/{name}', api_map)
        web.respond_query(
            _FILTERS_URL, {'map_ids': str(map_id), 'mode_ids': '201'},
            json.dumps(entries('kztimerglobal/record_filters.json',
                               'map_id')))
        for vnl_map in entries('vnlkz/maps.json', 'id'):
            web.respond_json(f'{_VNL_URL}/{name}', vnl_map)
        api = CSGOAPI(timeout=1)
        try:
            before = await api.get_map(name, mode)
            await api.refresh_map_db()
            web.requests.clear()
            assert await api.get_map(name, mode) == before
            assert web.requests == []
        finally:
            await api.close()

@pytest.mark.parametrize('course', [None, *(name for _, name, *_ in _GROTTO)])
@pytest.mark.parametrize('mode', [Mode.CKZ, Mode.VNL2])
async def test_cs2_map_is_the_same_before_and_after_refresh(
        mode: Mode, course: str | None) -> None:
    """Maps that aren't in the database yet are looked up in the API"""
    data: dict[str, list[_CS2Map]] = json.loads(fixture('cs2kz/maps.json'))
    [grotto] = [m for m in data['values'] if m['name'] == 'kz_grotto']
    async with _running() as web:
        web.respond(f'{_CS2_URL}/kz_grotto', json.dumps(grotto))
        api = CS2API(timeout=1)
        try:
            before = await api.get_map('kz_grotto', mode, course=course)
            await api.refresh_map_db()
            web.requests.clear()
            assert (await api.get_map('kz_grotto', mode, course=course)
                    == before)
            assert web.requests == []
        finally:
            await api.close()
