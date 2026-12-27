import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, NamedTuple, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping
    from datetime import datetime, timedelta

from kzkitty.api.http import AsyncPoolManager, make_http_pool
from kzkitty.cache import TTLCache
from kzkitty.dns import InvalidAddressError, resolve_address
from kzkitty.models import Game, Map, Mode, Type

# Shorter than the shortest KZKITTY_REFRESH_SERVER_MINS
_STATUS_TTL = 30
_RECORDS_TTL = 5 * 60
_PROFILE_TTL = 5 * 60
_MAX_POSSIBLE_TIER = 8
MAP_TTL = 60 * 60

_logger = logging.getLogger('kzkitty.api.kz._base')

class APIError(Exception):
    pass

class APIUninitializedError(APIError):
    pass

class APIHTTPError(APIError):
    pass

class APIDataError(APIError):
    pass

class APIMapError(APIError):
    pass

class APIMapNotFoundError(APIMapError):
    pass

class APIMapAmbiguousError(APIMapError):
    def __init__(self, db_maps: list[Map]) -> None:
        self.db_maps: list[Map] = db_maps
        super().__init__()

@dataclass
class APIMap:
    name: str
    mode: Mode
    bonus: int | None
    course: str | None
    tier: int | None
    tier_name: str | None
    pro_tier: int | None
    pro_tier_name: str | None
    max_tier: int
    impossible: bool | None
    has_tp_wrs: bool
    url: str
    thumbnail_url: str

@dataclass
class PersonalBest:
    id: int
    steamid64: int
    player_name: str | None
    player_url: str
    map: APIMap
    time: timedelta
    teleports: int
    points: int
    point_scale: int
    place: int | None
    date: datetime
    server: str

class Rank(StrEnum):
    UNKNOWN = 'Unknown'
    NEW = 'New'
    BEGINNER_MINUS = 'Beginner-'
    BEGINNER = 'Beginner'
    BEGINNER_PLUS = 'Beginner+'
    AMATEUR_MINUS = 'Amateur-'
    AMATEUR = 'Amateur'
    AMATEUR_PLUS = 'Amateur+'
    CASUAL_MINUS = 'Casual-'
    CASUAL = 'Casual'
    CASUAL_PLUS = 'Casual+'
    REGULAR_MINUS = 'Regular-'
    REGULAR = 'Regular'
    REGULAR_PLUS = 'Regular+'
    SKILLED_MINUS = 'Skilled-'
    SKILLED = 'Skilled'
    SKILLED_PLUS = 'Skilled+'
    EXPERT_MINUS = 'Expert-'
    EXPERT = 'Expert'
    EXPERT_PLUS = 'Expert+'
    SEMIPRO = 'Semipro'
    PRO = 'Pro'
    MASTER = 'Master'
    LEGEND = 'Legend'

@dataclass
class Profile:
    name: str | None
    mode: Mode
    rank: Rank
    points: int
    average: int | None
    url: str

@dataclass
class TierCompletions:
    """How much of a tier a player has finished, and their average points"""
    tier: int
    finished: int
    total: int
    average: int

@dataclass
class CategoryCompletions:
    """A player's TP, PRO or overall completions of each tier that has maps,
    their total and average points, and how many are WRs or worth at least 90%
    or 80% of a WR's points (each is only counted once)"""
    name: str
    tiers: list[TierCompletions]
    max_tier: int
    points: int | None
    point_scale: int
    average: int
    wrs: int
    over_90: int
    over_80: int

def _average(points: list[float]) -> int:
    return int(sum(points) / len(points)) if points else 0

def category_completions[K: Hashable](name: str,
                                      tiers: Mapping[K, int | None],
                                      max_tier: int,
                                      points: Mapping[K, float],
                                      point_scale: int,
                                      point_sums: bool
                                      ) -> CategoryCompletions:
    """Count completions from the tier of every map (or course), the points of
    every finished one, and the points of a WR"""
    tier_list: list[TierCompletions] = []
    finished: list[float] = []
    for tier in range(1, _MAX_POSSIBLE_TIER + 1):
        keys = [key for key, key_tier in tiers.items() if key_tier == tier]
        if not keys:
            continue
        tier_finished = [points[key] for key in keys if key in points]
        tier_list.append(TierCompletions(tier, len(tier_finished), len(keys),
                                         _average(tier_finished)))
        finished += tier_finished
    total = int(sum(finished)) if point_sums else None
    wrs = sum(p >= point_scale for p in finished)
    over_90 = sum(p >= point_scale * 0.9 for p in finished) - wrs
    over_80 = sum(p >= point_scale * 0.8 for p in finished) - wrs - over_90
    return CategoryCompletions(name, tier_list, max_tier, total, point_scale,
                               _average(finished), wrs, over_90, over_80)

@dataclass
class Server:
    id: int
    host: str
    port: int
    connected: bool

class RefreshMapDBResult(NamedTuple):
    new: int
    updated: int
    deleted: int

class API(ABC):
    game: ClassVar[Game]

    def __init__(self, timeout: int | None=None) -> None:
        self.timeout = timeout
        self._pool: AsyncPoolManager = make_http_pool(timeout=timeout)
        self._up: TTLCache[None, bool] = TTLCache(_STATUS_TTL)
        self._servers: TTLCache[None, list[Server]] = TTLCache(_STATUS_TTL)
        self._wrs: TTLCache[tuple[str, Mode, str | None, int | None],
                            list[PersonalBest]] = TTLCache(_RECORDS_TTL)
        self._profiles: TTLCache[tuple[int, Mode], Profile] = (
            TTLCache(_PROFILE_TTL))
        self._completions: TTLCache[tuple[int, Mode],
                                    list[CategoryCompletions]] = (
            TTLCache(_PROFILE_TTL))

    @abstractmethod
    async def close(self) -> None:
        ...

    async def is_up(self) -> bool:
        return await self._up.get(None, self._fetch_is_up)

    @abstractmethod
    async def _fetch_is_up(self) -> bool:
        ...

    async def get_servers(self) -> list[Server]:
        return await self._servers.get(None, self._fetch_servers)

    @abstractmethod
    async def _fetch_servers(self) -> list[Server]:
        ...

    async def get_server(self, host: str, ip: str, port: int
                         ) -> Server | None:
        servers = [s for s in await self.get_servers() if s.port == port]
        servers.sort(key=lambda s: not s.connected)
        for server in servers:
            if server.host.lower() in {host.lower(), ip}:
                return server
        try:
            async with asyncio.timeout(self.timeout):
                for server in servers:
                    with contextlib.suppress(InvalidAddressError):
                        server_ip, _ = await resolve_address(server.host, port)
                        if server_ip == ip:
                            return server
        except TimeoutError:
            _logger.info('Looking up API servers for %s:%d timed out', host,
                         port)
        return None

    @abstractmethod
    async def refresh_map_db(self) -> RefreshMapDBResult:
        ...

    @abstractmethod
    async def get_map(self, name: str, mode: Mode, course: str | None=None,
                      bonus: int | None=None, search: bool=False) -> APIMap:
        ...

    @abstractmethod
    async def get_workshop_thumbnail_url(self, name: str) -> str | None:
        ...

    @abstractmethod
    async def get_pb(self, steamid64: int, api_map: APIMap,
                     tp_type: Type=Type.ANY) -> PersonalBest | None:
        ...

    @abstractmethod
    async def get_latest(self, steamid64: int, mode: Mode,
                         tp_type: Type=Type.ANY) -> PersonalBest | None:
        ...

    async def get_wrs(self, api_map: APIMap) -> list[PersonalBest]:
        key = api_map.name, api_map.mode, api_map.course, api_map.bonus
        return await self._wrs.get(key, lambda: self._fetch_wrs(api_map))

    @abstractmethod
    async def _fetch_wrs(self, api_map: APIMap) -> list[PersonalBest]:
        ...

    async def get_profile(self, steamid64: int, mode: Mode) -> Profile:
        return await self._profiles.get(
            (steamid64, mode), lambda: self._fetch_profile(steamid64, mode))

    @abstractmethod
    async def _fetch_profile(self, steamid64: int, mode: Mode) -> Profile:
        ...

    async def get_completions(self, steamid64: int, mode: Mode
                              ) -> list[CategoryCompletions]:
        """Count the maps (or CS2 courses) that a player has finished, by TP
        and PRO in CS:GO, or overall and PRO in CS2"""
        return await self._completions.get(
            (steamid64, mode),
            lambda: self._fetch_completions(steamid64, mode))

    @abstractmethod
    async def _fetch_completions(self, steamid64: int, mode: Mode
                                 ) -> list[CategoryCompletions]:
        ...
