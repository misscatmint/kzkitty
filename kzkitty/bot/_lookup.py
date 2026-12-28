"""Map, API, and server lookups shared by commands and refreshes"""

import asyncio
import contextlib
import logging
import re
from collections import Counter
from typing import TYPE_CHECKING, cast

from kzkitty.api.a2s import QueryAppID, QueryGame
from kzkitty.api.kz import (API, APIError, APIHTTPError, APIMap,
                            APIMapNotFoundError, api_for_game, api_for_mode,
                            get_mapper_aliases)
from kzkitty.cache import ttl_cache
from kzkitty.dns import InvalidAddressError, resolve_address
from kzkitty.models import Game, Map, Mapper, Mode
if TYPE_CHECKING:
    from kzkitty.api.a2s import QueryServer
    from kzkitty.api.kz import Server as APIServer
    from kzkitty.models import Server

# Shorter than the shortest KZKITTY_REFRESH_SERVER_MINS
_STATUS_TTL = 30
_MAP_TTL = 5 * 60

_logger = logging.getLogger('kzkitty.bot._lookup')

_public_url: str | None = None

def init_links(public_url: str | None) -> None:
    global _public_url
    _public_url = public_url

def mapper_names(courses: list[Mapper]) -> list[str]:
    """Get the names that someone is listed under, the most used one first, and
    then their aliases"""
    listed = [n for n, _ in Counter(c.name for c in courses).most_common()]
    aliases = get_mapper_aliases().get(courses[0].steamid64 or courses[0].name,
                                       [])
    names: dict[str, str] = {}
    for name in listed + aliases:
        names.setdefault(name.casefold(), name)
    return list(names.values())

def mapper_key(courses: list[Mapper]) -> str:
    """Get what tells a mapper apart: their Steam ID, or else their name"""
    return str(courses[0].steamid64 or courses[0].name)

def count_maps(courses: list[Mapper]) -> int:
    return len({(c.map_id, c.is_cs2) for c in courses})

async def get_mappers() -> list[list[Mapper]]:
    """Get the courses each mapper made in both games, starting with whoever
    made the most maps"""
    mappers: dict[int | str, list[Mapper]] = {}
    for course in await Mapper.all().order_by('name'):
        mappers.setdefault(course.steamid64 or course.name, []).append(course)
    return sorted(mappers.values(), key=count_maps, reverse=True)

async def find_mappers(search: str) -> list[list[Mapper]]:
    """Find mappers by Steam ID or name, or else by part of a name"""
    search = search.strip().casefold()
    mappers = await get_mappers()
    names = {mapper_key(m): [n.casefold() for n in mapper_names(m)]
             for m in mappers}
    return ([m for m in mappers if mapper_key(m) == search] or
            [m for m in mappers if search in names[mapper_key(m)]] or
            [m for m in mappers
             if any(search in name for name in names[mapper_key(m)])])

def map_game(db_map: Map) -> Game:
    return Game.CS2 if db_map.is_cs2 else Game.CSGO

def map_key(db_map: Map) -> str:
    """Get text that identifies a map, since both games can have the name"""
    return f'{db_map.name} ({map_game(db_map)})'

def parse_map_key(text: str) -> tuple[str, Game | None]:
    """Split a map's key into its name and game (None for just a name)"""
    match = re.fullmatch(r'(\S+) \((CSGO|CS2)\)', text, re.IGNORECASE)
    if match is None:
        return text, None
    return match[1], Game(match[2].upper())

def _other_game_mode(mode: Mode) -> Mode:
    return {Mode.KZT: Mode.CKZ,
            Mode.SKZ: Mode.CKZ,
            Mode.VNL: Mode.VNL2,
            Mode.CKZ: Mode.KZT,
            Mode.VNL2: Mode.VNL}[mode]

def mode_in_game(mode: Mode, game: Game) -> Mode:
    """Get a mode, or the closest one to it in the other game"""
    return mode if api_for_mode(mode).game == game else _other_game_mode(mode)

async def get_map(mode: Mode, map_name: str, course: str | None=None,
                   bonus: int | None=None, fallback: bool=True,
                   impossible_fallback: bool=True, search: bool=True
                   ) -> tuple[API, APIMap]:
    """Look up a map/course/bonus for a given mode.

    If the user hasn't explicitly chosen a specific mode, this will fall back
    to looking up the map for both CS:GO and CS2.
    """
    api = api_for_mode(mode)
    try:
        api_map = await api.get_map(map_name, mode, course, bonus,
                                    search=search)
    except (APIHTTPError, APIMapNotFoundError) as e:
        if not fallback:
            raise
        mode = _other_game_mode(mode)
        if isinstance(e, APIHTTPError):
            _logger.exception('API HTTP error during map lookup')
        api = api_for_mode(mode)
        api_map = await api.get_map(map_name, mode, course, bonus,
                                    search=search)

    # If a player asks for a map impossible for their default mode (and an
    # explicit mode isn't set), try to return the map in a more possible mode
    # so times can still be shown.
    #
    # Note that on CSGO impossible is None for bonuses as we can't easily get
    # map record filters for all bonuses from the API. Automatic fallback
    # therefore isn't possible in this case.
    if api_map.impossible and impossible_fallback:
        old_mode = mode
        if api_map.name.startswith('vnl_'):
            mode = Mode.VNL
        elif api_map.name.startswith('skz_'):
            mode = Mode.SKZ
        else:
            mode = {Mode.KZT: Mode.KZT,
                    Mode.SKZ: Mode.KZT,
                    Mode.VNL: Mode.KZT,
                    Mode.CKZ: Mode.VNL2,
                    Mode.VNL2: Mode.CKZ}[mode]
        if mode != old_mode:
            old_api = api
            old_api_map = api_map
            api = api_for_mode(mode)
            api_map = await api.get_map(map_name, mode, course, bonus,
                                        search=search)
            if api_map.impossible:
                # This is unlikely to be possible, but if falling back
                # produces another impossible map response, we return things
                # in the original mode to avoid confusion around tiers, etc.
                return old_api, old_api_map

    return api, api_map

@ttl_cache(_MAP_TTL)
async def _find_map(mode: Mode, name: str) -> tuple[API, APIMap] | None:
    try:
        return await get_map(mode, name, fallback=False, search=False)
    except APIMapNotFoundError:
        return None

async def get_server_map(server: QueryServer, mode: Mode | None
                          ) -> tuple[API | None, APIMap | None]:
    api = api_map = None
    if mode is None:
        mode = ({QueryGame.CSGO: Mode.KZT, QueryGame.CS2: Mode.CKZ}
                .get(cast('QueryGame', server.game)))
    if mode is not None:
        try:
            found = await _find_map(mode, server.map_name)
        except APIError:
            _logger.exception('API error during server query')
            found = None
        api, api_map = found or (api_for_mode(mode), None)
    return api, api_map

@ttl_cache(_STATUS_TTL)
async def api_is_up(api: API) -> bool:
    try:
        return await api.is_up()
    except Exception:
        _logger.exception('Checking the %s API failed', api.game)
        return False

@ttl_cache(_STATUS_TTL)
async def _get_api_servers(api: API) -> list[APIServer]:
    return await api.get_servers()

async def find_api_server(api: API, host: str, ip: str, port: int
                          ) -> APIServer | None:
    """Find a game server in the API's server list"""
    servers = [s for s in await _get_api_servers(api) if s.port == port]
    servers.sort(key=lambda s: not s.connected)
    for server in servers:
        if server.host.lower() in {host.lower(), ip}:
            return server
    try:
        async with asyncio.timeout(api.timeout):
            for server in servers:
                with contextlib.suppress(InvalidAddressError):
                    server_ip, _ = await resolve_address(server.host, port)
                    if server_ip == ip:
                        return server
    except TimeoutError:
        _logger.info('Looking up API servers for %s:%d timed out', host, port)
    return None

async def get_cs2_connections() -> dict[int, bool] | None:
    """Get whether each CS2 server is connected to the API, by server ID (or
    None if the API is unavailable)"""
    try:
        servers = await _get_api_servers(api_for_game(Game.CS2))
    except Exception:
        _logger.exception('Getting CS2 API servers failed')
        return None
    return {s.id: s.connected for s in servers}

def is_connected(db_server: Server, connections: dict[int, bool] | None
                  ) -> bool | None:
    """Check if a server is connected to the CS2 API (None if unknown)"""
    if db_server.cs2_server_id is None:
        return None
    if connections is None:
        return False
    return connections.get(db_server.cs2_server_id)

def get_ip_link(db_server: Server, server: QueryServer) -> str | None:
    """Link to the sidecar's redirect for joining the server, if possible"""
    if _public_url is None or server.connect_url() is None:
        return None
    return f'{_public_url}/connect/{db_server.address}'

def needs_connect_hint(server: QueryServer, ip_link: str | None) -> bool:
    # Steam drops the connect command if it has to start standalone CS:GO.
    return ip_link is not None and server.app_id == QueryAppID.CSGO
