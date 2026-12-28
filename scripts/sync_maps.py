"""Sync the lists of maps in kzkitty/data/maps with the global APIs"""

import asyncio
import json
import re
import tomllib
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from kzkitty.api.http import make_http_pool

_MAPS = Path(__file__).parents[1] / 'kzkitty' / 'data' / 'maps'
_CSGO_URL = 'https://kztimerglobal.com/api/v2.0/maps?limit=9999'
_CS2_URL = 'https://api.cs2kz.org/maps?limit=10000&offset=0'
_WORKSHOP_URL = ('https://api.steampowered.com/ISteamRemoteStorage/'
                 'GetPublishedFileDetails/v1/')

# Each entry starts with the map's table, or with comments right above it.
_ENTRY_START = re.compile(r'\n\n(?=(?:#.*\n)*\[(?:csgo|cs2)\.)')

# Whether it's a CS2 map, and its name. The files are in this order.
type _Key = tuple[bool, str]

class _CSGOMap(BaseModel):
    name: str
    validated: bool
    updated_on: datetime
    workshop_url: str | None

class _CS2Map(BaseModel):
    name: str
    state: str

class _CS2Maps(BaseModel):
    values: list[_CS2Map]

class _WorkshopFile(BaseModel):
    publishedfileid: str
    result: int

class _WorkshopFiles(BaseModel):
    publishedfiledetails: list[_WorkshopFile]

class _WorkshopResponse(BaseModel):
    response: _WorkshopFiles

_CSGOMaps = TypeAdapter(list[_CSGOMap])

class _MapFile:
    """A list of maps, with the text of each entry kept as it was written"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._header, *entries = _ENTRY_START.split(path.read_text().rstrip())
        self.entries = {_key(entry): entry for entry in entries}

    def save(self) -> None:
        entries = [self.entries[key] for key in sorted(self.entries)]
        self._path.write_text('\n\n'.join([self._header, *entries]) + '\n')

def _key(entry: str) -> _Key:
    [(game, maps)] = tomllib.loads(entry).items()
    [name] = maps
    return game == 'cs2', name

def _new_entry(name: str) -> str:
    key = name if re.fullmatch(r'[A-Za-z0-9_-]+', name) else json.dumps(name)
    return f'[csgo.{key}]'

def _to_global(entry: str, api_map: _CSGOMap | None, link: str | None) -> str:
    """Convert an entry from any of the files to one for global.toml

    CS:GO maps get what's missing from the API's map and workshop link. The
    API doesn't have mappers, so those are left empty.
    """
    table, *originals = entry.split('\n\n')
    lines = [line for line in table.split('\n')
             if not re.match(r'#|(by|reason|times_moved) =', line)]
    keys = {line.partition(' =')[0] for line in lines}
    if api_map is not None:
        if 'mappers' not in keys:
            lines.insert(1, 'mappers = []')
        if 'released' not in keys:
            if link is not None and 'workshop' not in keys:
                lines.append(f'workshop = "{link}"')
            lines.append(f'released = {api_map.updated_on.date()}')
    return '\n\n'.join(['\n'.join(lines), *originals])

async def _request(method: str, url: str,
                   fields: dict[str, str] | None=None) -> bytes:
    pool = make_http_pool(timeout=30)
    try:
        r = await pool.request(method, url, fields=fields,
                               encode_multipart=False)
        if r.status != 200:
            raise RuntimeError(f"Couldn't get {url} (HTTP {r.status})")
        return await r.data
    finally:
        await pool.clear()

async def _workshop_links(maps: list[_CSGOMap]) -> dict[str, str]:
    """Get the workshop links of maps, by name, if their pages still exist"""
    ids = {m.name: found[1] for m in maps
           if (found := re.search(r'\bid=(\d+)', m.workshop_url or ''))}
    if not ids:
        return {}
    fields = {f'publishedfileids[{i}]': workshop_id
              for i, workshop_id in enumerate(ids.values())}
    fields['itemcount'] = str(len(ids))
    files = _WorkshopResponse.model_validate_json(
        await _request('POST', _WORKSHOP_URL, fields)).response
    found_ids = {f.publishedfileid for f in files.publishedfiledetails
                 if f.result == 1}
    return {name: 'https://steamcommunity.com/sharedfiles/filedetails/?id='
                  f'{workshop_id}'
            for name, workshop_id in ids.items() if workshop_id in found_ids}

async def sync_maps(directory: Path) -> dict[str, list[str]]:
    """Add new global maps, and move maps that became global or no longer are

    Entries that are already in the right file aren't changed. This returns
    the names of maps to report, by what to say about them.
    """
    api_maps = _CSGOMaps.validate_json(await _request('GET', _CSGO_URL))
    csgo_maps = {m.name: m for m in api_maps if m.validated}
    cs2_maps = _CS2Maps.model_validate_json(await _request('GET', _CS2_URL))
    cs2_names = {m.name for m in cs2_maps.values if m.state == 'approved'}

    global_maps = _MapFile(directory / 'global.toml')
    deglobaled = _MapFile(directory / 'deglobaled.toml')
    others = [_MapFile(directory / 'nonglobal.toml'),
              _MapFile(directory / 'replaced.toml'), deglobaled]
    added: list[str] = []
    moved: list[str] = []
    removed: list[str] = []
    ports: list[str] = []

    is_global = ({(False, name) for name in csgo_maps} |
                 {(True, name) for name in cs2_names})
    new = sorted(is_global - global_maps.entries.keys())
    links = await _workshop_links([csgo_maps[name] for is_cs2, name in new
                                   if not is_cs2])
    for key in new:
        is_cs2, name = key
        listed = [f.entries.pop(key) for f in others if key in f.entries]
        if listed:
            entry = listed[0]
            moved.append(name)
        elif not is_cs2:
            entry = _new_entry(name)
            added.append(name)
        else:
            if any((False, name) in f.entries for f in [global_maps, *others]):
                ports.append(name)
            continue
        api_map = None if is_cs2 else csgo_maps[name]
        global_maps.entries[key] = _to_global(entry, api_map,
                                              links.get(name))

    for key in sorted(global_maps.entries.keys() - is_global):
        deglobaled.entries[key] = global_maps.entries.pop(key)
        removed.append(key[1])

    for map_file in [global_maps, *others]:
        map_file.save()

    no_mappers = [name for (_, name), entry in
                  sorted(global_maps.entries.items())
                  if '\nmappers = []' in entry]
    return {
        'Added to global.toml': added,
        'Moved to global.toml': moved,
        'Moved to deglobaled.toml (add the reason, or move to replaced.toml)':
            removed,
        'No mappers in global.toml': no_mappers,
        'CS2 maps not listed, but named like a CS:GO map': ports,
    }

def main() -> None:
    for message, names in asyncio.run(sync_maps(_MAPS)).items():
        if names:
            print(f'{message}:', *names, sep='\n  ')

if __name__ == '__main__':
    main()
