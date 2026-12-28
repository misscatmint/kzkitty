"""The lists of maps in kzkitty/data/maps"""

import tomllib
from collections import defaultdict
from itertools import chain
from pathlib import Path

import pytest
from pydantic import BaseModel, TypeAdapter

import kzkitty

_MAPS = Path(kzkitty.__file__).parent / 'data' / 'maps'
_FILES = ('global', 'nonglobal', 'replaced', 'deglobaled')

class _Mapper(BaseModel):
    name: str
    steamid64: int | None = None

class _Map(BaseModel):
    mappers: list[_Mapper] = []
    bonuses: dict[int, list[_Mapper]] = {}
    by: str | None = None

_MapFile = TypeAdapter(dict[str, dict[str, _Map]])

def _load(file: str) -> dict[str, dict[str, _Map]]:
    """Load the maps in a file, by game and name"""
    text = (_MAPS / f'{file}.toml').read_text()
    return _MapFile.validate_python(tomllib.loads(text))

def _all_maps() -> list[tuple[str, str]]:
    return [(game, name) for file in _FILES
            for game, maps in _load(file).items() for name in maps]

@pytest.mark.parametrize('file', _FILES)
def test_maps_are_in_order(file: str) -> None:
    for maps in _load(file).values():
        assert list(maps) == sorted(maps)

def test_maps_are_only_listed_once() -> None:
    maps = _all_maps()
    assert [m for m in set(maps) if maps.count(m) > 1] == []

def test_replacements_are_listed() -> None:
    maps = set(_all_maps())
    replaced = {(game, m.by) for game, entries in _load('replaced').items()
                for m in entries.values()}
    assert replaced - maps == set()

def test_steam_ids_have_one_name() -> None:
    names: dict[int, set[str]] = defaultdict(set)
    for file in _FILES:
        for maps in _load(file).values():
            for m in maps.values():
                for mapper in chain(m.mappers, *m.bonuses.values()):
                    if mapper.steamid64 is not None:
                        names[mapper.steamid64].add(mapper.name)
    assert {k: v for k, v in names.items() if len(v) > 1} == {}
