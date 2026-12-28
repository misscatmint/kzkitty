"""Syncing the lists of maps with the global APIs"""

import json
from contextlib import asynccontextmanager
from pathlib import Path
from shutil import copytree
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from pydantic import JsonValue

import pytest

import kzkitty
from scripts.sync_maps import sync_maps
from tests.web import FakeWeb, fixture, run_fake_web

_MAPS = Path(kzkitty.__file__).parent / 'data' / 'maps'
_CSGO_URL = 'https://kztimerglobal.com/api/v2.0/maps'
_CS2_URL = 'https://api.cs2kz.org/maps'
_WORKSHOP_URL = ('https://api.steampowered.com/ISteamRemoteStorage/'
                 'GetPublishedFileDetails/v1/')

_WORKSHOP = 'https://steamcommunity.com/sharedfiles/filedetails/?id='
_APRICITY = f"""\
[csgo.bkz_apricity_v3]
mappers = [
    {{name = "Badges", steamid64 = 76561197983438223}},
    {{name = "Zach47", steamid64 = 76561197983014207}},
]
workshop = "{_WORKSHOP}1986459033"
released = 2020-02-11

[[csgo.bkz_apricity_v3.originals]]
game = "CS:S"
name = "bhop_apricity"
"""
_BLACKROCK = f"""\
[csgo.bkz_blackrockshooter_vzp]
mappers = [{{name = "Reborn"}}]
workshop = "{_WORKSHOP}491358151"
released = 2018-01-09
"""
_BONUS = f"""\
[csgo.bkz_bonus_z1]
mappers = [{{name = "zPrince"}}]
workshop = "{_WORKSHOP}509297499"
released = 2018-01-09
"""
_GROTTO = f"""\
[cs2.kz_grotto]
workshop = "{_WORKSHOP}3121168339"

[[cs2.kz_grotto.originals]]
game = "CS:GO"
name = "kz_grotto"
"""
_REPLACED = """\
# The new version was removed.
[csgo.bkz_blackrockshooter_vzp]
by = "bkz_bonus_z1"
times_moved = true
released = 2018-01-09
"""
_NO_MAPPERS = """\
[csgo.bkz_blackrockshooter_vzp]
mappers = []
released = 2018-01-09
"""
_GLOBAL = [_APRICITY, _BLACKROCK, _BONUS, _GROTTO]

def _write(directory: Path, files: dict[str, list[str]]) -> None:
    for name in ('global', 'nonglobal', 'replaced', 'deglobaled'):
        text = '\n'.join([f'# The {name} maps\n', *files.get(name, [])])
        (directory / f'{name}.toml').write_text(text)

def _read(directory: Path, name: str) -> str:
    return (directory / f'{name}.toml').read_text()

def _expected(name: str, entries: list[str]) -> str:
    return '\n'.join([f'# The {name} maps\n', *entries]).rstrip() + '\n'

@asynccontextmanager
async def _running() -> AsyncGenerator[FakeWeb]:
    async with run_fake_web() as web:
        web.respond(_CSGO_URL, fixture('kztimerglobal/maps.json'))
        web.respond(_CS2_URL, fixture('cs2kz/maps.json'))
        web.respond(_WORKSHOP_URL, fixture('steam/workshop_file.json'))
        yield web

async def _sync(directory: Path) -> dict[str, list[str]]:
    async with _running():
        report = await sync_maps(directory)
    return {message: names for message, names in report.items() if names}

async def test_adds_new_maps_in_order(tmp_path: Path) -> None:
    _write(tmp_path, {'global': [_APRICITY, _BONUS, _GROTTO]})
    assert await _sync(tmp_path) == {
        'Added to global.toml': ['bkz_blackrockshooter_vzp'],
        'No mappers in global.toml': ['bkz_blackrockshooter_vzp'],
    }
    added = _BLACKROCK.replace('[{name = "Reborn"}]', '[]')
    assert _read(tmp_path, 'global') == _expected(
        'global', [_APRICITY, added, _BONUS, _GROTTO])

async def test_leaves_out_workshop_page_that_is_gone(tmp_path: Path) -> None:
    _write(tmp_path, {'global': [_APRICITY, _BONUS, _GROTTO]})
    async with _running() as web:
        web.respond(_WORKSHOP_URL, fixture('steam/workshop_file_gone.json'))
        await sync_maps(tmp_path)
    assert _read(tmp_path, 'global') == _expected(
        'global', [_APRICITY, _NO_MAPPERS, _BONUS, _GROTTO])

async def test_quotes_names_that_need_it(tmp_path: Path) -> None:
    _write(tmp_path, {'global': _GLOBAL})
    async with _running() as web:
        maps: list[dict[str, JsonValue]] = json.loads(
            fixture('kztimerglobal/maps.json'))
        web.respond_json(_CSGO_URL, [
            *maps, {**maps[0], 'name': 'kz_intercourse!',
                    'workshop_url': None}])
        await sync_maps(tmp_path)
    assert ('[csgo."kz_intercourse!"]\nmappers = []\nreleased = 2021-06-29\n'
            in _read(tmp_path, 'global'))

@pytest.mark.parametrize(('source', 'entry', 'expected'), [
    ('nonglobal',
     _BLACKROCK.replace('released = 2018-01-09\n', ''), _BLACKROCK),
    ('nonglobal', '[csgo.bkz_blackrockshooter_vzp]\n',
     _BLACKROCK.replace('[{name = "Reborn"}]', '[]')),
    ('deglobaled',
     _BLACKROCK.replace('released', 'reason = "Too hard"\nreleased'),
     _BLACKROCK),
    ('replaced', _REPLACED, _NO_MAPPERS),
])
async def test_moves_maps_that_became_global(
        source: str, entry: str, expected: str, tmp_path: Path) -> None:
    _write(tmp_path, {'global': [_APRICITY, _BONUS, _GROTTO],
                      source: [entry]})
    report = await _sync(tmp_path)
    assert report['Moved to global.toml'] == ['bkz_blackrockshooter_vzp']
    assert _read(tmp_path, 'global') == _expected(
        'global', [_APRICITY, expected, _BONUS, _GROTTO])
    assert _read(tmp_path, source) == _expected(source, [])

async def test_moves_cs2_map_that_became_global_again(tmp_path: Path) -> None:
    _write(tmp_path, {'global': _GLOBAL[:3], 'deglobaled': [_GROTTO]})
    assert await _sync(tmp_path) == {'Moved to global.toml': ['kz_grotto']}
    assert _read(tmp_path, 'global') == _expected('global', _GLOBAL)

async def test_moves_maps_that_are_no_longer_global(tmp_path: Path) -> None:
    checkmate = _GROTTO.replace('kz_grotto', 'kz_checkmate')
    old = _APRICITY.replace('bkz_apricity_v3', 'bkz_old')
    _write(tmp_path, {'global': [*_GLOBAL[:3], old, checkmate, _GROTTO]})
    [names] = (await _sync(tmp_path)).values()
    assert names == ['bkz_old', 'kz_checkmate']
    assert _read(tmp_path, 'global') == _expected('global', _GLOBAL)
    assert _read(tmp_path, 'deglobaled') == _expected(
        'deglobaled', [old, checkmate])

async def test_reports_possible_cs2_ports(tmp_path: Path) -> None:
    _write(tmp_path, {'global': _GLOBAL[:3],
                      'nonglobal': ['[csgo.kz_grotto]\n']})
    assert await _sync(tmp_path) == {
        'CS2 maps not listed, but named like a CS:GO map': ['kz_grotto']}
    assert _read(tmp_path, 'global') == _expected('global', _GLOBAL[:3])

async def test_leaves_files_alone_if_an_api_fails(tmp_path: Path) -> None:
    _write(tmp_path, {})
    async with _running() as web:
        web.respond(_CS2_URL, status=503)
        with pytest.raises(RuntimeError, match='HTTP 503'):
            await sync_maps(tmp_path)
    assert _read(tmp_path, 'global') == '# The global maps\n'

async def test_keeps_the_text_of_the_real_files(tmp_path: Path) -> None:
    """Without any global maps, every entry moves but none are rewritten"""
    copytree(_MAPS, tmp_path, dirs_exist_ok=True)
    async with _running() as web:
        web.respond_json(_CSGO_URL, [])
        web.respond_json(_CS2_URL, {'values': []})
        await sync_maps(tmp_path)
    for name in ('nonglobal', 'replaced', 'aliases'):
        assert _read(tmp_path, name) == _read(_MAPS, name)

    def lines(directory: Path) -> list[str]:
        return sorted(line for name in ('global', 'deglobaled')
                      for line in _read(directory, name).split('\n'))

    assert lines(tmp_path) == lines(_MAPS)
