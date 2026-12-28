import logging
import re
import tomllib
from datetime import datetime, timedelta, UTC
from functools import cache
from pathlib import Path
from typing import Annotated, override
from urllib.parse import quote, quote_plus, urlencode

from pydantic import (AfterValidator, BaseModel, Field, TypeAdapter,
                      ValidationError)
from tortoise.exceptions import DoesNotExist
from tortoise.transactions import in_transaction

from kzkitty.api.http import HTTPError
from kzkitty.api.kz._base import (API, APICourse, APIDataError, APIError,
                                  APIHTTPError, APIMap, APIMapError,
                                  APIMapNotFoundError, APIMapper, Profile, Rank,
                                  Record, RefreshMapDBResult, Server,
                                  ShallowRecord, mappers_of)
from kzkitty.models import Game, Map, Mapper, Mode, Type

_MAPS = Path(__file__).parents[2] / 'data' / 'maps'

_logger = logging.getLogger('kzkitty.api.kz.csgo')

class _APIMap(BaseModel):
    id: int
    name: str
    difficulty: int
    validated: bool

class _APIMapRecordFilter(BaseModel):
    id: int
    map_id: int
    stage: int
    mode_id: int
    tickrate: int
    has_teleports: bool

class _VNLMap(BaseModel):
    id: int
    tp_tier: int = Field(alias='tpTier')
    pro_tier: int = Field(alias='proTier')

def _utc_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC)

class _APIRecord(BaseModel):
    id: int
    steamid64: int
    player_name: str | None
    map_id: int
    map_name: str | None
    stage: int
    time: timedelta
    teleports: int
    points: int
    created_on: Annotated[datetime, AfterValidator(_utc_datetime)]
    server_name: str | None

class _APIPlayerRank(BaseModel):
    player_name: str | None
    points: int
    average: float

class _Mapper(BaseModel, extra='forbid'):
    name: str
    steamid64: int | None = None

class _MapEntry(BaseModel):
    mappers: list[_Mapper]
    bonuses: dict[int, list[_Mapper]] = {}

class _MapperAliases(BaseModel, extra='forbid'):
    name: str
    steamid64: int | None = None
    aliases: list[str]

class _MapperAliasList(BaseModel):
    aliases: list[_MapperAliases]

class _GlobalMaps(BaseModel):
    csgo: dict[str, _MapEntry]

_APIMapResult: TypeAdapter[_APIMap | None] = TypeAdapter(_APIMap | None)
_APIMapList = TypeAdapter(list[_APIMap])
_VNLMapList = TypeAdapter(list[_VNLMap])
_APIMapRecordFilterList = TypeAdapter(list[_APIMapRecordFilter])
_APIRecordList = TypeAdapter(list[_APIRecord])
_APIPlayerRankList = TypeAdapter(list[_APIPlayerRank])
_APIPlace = TypeAdapter(int)

def _tier_name(tier: int | None, mode: Mode) -> str:
    if mode == Mode.VNL:
        names = {1: 'Very Easy', 2: 'Easy', 3: 'Medium', 4: 'Advanced',
                 5: 'Hard', 6: 'Very Hard', 7: 'Extreme', 8: 'Death',
                 9: 'Unfeasible', 10: 'Impossible'}
    else:
        names = {1: 'Very Easy', 2: 'Easy', 3: 'Medium', 4: 'Hard',
                 5: 'Very Hard', 6: 'Extreme', 7: 'Death'}
    return names.get(tier or -1, 'Unknown')

def _is_other_mode_map(name: str, mode: Mode) -> bool:
    """Check if a map is only possible in another mode"""
    return ((name.startswith('vnl_') and mode != Mode.VNL) or
            (name.startswith('skz_') and mode not in {Mode.SKZ, Mode.VNL}))

def _profile_url(steamid64: int, mode: Mode) -> str:
    if mode == Mode.VNL:
        return f'https://vnlkz.com/#/stats/{steamid64}'
    else:
        return (f'https://kzgo.eu/players/{steamid64}?'
                f'{quote_plus(mode.lower())}')

def _map_url(name: str, mode: Mode, stage: int) -> str:
    if stage != 0:
        kzgo_mode = 'vnl' if mode == Mode.VNL else mode.lower()
        return (f'https://kzgo.eu/maps/{quote(name)}?'
                f'{quote_plus(kzgo_mode)}&bonus={stage}')
    elif mode == Mode.VNL:
        return f'https://vnlkz.com/#/map/{quote(name)}'
    else:
        return f'https://kzgo.eu/maps/{quote(name)}?{quote_plus(mode.lower())}'

def _thumbnail_url(name: str) -> str:
    return ('https://raw.githubusercontent.com/KZGlobalTeam/map-images/'
            f'public/webp/{quote(name)}.webp')

def _to_record(record: _APIRecord, api_map: APIMap, place: int | None=None
               ) -> Record:
    player_url = _profile_url(record.steamid64, api_map.mode)
    return Record(id=record.id, steamid64=record.steamid64,
                  player_name=record.player_name, player_url=player_url,
                  map=api_map, time=record.time,
                  teleports=record.teleports, points=record.points,
                  point_scale=CSGOAPI.point_scale, place=place,
                  date=record.created_on,
                  server=record.server_name or 'unknown server')

def _to_map(api_map: _APIMap, vnl_tiers: tuple[int | None, int | None],
            skz_possible: bool | None) -> Map:
    """Convert a map from the API, without saving it to the database"""
    vnl_tier, vnl_pro_tier = vnl_tiers
    return Map(map_id=api_map.id, is_cs2=False, name=api_map.name,
               tier=api_map.difficulty, pro_tier=api_map.difficulty,
               vnl_tier=vnl_tier, vnl_pro_tier=vnl_pro_tier,
               skz_possible=skz_possible)

@cache
def _load_mappers() -> dict[str, _MapEntry]:
    """Load the mappers of each map, which the API doesn't have"""
    text = (_MAPS / 'global.toml').read_text()
    return _GlobalMaps.model_validate(tomllib.loads(text)).csgo

@cache
def get_mapper_aliases() -> dict[int | str, list[str]]:
    """Get the other names that mappers have used, by Steam ID, or else by
    name"""
    text = (_MAPS / 'aliases.toml').read_text()
    entries = _MapperAliasList.model_validate(tomllib.loads(text)).aliases
    return {a.steamid64 or a.name: a.aliases for a in entries}

def _to_mappers(map_id: int, entry: _MapEntry | None
                ) -> list[Mapper]:
    """Convert a map's mappers, without saving them to the database"""
    if entry is None:
        return []
    courses = {0: entry.mappers, **entry.bonuses}
    return [Mapper(map_id=map_id, is_cs2=False, course_id=course_id,
                   name=m.name, steamid64=m.steamid64)
            for course_id, mappers in courses.items() for m in mappers]

def _is_impossible(found: Map, mode: Mode, tier: int | None,
                   pro_tier: int | None) -> bool | None:
    """Check if a map's main course is impossible (None if unknown)"""
    if mode == Mode.VNL:
        if tier is None or pro_tier is None:
            return None
        return tier > 8 and pro_tier > 8
    elif _is_other_mode_map(found.name, mode):
        return True
    elif mode == Mode.SKZ:
        return None if found.skz_possible is None else not found.skz_possible
    else:
        return False

class CSGOAPI(API):
    game = Game.CSGO
    point_scale = 1000
    profile_types = (Type.TP, Type.PRO)
    profile_points_are_sum = True

    @override
    async def close(self) -> None:
        await self._pool.clear()

    @override
    async def is_up(self) -> bool:
        url = 'https://kztimerglobal.com/api/v2.0/maps?limit=1'
        try:
            r = await self._pool.request('GET', url, retries=False)
        except HTTPError:
            return False
        return r.status == 200

    async def _skz_filters(self, api_maps: list[_APIMap]) -> dict[int, bool]:
        url = ('https://kztimerglobal.com/api/v2.0/record_filters?'
               'mode_ids=201&stages=0&tickrates=128&has_teleports=false&'
               'limit=9999')
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API SKZ record filters "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API SKZ record "
                               'filters') from e
        try:
            filters = _APIMapRecordFilterList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API map record filters') from e
        skz_maps = {f.map_id for f in filters}
        return {m.id: m.id in skz_maps for m in api_maps}

    async def _vnl_tiers_for_map(self, map_name: str) -> tuple[int, int]:
        url = f'https://vnlkz.com/api/maps/{quote(map_name)}'
        try:
            r = await self._pool.request('GET', url)
            if r.status == 404:
                return 10, 10
            elif r.status != 200:
                raise APIHTTPError("Couldn't get VNL map tiers "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get VNL map tiers") from e
        try:
            vnl_map = _VNLMap.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed VNL API map') from e
        return vnl_map.tp_tier, vnl_map.pro_tier

    async def _vnl_tiers(self) -> dict[int, tuple[int, int]]:
        url = 'https://vnlkz.com/api/maps'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get VNL API maps "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get VNL API maps") from e
        try:
            vnl_maps = _VNLMapList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed VNL API maps') from e
        return {m.id: (m.tp_tier, m.pro_tier) for m in vnl_maps}

    @override
    async def get_servers(self) -> list[Server]:
        return []

    @override
    async def refresh_map_db(self) -> RefreshMapDBResult:
        url = 'https://kztimerglobal.com/api/v2.0/maps?limit=9999'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API maps "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API maps") from e

        try:
            api_maps = _APIMapList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API maps') from e

        skz_filters: dict[int, bool] = {}
        try:
            skz_filters = await self._skz_filters(api_maps)
        except APIError:
            _logger.exception("Couldn't get SKZ map record filters")

        vnl_tiers: dict[int, tuple[int, int]] | None = None
        try:
            vnl_tiers = await self._vnl_tiers()
        except APIError:
            _logger.exception("Couldn't get VNL map tiers")

        entries = _load_mappers()
        unknown = entries.keys() - {m.name for m in api_maps}
        if unknown:
            _logger.warning('Mappers listed for unknown maps: %s',
                            ', '.join(sorted(unknown)))

        new = updated = deleted = 0
        for api_map in api_maps:
            async with in_transaction():
                if not api_map.validated:
                    try:
                        db_map = await Map.get(map_id=api_map.id,
                                               is_cs2=False)
                    except DoesNotExist:
                        pass
                    else:
                        _logger.info('Deleting map %s', api_map.name)
                        await self._update_mappers(api_map.id, [])
                        await db_map.delete()
                        deleted += 1
                    continue

                vnl_tier: int | None
                vnl_pro_tier: int | None
                if vnl_tiers is not None:
                    vnl_tier, vnl_pro_tier = vnl_tiers.get(api_map.id,
                                                           (10, 10))
                else:
                    vnl_tier = vnl_pro_tier = None
                mappers = _to_mappers(api_map.id,
                                      entries.get(api_map.name))
                try:
                    db_map = await Map.get(map_id=api_map.id, is_cs2=False)
                except DoesNotExist:
                    _logger.info('Adding map %s', api_map.name)
                    await _to_map(api_map, (vnl_tier, vnl_pro_tier),
                                  skz_filters.get(api_map.id)).save()
                    await self._update_mappers(api_map.id, mappers)
                    new += 1
                else:
                    changed = False
                    if db_map.name != api_map.name:
                        _logger.info('Updating name for map %s', api_map.name)
                        db_map.name = api_map.name
                        changed = True
                    if db_map.tier != api_map.difficulty:
                        _logger.info('Updating tier for map %s', api_map.name)
                        db_map.tier = db_map.pro_tier = api_map.difficulty
                        changed = True
                    if db_map.vnl_tier != vnl_tier and vnl_tier is not None:
                        _logger.info('Updating VNL tier for map %s',
                                     api_map.name)
                        db_map.vnl_tier = vnl_tier
                        changed = True
                    if (db_map.vnl_pro_tier != vnl_pro_tier and
                        vnl_pro_tier is not None):
                        _logger.info('Updating VNL pro tier for map %s',
                                     api_map.name)
                        db_map.vnl_pro_tier = vnl_pro_tier
                        changed = True
                    skz_possible = skz_filters.get(api_map.id)
                    if (db_map.skz_possible != skz_possible and
                        skz_possible is not None):
                        _logger.info('Updating SKZ possible status for map %s',
                                     api_map.name)
                        db_map.skz_possible = skz_possible
                        changed = True
                    if changed:
                        await db_map.save()
                    if await self._update_mappers(api_map.id, mappers):
                        _logger.info('Updating mappers for map %s',
                                     api_map.name)
                        changed = True
                    if changed:
                        updated += 1
        return RefreshMapDBResult(new, updated, deleted)

    async def _records_for_steamid64(self, steamid64: int, mode: Mode,
                                     tp_type: Type=Type.ANY,
                                     map_name: str | None=None,
                                     stage: int | None=None,
                                     limit: int | None=None,
                                     ) -> list[_APIRecord]:
        api_mode = {Mode.KZT: 'kz_timer', Mode.SKZ: 'kz_simple',
                    Mode.VNL: 'kz_vanilla'}[mode]
        params: dict[str, str] = {'steamid64': str(steamid64),
                                  'tickrate': '128',
                                  'modes_list_string': api_mode}
        if stage is not None:
            params['stage'] = str(stage)
        if tp_type == Type.TP:
            params['has_teleports'] = 'true'
        elif tp_type == Type.PRO:
            params['has_teleports'] = 'false'
        if map_name is not None:
            params['map_name'] = map_name
        if limit is not None:
            params['limit'] = str(limit)
        else:
            params['limit'] = '9999'
        query = urlencode(params)
        url = f'https://kztimerglobal.com/api/v2.0/records/top?{query}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API PBs "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API PBs") from e

        try:
            return _APIRecordList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API PBs') from e

    async def _record_for_map(self, api_map: APIMap, tp_type: Type,
                              stage: int | None=None) -> _APIRecord | None:
        api_mode = {Mode.KZT: 'kz_timer', Mode.SKZ: 'kz_simple',
                    Mode.VNL: 'kz_vanilla'}[api_map.mode]
        stage = stage or 0
        params: dict[str, str] = {'map_name': api_map.name,
                                  'stage': str(stage),
                                  'modes_list_string': api_mode,
                                  'limit': '1'}
        if tp_type == Type.TP:
            params['has_teleports'] = 'true'
        elif tp_type == Type.PRO:
            params['has_teleports'] = 'false'
        query = urlencode(params)
        url = f'https://kztimerglobal.com/api/v2.0/records/top?{query}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API WR "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API WR") from e
        try:
            records = _APIRecordList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API PBs') from e
        return records[0] if records else None

    async def _place_for_pb(self, pb: Record) -> int:
        url = f'https://kztimerglobal.com/api/v2.0/records/place/{pb.id}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API PB place "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API PB place") from e
        try:
            return _APIPlace.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API place') from e

    async def _fetch_map(self, name: str) -> _APIMap | None:
        url = f'https://kztimerglobal.com/api/v2.0/maps/name/{quote(name)}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API map "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API map") from e
        try:
            return _APIMapResult.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API map') from e

    async def _skz_possible(self, map_id: int) -> bool | None:
        """Check if a map is possible in SKZ (None if the API fails)"""
        url = ('https://kztimerglobal.com/api/v2.0/record_filters?'
               f'map_ids={map_id}&mode_ids=201&stages=0&tickrates=128'
               '&has_teleports=false&limit=1')
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API SKZ record "
                                   f'filter (HTTP {r.status})')
            json = await r.data
        except (APIHTTPError, HTTPError):
            _logger.exception("Couldn't get global API SKZ record filter")
            return None
        try:
            return bool(_APIMapRecordFilterList.validate_json(json))
        except ValidationError:
            _logger.exception('Malformed global API map record filter')
            return None

    async def _find_map(self, name: str, search: bool
                        ) -> tuple[Map, list[Mapper]]:
        """Find a map and its mappers in the database, or else in the API.

        Maps from the API aren't saved, and have no VNL tiers.
        """
        db_map = await self._find_db_map(name, search)
        if db_map is not None:
            return db_map, await self._db_mappers(db_map.map_id)
        api_map = await self._fetch_map(name)
        if api_map is None:
            raise APIMapNotFoundError('Map not found')
        db_map = _to_map(api_map, (None, None),
                         await self._skz_possible(api_map.id))
        return db_map, _to_mappers(api_map.id,
                                   _load_mappers().get(api_map.name))

    async def _tiers(self, found: Map, mode: Mode
                     ) -> tuple[int | None, int | None]:
        """Get a map's TP and PRO tiers, asking the VNL API for missing ones"""
        if mode != Mode.VNL:
            return found.tier, found.pro_tier
        if found.vnl_tier is not None and found.vnl_pro_tier is not None:
            return found.vnl_tier, found.vnl_pro_tier
        try:
            return await self._vnl_tiers_for_map(found.name)
        except APIError:
            _logger.exception("Couldn't get VNL map tiers")
            return None, None

    @override
    async def get_map(self, name: str, mode: Mode, course: str | None=None,
                      bonus: int | None=None, search: bool=False) -> APIMap:
        if not re.fullmatch(r'[A-Za-z0-9_!]+', name):
            raise APIMapError('Invalid map name')

        found, all_mappers = await self._find_map(name, search)
        # A map that isn't found may be a CS2 map, so this has to come after.
        if course is not None:
            raise APIMapError("Courses aren't supported on CS:GO. "
                              'Did you mean to specify a bonus?')
        return await self._to_api_map(found, all_mappers, mode, bonus)

    async def _to_api_map(self, found: Map, all_mappers: list[Mapper],
                          mode: Mode, bonus: int | None) -> APIMap:
        """Describe a map or its bonus, given the mappers of all of them"""
        url = _map_url(found.name, mode, bonus or 0)
        thumbnail_url = _thumbnail_url(found.name)
        mappers = mappers_of(all_mappers, 0)
        if bonus:
            # Knowing if a bonus is possible would require downloading the
            # map's record filters from the API, but it doesn't have a way of
            # easily getting the filters for every bonus.
            return APIMap(name=found.name, mode=mode, bonus=bonus, course=None,
                          is_main_course=False,
                          tier=None, tier_name=None, pro_tier=None,
                          pro_tier_name=None, max_tier=7,
                          mappers=mappers_of(all_mappers, bonus) or mappers,
                          impossible=None, has_tp_wrs=True, url=url,
                          thumbnail_url=thumbnail_url)

        tier, pro_tier = await self._tiers(found, mode)
        return APIMap(name=found.name, mode=mode, bonus=None, course=None,
                      is_main_course=True,
                      tier=tier, tier_name=_tier_name(tier, mode),
                      pro_tier=pro_tier,
                      pro_tier_name=_tier_name(pro_tier, mode),
                      max_tier=10 if mode == Mode.VNL else 7,
                      mappers=mappers,
                      impossible=_is_impossible(found, mode, tier, pro_tier),
                      has_tp_wrs=True, url=url, thumbnail_url=thumbnail_url)

    @override
    async def get_maps_by(self, mapper: APIMapper, mode: Mode
                          ) -> list[APIMap]:
        return [await self._to_api_map(db_map,
                                       await self._db_mappers(db_map.map_id),
                                       mode, bonus or None)
                for db_map, bonus in await self._courses_by(mapper,
                                                            main_id=0)]

    @override
    async def get_workshop_thumbnail_url(self, name: str) -> str | None:
        return None

    @override
    async def get_pb(self, steamid64: int, api_map: APIMap,
                     tp_type: Type=Type.ANY) -> Record | None:
        records = await self._records_for_steamid64(steamid64, api_map.mode,
                                                    map_name=api_map.name,
                                                    stage=api_map.bonus or 0,
                                                    limit=2)
        pbs = [_to_record(record, api_map) for record in records]
        if not pbs:
            return None

        if tp_type == Type.PRO:
            pbs = [pb for pb in pbs if pb.teleports == 0]
        elif tp_type == Type.TP:
            pbs = [pb for pb in pbs if pb.teleports]
        if not pbs:
            return None

        pbs.sort(key=lambda pb: pb.time)
        pb = pbs[0]
        try:
            pb.place = await self._place_for_pb(pb)
        except APIError:
            _logger.exception("Couldn't get global API PB place")
        return pbs[0]

    @override
    async def get_recent(self, steamid64: int, mode: Mode, limit: int,
                         tp_type: Type=Type.ANY) -> list[Record]:
        records = await self._records_for_steamid64(steamid64, mode, tp_type,
                                                    stage=0)
        records.sort(key=lambda r: r.created_on, reverse=True)
        pbs: list[Record] = []
        for record in records:
            if len(pbs) == limit:
                break
            # The API leaves out some map names (such as for removed maps).
            if record.map_name is None:
                continue
            try:
                api_map = await self.get_map(record.map_name, mode)
            except APIMapError as e:
                raise APIDataError('Invalid map name from API PB') from e
            pbs.append(_to_record(record, api_map))
        return pbs

    @override
    async def get_latest(self, steamid64: int, mode: Mode,
                         tp_type: Type=Type.ANY) -> Record | None:
        pbs = await self.get_recent(steamid64, mode, 1, tp_type)
        if not pbs:
            return None
        pb = pbs[0]
        try:
            pb.place = await self._place_for_pb(pb)
        except APIError:
            _logger.exception("Couldn't get global API PB place")
        return pb

    @override
    async def get_wrs(self, api_map: APIMap) -> list[Record]:
        bonus = api_map.bonus or 0
        records = [await self._record_for_map(api_map, tp_type, bonus)
                   for tp_type in (Type.TP, Type.PRO)]
        return [_to_record(record, api_map, place=1)
                for record in records if record]

    @override
    async def get_profile(self, steamid64: int, mode: Mode) -> Profile:
        player_url = _profile_url(steamid64, mode)
        api_mode_id = {Mode.KZT: '200', Mode.SKZ: '201',
                       Mode.VNL: '202'}[mode]
        params: dict[str, str] = {'steamid64s': str(steamid64), 'stages': '0',
                                  'mode_ids': api_mode_id, 'tickrates': '128'}
        query = urlencode(params)
        url = f'https://kztimerglobal.com/api/v2.0/player_ranks?{query}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API ranks "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API ranks") from e
        try:
            api_ranks = _APIPlayerRankList.validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API ranks') from e
        if not api_ranks:
            return Profile(name=None, url=player_url, mode=mode,
                           rank=Rank.NEW, points=0, average=0)

        api_rank = api_ranks[0]

        if mode == Mode.VNL:
            thresholds = [(600000, Rank.LEGEND),
                          (400000, Rank.MASTER),
                          (300000, Rank.PRO),
                          (250000, Rank.SEMIPRO),
                          (200000, Rank.EXPERT_PLUS),
                          (180000, Rank.EXPERT),
                          (160000, Rank.EXPERT_MINUS),
                          (140000, Rank.SKILLED_PLUS)]
        elif mode == Mode.SKZ:
            thresholds = [(800000, Rank.LEGEND),
                          (500000, Rank.MASTER),
                          (400000, Rank.PRO),
                          (300000, Rank.SEMIPRO),
                          (250000, Rank.EXPERT_PLUS),
                          (230000, Rank.EXPERT),
                          (200000, Rank.EXPERT_MINUS),
                          (150000, Rank.SKILLED_PLUS)]
        else:
            thresholds = [(1000000, Rank.LEGEND),
                          (800000, Rank.MASTER),
                          (600000, Rank.PRO),
                          (400000, Rank.SEMIPRO),
                          (250000, Rank.EXPERT_PLUS),
                          (230000, Rank.EXPERT),
                          (200000, Rank.EXPERT_MINUS),
                          (150000, Rank.SKILLED_PLUS)]
        thresholds += [(120000, Rank.SKILLED),
                       (100000, Rank.SKILLED_MINUS),
                       (80000, Rank.REGULAR_PLUS),
                       (70000, Rank.REGULAR),
                       (60000, Rank.REGULAR_MINUS),
                       (40000, Rank.CASUAL_PLUS),
                       (30000, Rank.CASUAL),
                       (20000, Rank.CASUAL_MINUS),
                       (10000, Rank.AMATEUR_PLUS),
                       (5000, Rank.AMATEUR),
                       (2000, Rank.AMATEUR_MINUS),
                       (1000, Rank.BEGINNER_PLUS),
                       (500, Rank.BEGINNER),
                       (1, Rank.BEGINNER_MINUS)]
        player_rank = Rank.NEW
        for threshold, rank in thresholds:
            if api_rank.points >= threshold:
                player_rank = rank
                break
        return Profile(name=api_rank.player_name, url=player_url,
                       mode=mode, rank=player_rank, points=api_rank.points,
                       average=api_rank.average)

    @override
    def max_possible_tier(self, mode: Mode) -> int:
        return 8 if mode == Mode.VNL else 7

    @override
    async def get_courses(self, mode: Mode) -> list[APICourse]:
        is_vnl = mode == Mode.VNL
        return [APICourse(map_id=m.map_id, name=None,
                          tier=m.vnl_tier if is_vnl else m.tier,
                          pro_tier=m.vnl_pro_tier if is_vnl else m.pro_tier)
                for m in await Map.filter(is_cs2=False)
                if not _is_other_mode_map(m.name, mode)
                and (mode != Mode.SKZ or m.skz_possible is not False)]

    @override
    async def get_pbs(self, steamid64: int, mode: Mode, tp_type: Type=Type.ANY
                      ) -> list[ShallowRecord]:
        records = await self._records_for_steamid64(steamid64, mode, tp_type,
                                                    stage=0)
        return [ShallowRecord(id=r.id, map_id=r.map_id, map_name=r.map_name,
                              course=None, time=r.time, teleports=r.teleports,
                              points=r.points, date=r.created_on)
                for r in records]
