"""Counting a player's completions with each game's API"""

import json
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pydantic import JsonValue

import pytest

from kzkitty.api.kz.cs2 import CS2API
from kzkitty.api.kz.csgo import CSGOAPI
from kzkitty.completions import Completions, TierCompletions, get_completions
from kzkitty.models import Course, Map, Mode, Type
from tests.db import open_db
from tests.web import fixture, run_fake_web

_CSGO_RECORDS = 'https://kztimerglobal.com/api/v2.0/records/top'
_CS2_RECORDS = 'https://api.cs2kz.org/records'
_STEAMID64 = 76561198000000001

def _csgo_runs(name: str, points: dict[int, int]) -> str:
    """Build a response with a run on each map ID"""
    data: list[dict[str, JsonValue]] = json.loads(
        fixture(f'kztimerglobal/{name}.json'))
    return json.dumps([{**data[0], 'map_id': map_id, 'points': map_points}
                       for map_id, map_points in points.items()])

def _cs2_runs(name: str, points: dict[str, float]) -> str:
    """Build a response with a run on each course"""
    data: dict[str, list[dict[str, JsonValue]]] = json.loads(
        fixture(f'cs2kz/{name}.json'))
    return json.dumps({'values': [
        {**data['values'][0], 'course': {'name': course},
         'nub_points': course_points, 'pro_points': course_points}
        for course, course_points in points.items()]})

@pytest.mark.parametrize(('mode', 'tps', 'pros'), [
    (Mode.KZT, [TierCompletions(3, 1, 2, 800)],
     [TierCompletions(4, 2, 2, 750)]),
    (Mode.VNL, [TierCompletions(1, 1, 1, 800), TierCompletions(8, 0, 1, 0)],
     [TierCompletions(1, 1, 1, 1000), TierCompletions(8, 1, 1, 500)]),
])
async def test_csgo_completions(mode: Mode, tps: list[TierCompletions],
                                pros: list[TierCompletions]) -> None:
    async with run_fake_web() as web, open_db():
        # A VNL tier of 9 is impossible.
        for map_id, name, vnl_tier in ((1, 'kz_one', 1), (2, 'kz_two', 8),
                                       (3, 'vnl_three', 9)):
            await Map.create(name=name, map_id=map_id, is_cs2=False, tier=3,
                             pro_tier=4, vnl_tier=vnl_tier,
                             vnl_pro_tier=vnl_tier)
        web.respond_query(_CSGO_RECORDS, {'has_teleports': 'true'},
                          _csgo_runs('record_tp', {1: 800}))
        # Map 9 isn't global anymore.
        web.respond_query(_CSGO_RECORDS, {'has_teleports': 'false'},
                          _csgo_runs('record_pro', {1: 1000, 2: 500, 9: 900}))
        api = CSGOAPI(timeout=5)
        try:
            completions = await get_completions(api, _STEAMID64, mode)
        finally:
            await api.close()
    assert completions == [
        Completions(Type.TP, tps, points=800, average=800, wrs=0, over_90=0,
                    over_80=1),
        Completions(Type.PRO, pros, points=1500, average=750, wrs=1,
                    over_90=0, over_80=0)]

async def test_cs2_completions() -> None:
    async with run_fake_web() as web, open_db():
        for i, (name, pro_tier) in enumerate(
                [('One', 5), ('Two', 5), ('Three', 9)], start=1):
            await Course.create(name=name, course_id=i, map_id=2, tier=4,
                                pro_tier=pro_tier, state='ranked')
        web.respond_query(
            _CS2_RECORDS, {'has_teleports': None},
            _cs2_runs('record_tp', {'One': 9000.75, 'Two': 8999.5,
                                    'Unranked': 10000.0}))
        web.respond_query(_CS2_RECORDS, {'has_teleports': 'false'},
                          _cs2_runs('record_pro', {'Two': 7999.0}))
        api = CS2API(timeout=5)
        try:
            completions = await get_completions(api, _STEAMID64, Mode.CKZ)
        finally:
            await api.close()
    assert completions == [
        Completions(Type.ANY, [TierCompletions(4, 2, 3, 9000.125)],
                    points=18000.25, average=9000.125, wrs=0, over_90=1,
                    over_80=1),
        Completions(Type.PRO, [TierCompletions(5, 1, 2, 7999)], points=7999,
                    average=7999, wrs=0, over_90=0, over_80=0)]
