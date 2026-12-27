from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, NamedTuple, TYPE_CHECKING
if TYPE_CHECKING:
    from datetime import datetime, timedelta

from tortoise.exceptions import DoesNotExist

from kzkitty.api.http import AsyncPoolManager, make_http_pool
from kzkitty.models import Game, Map, Mapper, Mode, Type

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

@dataclass(frozen=True)
class APIMapper:
    name: str
    steamid64: int | None

@dataclass(frozen=True)
class APIMap:
    name: str
    mode: Mode
    bonus: int | None
    course: str | None
    is_main_course: bool
    tier: int | None
    tier_name: str | None
    pro_tier: int | None
    pro_tier_name: str | None
    max_tier: int
    mappers: tuple[APIMapper, ...]
    impossible: bool | None
    has_tp_wrs: bool
    url: str
    thumbnail_url: str

@dataclass
class Record:
    id: int
    steamid64: int
    player_name: str | None
    player_url: str
    map: APIMap
    time: timedelta
    teleports: int
    points: float
    point_scale: int
    place: int | None
    date: datetime
    server: str

@dataclass
class APICourse:
    """A course of a CS2 map, or the main course of a CS:GO map (which has no
    name)"""
    map_id: int
    name: str | None
    tier: int | None
    pro_tier: int | None

@dataclass
class ShallowRecord:
    """A run, with only the names and IDs of its map and course"""
    id: int
    map_id: int
    map_name: str | None
    course: str | None
    time: timedelta
    teleports: int
    points: float
    date: datetime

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
    points: float
    average: float | None
    url: str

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

def mappers_of(mappers: list[Mapper], course_id: int
               ) -> tuple[APIMapper, ...]:
    """Pick out the mappers of one of a map's courses"""
    return tuple(APIMapper(name=m.name, steamid64=m.steamid64)
                 for m in mappers if m.course_id == course_id)

class API(ABC):
    """A game's global API.

    A WR is worth point_scale points. Profiles count a player's runs by each
    of profile_types, and profile_points_are_sum is whether a profile's points
    are the sum of its runs' points.
    """
    game: ClassVar[Game]
    point_scale: ClassVar[int]
    profile_types: ClassVar[tuple[Type, ...]]
    profile_points_are_sum: ClassVar[bool]

    def __init__(self, timeout: int | None=None) -> None:
        self.timeout = timeout
        self._pool: AsyncPoolManager = make_http_pool(timeout=timeout)

    @abstractmethod
    async def close(self) -> None:
        ...

    @abstractmethod
    async def is_up(self) -> bool:
        ...

    @abstractmethod
    async def get_servers(self) -> list[Server]:
        ...

    @abstractmethod
    async def refresh_map_db(self) -> RefreshMapDBResult:
        ...

    async def _find_db_map(self, name: str, search: bool) -> Map | None:
        """Find a map in the database by name, or by part of it if searching"""
        is_cs2 = self.game == Game.CS2
        try:
            return await Map.get(name__iexact=name, is_cs2=is_cs2)
        except DoesNotExist:
            if not search:
                return None
        db_maps = await Map.filter(name__icontains=name, is_cs2=is_cs2)
        if len(db_maps) > 1:
            raise APIMapAmbiguousError(db_maps)
        return db_maps[0] if db_maps else None

    async def _db_mappers(self, map_id: int) -> list[Mapper]:
        """Get the mappers of all of a map's courses from the database"""
        return await Mapper.filter(
            map_id=map_id, is_cs2=self.game == Game.CS2).order_by('id')

    async def _courses_by(self, mapper: APIMapper, main_id: int
                          ) -> list[tuple[Map, int]]:
        """Get the courses someone made, and their maps, newest map first.

        Other courses are left out if they made the map's main one.
        """
        rows = Mapper.filter(steamid64=mapper.steamid64,
                             is_cs2=self.game == Game.CS2)
        if mapper.steamid64 is None:
            rows = rows.filter(name=mapper.name)
        course_ids: dict[int, list[int]] = {}
        for row in await rows.order_by('course_id'):
            course_ids.setdefault(row.map_id, []).append(row.course_id)
        db_maps = await Map.filter(
            map_id__in=course_ids,
            is_cs2=self.game == Game.CS2).order_by('-map_id')
        return [(db_map, course_id) for db_map in db_maps
                for course_id in ([main_id]
                                  if main_id in course_ids[db_map.map_id]
                                  else course_ids[db_map.map_id])]

    async def _update_mappers(self, map_id: int, mappers: list[Mapper]
                              ) -> bool:
        """Replace a map's mappers in the database, unless they're the same"""
        db_mappers = await self._db_mappers(map_id)
        if ([(m.course_id, m.name, m.steamid64) for m in db_mappers] ==
            [(m.course_id, m.name, m.steamid64) for m in mappers]):
            return False
        await Mapper.filter(map_id=map_id,
                            is_cs2=self.game == Game.CS2).delete()
        await Mapper.bulk_create(mappers)
        return True

    @abstractmethod
    async def get_map(self, name: str, mode: Mode, course: str | None=None,
                      bonus: int | None=None, search: bool=False) -> APIMap:
        ...

    @abstractmethod
    async def get_maps_by(self, mapper: APIMapper, mode: Mode
                          ) -> list[APIMap]:
        """Get the maps someone made from the database, newest first.

        If they didn't make a map's main course, this has each of the courses
        or bonuses they did make.
        """
        ...

    @abstractmethod
    async def get_workshop_thumbnail_url(self, name: str) -> str | None:
        ...

    @abstractmethod
    async def get_pb(self, steamid64: int, api_map: APIMap,
                     tp_type: Type=Type.ANY) -> Record | None:
        ...

    @abstractmethod
    async def get_recent(self, steamid64: int, mode: Mode, limit: int,
                         tp_type: Type=Type.ANY) -> list[Record]:
        """Get a player's most recent personal bests, newest first.

        In CS:GO, these have no places, which take a request each.
        """
        ...

    @abstractmethod
    async def get_latest(self, steamid64: int, mode: Mode,
                         tp_type: Type=Type.ANY) -> Record | None:
        ...

    @abstractmethod
    async def get_wrs(self, api_map: APIMap) -> list[Record]:
        ...

    @abstractmethod
    async def get_profile(self, steamid64: int, mode: Mode) -> Profile:
        ...

    @abstractmethod
    def max_possible_tier(self, mode: Mode) -> int:
        """Get the highest tier of a map that isn't impossible"""
        ...

    @abstractmethod
    async def get_courses(self, mode: Mode) -> list[APICourse]:
        """Get the ranked courses from the database, leaving out maps made for
        another mode"""
        ...

    @abstractmethod
    async def get_pbs(self, steamid64: int, mode: Mode, tp_type: Type=Type.ANY
                      ) -> list[ShallowRecord]:
        """Get a player's best run on each course.

        In CS:GO, this only has main courses, and Type.ANY gets both the best
        TP and PRO runs.
        """
        ...
