import logging
import re
from datetime import datetime, timedelta, UTC
from typing import override
from urllib.parse import quote, urlencode

from pydantic import BaseModel, Field, JsonValue, ValidationError, UUID7
from tortoise.exceptions import DoesNotExist
from tortoise.transactions import in_transaction

from kzkitty.api.http import HTTPError
from kzkitty.api.kz._base import (API, APICourse, APIDataError, APIHTTPError,
                                  APIMap, APIMapError, APIMapNotFoundError,
                                  APIMapper, Profile, Rank, Record,
                                  RefreshMapDBResult, Server, ShallowRecord,
                                  mappers_of)
from kzkitty.models import Course, Game, Map, Mapper, Mode, Type

_logger = logging.getLogger('kzkitty.api.kz.cs2')

class _APICourseFilter(BaseModel):
    nub_tier: str
    pro_tier: str
    state: str | None

class _APICourseFilters(BaseModel):
    classic: _APICourseFilter
    vanilla: _APICourseFilter

class _APIMapper(BaseModel):
    id: str = Field(pattern=r'^STEAM_[01]:[01]:\d+$')
    name: str

class _APICourse(BaseModel):
    name: str
    mappers: list[_APIMapper]
    filters: _APICourseFilters

class _APIMap(BaseModel):
    id: int
    name: str
    state: str
    courses: list[_APICourse]

class _APIMapResults(BaseModel):
    values: list[_APIMap]

class _APIPlayer(BaseModel):
    id: str
    name: str

class _ShallowAPIServer(BaseModel):
    name: str

class _ShallowAPIMap(BaseModel):
    id: int
    name: str

class _ShallowAPICourse(BaseModel):
    name: str

class _APIRecord(BaseModel):
    id: UUID7
    player: _APIPlayer
    server: _ShallowAPIServer
    map: _ShallowAPIMap
    course: _ShallowAPICourse
    teleports: int
    time: timedelta
    nub_points: float | None
    nub_rank: int | None
    pro_points: float | None
    pro_rank: int | None

class _APIRecordResults(BaseModel):
    values: list[_APIRecord]

class _APIServer(BaseModel):
    id: int
    host: str
    port: int
    connection_info: dict[str, JsonValue] | None = None

class _APIServerResults(BaseModel):
    values: list[_APIServer]

class _APIProfile(BaseModel):
    name: str
    ckz_rating: float
    vnl_rating: float

def _tier_num(name: str) -> int | None:
    return {'very-easy': 1, 'easy': 2, 'medium': 3, 'advanced': 4,
            'hard': 5, 'very-hard': 6, 'extreme': 7, 'death': 8,
            'unfeasible': 9, 'impossible': 10}.get(name)

def _tier_code(tier: int | None) -> str:
    return {1: 'very-easy', 2: 'easy', 3: 'medium', 4: 'advanced',
            5: 'hard', 6: 'very-hard', 7: 'extreme', 8: 'death',
            9: 'unfeasible', 10: 'impossible'}.get(tier or -1, 'unknown')

def _tier_name(tier: int | None) -> str:
    return {1: 'Very Easy', 2: 'Easy', 3: 'Medium', 4: 'Advanced',
            5: 'Hard', 6: 'Very Hard', 7: 'Extreme', 8: 'Death',
            9: 'Unfeasible', 10: 'Impossible'}.get(tier or -1, 'Unknown')

def _steamid_to_steamid64(steamid: str) -> int:
    parts = steamid.split(':')
    if len(parts) != 3:
        raise ValueError
    account_id = int(parts[2]) * 2
    if parts[1] == '1':
        account_id += 1
    universe = account_type = instance = 1
    return ((universe << 56) | (account_type << 52) | (instance << 32) |
            account_id)

def _profile_url(steamid64: int) -> str:
    return f'https://cs2kz.org/profile/{steamid64}'

def _workshop_thumbnail_url(name: str) -> str:
    return ('https://raw.githubusercontent.com/jonahbearde/'
            f'cs2kz-workshop-images/main/images/{name}.jpg')

def _record_date(record: _APIRecord) -> datetime:
    return datetime.fromtimestamp(record.id.time / 1000.0, tz=UTC)

def _to_record(record: _APIRecord, api_map: APIMap) -> Record:
    try:
        steamid64 = _steamid_to_steamid64(record.player.id)
    except ValueError as e:
        raise APIDataError('Malformed global API Steam ID') from e
    player_url = _profile_url(steamid64)
    if record.teleports == 0:
        points = record.pro_points
        place = record.pro_rank
    else:
        points = record.nub_points
        place = record.nub_rank
    if not isinstance(points, float) or not isinstance(place, int):
        raise APIDataError('Malformed global API PB')
    return Record(id=record.id.int, steamid64=steamid64,
                  player_name=record.player.name, player_url=player_url,
                  map=api_map, time=record.time,
                  teleports=record.teleports, points=points,
                  point_scale=CS2API.point_scale, place=place,
                  date=_record_date(record), server=record.server.name)

def _to_courses(api_map: _APIMap) -> list[Course]:
    """Convert a map's courses from the API, without saving them to the
    database"""
    courses: list[Course] = []
    for course_id, course in enumerate(api_map.courses, start=1):
        classic, vanilla = course.filters.classic, course.filters.vanilla
        courses.append(Course(
            name=course.name, course_id=course_id, map_id=api_map.id,
            tier=_tier_num(classic.nub_tier),
            pro_tier=_tier_num(classic.pro_tier),
            vnl_tier=_tier_num(vanilla.nub_tier),
            vnl_pro_tier=_tier_num(vanilla.pro_tier),
            state=classic.state, vnl_state=vanilla.state))
    return courses

def _to_mappers(api_map: _APIMap) -> list[Mapper]:
    """Convert the mappers of a map's courses from the API, without saving
    them to the database"""
    return [Mapper(map_id=api_map.id, is_cs2=True, course_id=course_id,
                   name=mapper.name,
                   steamid64=_steamid_to_steamid64(mapper.id))
            for course_id, course in enumerate(api_map.courses, start=1)
            for mapper in course.mappers]

def _pick_course(courses: list[Course], name: str | None) -> Course | None:
    """Find a course by name or part of it, or get the first one if there's no
    name, like cs2kz.org does"""
    if name is None:
        return courses[0] if courses else None
    name = name.casefold()
    for course in courses:
        if course.name.casefold() == name:
            return course
    for course in courses:
        if name in course.name.casefold():
            return course
    return None

def _to_api_map(name: str, course: Course, mappers: list[Mapper], mode: Mode
                ) -> APIMap:
    """Describe a map's course, given the mappers of all of its courses"""
    url = f'https://cs2kz.org/maps/{quote(name)}'
    params: dict[str, str] = {}
    if course.course_id != 1:
        params['course'] = course.name
    if mode == Mode.VNL2:
        tier, pro_tier = course.vnl_tier, course.vnl_pro_tier
        params['mode'] = 'vanilla'
    else:
        tier, pro_tier = course.tier, course.pro_tier
    if params:
        url += f'?{urlencode(params)}'
    impossible = (tier > 8 and pro_tier > 8
                  if tier is not None and pro_tier is not None
                  else None)
    thumbnail_url = ('https://raw.githubusercontent.com/KZGlobalTeam/'
                     'cs2kz-images/public/webp/full/'
                     f'{quote(name)}/{course.course_id}.webp')

    return APIMap(name=name, mode=mode, bonus=None, course=course.name,
                  is_main_course=course.course_id == 1,
                  tier=tier, tier_name=_tier_name(tier),
                  pro_tier=pro_tier, pro_tier_name=_tier_name(pro_tier),
                  max_tier=10,
                  mappers=mappers_of(mappers, course.course_id),
                  has_tp_wrs=False, url=url,
                  impossible=impossible, thumbnail_url=thumbnail_url)

class CS2API(API):
    game = Game.CS2
    point_scale = 10000
    # The API doesn't rank a TP run slower than the player's PRO run.
    profile_types = (Type.ANY, Type.PRO)
    profile_points_are_sum = False

    @override
    async def close(self) -> None:
        await self._pool.clear()

    @override
    async def is_up(self) -> bool:
        url = 'https://api.cs2kz.org/maps?limit=1'
        try:
            r = await self._pool.request('GET', url, retries=False)
        except HTTPError:
            return False
        return r.status == 200

    @override
    async def get_servers(self) -> list[Server]:
        url = 'https://api.cs2kz.org/servers?limit=10000&offset=0'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API servers "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API servers") from e

        try:
            results = _APIServerResults.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API servers') from e
        return [Server(id=s.id, host=s.host, port=s.port,
                       connected=s.connection_info is not None)
                for s in results.values]

    @override
    async def refresh_map_db(self) -> RefreshMapDBResult:
        url = 'https://api.cs2kz.org/maps?limit=10000&offset=0'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API maps "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API maps") from e

        try:
            results = _APIMapResults.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API maps') from e

        new = updated = deleted = 0
        for api_map in results.values:
            async with in_transaction():
                if api_map.state != 'approved':
                    try:
                        db_map = await Map.get(map_id=api_map.id, is_cs2=True)
                    except DoesNotExist:
                        pass
                    else:
                        _logger.info('Deleting map %s', api_map.name)
                        await Course.filter(map_id=api_map.id).delete()
                        await self._update_mappers(api_map.id, [])
                        await db_map.delete()
                        deleted += 1
                    continue

                is_new = False
                is_updated = False
                try:
                    db_map = await Map.get(map_id=api_map.id, is_cs2=True)
                except DoesNotExist:
                    _logger.info('Adding map %s', api_map.name)
                    await Map(map_id=api_map.id, is_cs2=True,
                              name=api_map.name).save()
                    is_new = True
                else:
                    changed = False
                    if db_map.name != api_map.name:
                        _logger.info('Updating name for map %s', api_map.name)
                        db_map.name = api_map.name
                        changed = True
                    if changed:
                        await db_map.save()
                        is_updated = True

                db_filters: list[tuple[str, _APICourseFilters]] = []
                db_courses = (await Course.filter(map_id=api_map.id)
                                          .order_by('course_id'))
                for db_course in db_courses:
                    classic = _APICourseFilter(
                        nub_tier=_tier_code(db_course.tier),
                        pro_tier=_tier_code(db_course.pro_tier),
                        state=db_course.state)
                    vanilla = _APICourseFilter(
                        nub_tier=_tier_code(db_course.vnl_tier),
                        pro_tier=_tier_code(db_course.vnl_pro_tier),
                        state=db_course.vnl_state)
                    filters = _APICourseFilters(classic=classic,
                                                vanilla=vanilla)
                    db_filters.append((db_course.name, filters))

                if [(c.name, c.filters) for c in api_map.courses] != db_filters:
                    if not is_new:
                        _logger.info('Updating courses for map %s',
                                     api_map.name)
                    await Course.filter(map_id=api_map.id).delete()
                    for course in _to_courses(api_map):
                        await course.save()
                    if not is_new:
                        is_updated = True

                mappers_changed = await self._update_mappers(
                    api_map.id, _to_mappers(api_map))
                if mappers_changed and not is_new:
                    _logger.info('Updating mappers for map %s', api_map.name)
                    is_updated = True

                if is_new:
                    new += 1
                elif is_updated:
                    updated += 1

        return RefreshMapDBResult(new, updated, deleted)

    async def _top_records(self, mode: Mode, latest: bool=True,
                           steamid64: int | None=None,
                           api_map: APIMap | None=None,
                           tp_type: Type | None=None, limit: int=1
                           ) -> list[_APIRecord]:
        api_mode_id = {Mode.CKZ: 'classic', Mode.VNL2: 'vanilla'}[mode]
        params: dict[str, str] = {'mode': api_mode_id, 'top': 'true',
                                  'limit': str(limit)}
        if steamid64 is not None:
            params['player'] = str(steamid64)
        if api_map is not None:
            if api_map.course is None:
                raise APIDataError('Map has no course')
            params['map'] = api_map.name
            params['course'] = api_map.course
        if tp_type == Type.TP:
            params['has_teleports'] = 'true'
        elif tp_type == Type.PRO:
            params['has_teleports'] = 'false'
        if latest:
            params['sort_by'] = 'submission-date'
            params['sort_order'] = 'descending'
        else:
            params['sort_by'] = 'time'
            params['sort_order'] = 'ascending'
        query = urlencode(params)
        url = f'https://api.cs2kz.org/records?{query}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API PBs "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API PBs") from e

        try:
            return _APIRecordResults.model_validate_json(json).values
        except ValidationError as e:
            raise APIDataError('Malformed global API PBs') from e

    async def _fetch_map(self, name: str) -> _APIMap | None:
        url = f'https://api.cs2kz.org/maps/{quote(name)}'
        try:
            r = await self._pool.request('GET', url)
            if r.status == 404:
                return None
            elif r.status != 200:
                raise APIHTTPError("Couldn't get global API map "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API map") from e
        try:
            return _APIMap.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API map') from e

    async def _find_course(self, map_name: str, name: str | None, search: bool
                           ) -> tuple[str, Course, list[Mapper]]:
        """Find a map's name, one of its courses, and the mappers of all of
        them in the database, or else in the API.

        Courses from the API aren't saved.
        """
        db_map = await self._find_db_map(map_name, search)
        if db_map is not None:
            db_courses = (await Course.filter(map_id=db_map.map_id)
                                      .order_by('course_id'))
            course = _pick_course(db_courses, name)
            if course is not None:
                return (db_map.name, course,
                        await self._db_mappers(db_map.map_id))
            map_name = db_map.name

        api_map = await self._fetch_map(map_name)
        if api_map is None:
            raise APIMapNotFoundError('Map not found')
        course = _pick_course(_to_courses(api_map), name)
        if course is None:
            raise APIMapError('Map has no courses' if name is None
                              else 'Map course not found')
        return api_map.name, course, _to_mappers(api_map)

    @override
    async def get_map(self, name: str, mode: Mode, course: str | None=None,
                      bonus: int | None=None, search: bool=False) -> APIMap:
        if not re.fullmatch(r'[A-Za-z0-9_!]+', name):
            raise APIMapError('Invalid map name')

        map_name, found, mappers = await self._find_course(name, course,
                                                            search)
        # A map that isn't found may be a CS:GO map, so this has to come after.
        if bonus is not None:
            raise APIMapError("Bonuses aren't supported on CS2. "
                              'Did you mean to specify a course?')
        return _to_api_map(map_name, found, mappers, mode)

    @override
    async def get_maps_by(self, mapper: APIMapper, mode: Mode
                          ) -> list[APIMap]:
        return [_to_api_map(db_map.name,
                            await Course.get(map_id=db_map.map_id,
                                             course_id=course_id),
                            await self._db_mappers(db_map.map_id), mode)
                for db_map, course_id in await self._courses_by(mapper,
                                                                main_id=1)]

    @override
    async def get_workshop_thumbnail_url(self, name: str) -> str | None:
        url = _workshop_thumbnail_url(name)
        try:
            r = await self._pool.request('HEAD', url)
        except HTTPError as e:
            raise APIHTTPError("Couldn't get workshop thumbnail") from e
        if r.status == 200:
            return url
        elif r.status == 404:
            return None
        raise APIHTTPError("Couldn't get workshop thumbnail "
                           f'(HTTP {r.status})')

    @override
    async def get_pb(self, steamid64: int, api_map: APIMap,
                     tp_type: Type=Type.ANY) -> Record | None:
        records = await self._top_records(mode=api_map.mode,
                                          steamid64=steamid64, api_map=api_map,
                                          tp_type=tp_type)
        return _to_record(records[0], api_map) if records else None

    @override
    async def get_recent(self, steamid64: int, mode: Mode, limit: int,
                         tp_type: Type=Type.ANY) -> list[Record]:
        records = await self._top_records(mode=mode, steamid64=steamid64,
                                          tp_type=tp_type, limit=limit)
        return [_to_record(record, await self.get_map(
                    record.map.name, mode, course=record.course.name))
                for record in records]

    @override
    async def get_latest(self, steamid64: int, mode: Mode,
                         tp_type: Type=Type.ANY) -> Record | None:
        pbs = await self.get_recent(steamid64, mode, 1, tp_type)
        return pbs[0] if pbs else None

    @override
    async def get_wrs(self, api_map: APIMap) -> list[Record]:
        records = await self._top_records(mode=api_map.mode, api_map=api_map,
                                          latest=False)
        if records and records[0].pro_rank is None:
            records += await self._top_records(mode=api_map.mode,
                                               api_map=api_map,
                                               tp_type=Type.PRO, latest=False)
        return [_to_record(record, api_map) for record in records]

    @override
    async def get_profile(self, steamid64: int, mode: Mode) -> Profile:
        player_url = _profile_url(steamid64)
        url = f'https://api.cs2kz.org/players/{steamid64}'
        try:
            r = await self._pool.request('GET', url)
            if r.status == 200:
                json = await r.data
            elif r.status == 404:
                return Profile(name=None, url=player_url,
                               mode=mode, rank=Rank.UNKNOWN,
                               points=0, average=None)
            else:
                raise APIHTTPError("Couldn't get global API profile "
                                   f'(HTTP {r.status})')
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API profile") from e

        try:
            profile = _APIProfile.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API profile') from e

        points = {Mode.CKZ: profile.ckz_rating,
                  Mode.VNL2: profile.vnl_rating}[mode]
        thresholds = [(37500.0, Rank.LEGEND),
                      (35000.0, Rank.MASTER),
                      (30000.0, Rank.PRO),
                      (25000.0, Rank.SEMIPRO),
                      (20000.0, Rank.EXPERT),
                      (15000.0, Rank.SKILLED),
                      (10000.0, Rank.REGULAR),
                      (5000.0, Rank.CASUAL),
                      (0.0, Rank.BEGINNER)]
        player_rank = Rank.NEW
        for threshold, rank in thresholds:
            if points >= threshold:
                player_rank = rank
                break
        return Profile(name=profile.name, url=player_url, mode=mode,
                       rank=player_rank, points=points, average=None)

    @override
    def max_possible_tier(self, mode: Mode) -> int:
        return 8

    @override
    async def get_courses(self, mode: Mode) -> list[APICourse]:
        is_vnl = mode == Mode.VNL2
        return [APICourse(map_id=c.map_id, name=c.name,
                          tier=c.vnl_tier if is_vnl else c.tier,
                          pro_tier=c.vnl_pro_tier if is_vnl else c.pro_tier)
                for c in await Course.all()
                if (c.vnl_state if is_vnl else c.state) == 'ranked']

    @override
    async def get_pbs(self, steamid64: int, mode: Mode, tp_type: Type=Type.ANY
                      ) -> list[ShallowRecord]:
        api_mode_id = {Mode.CKZ: 'classic', Mode.VNL2: 'vanilla'}[mode]
        params: dict[str, str] = {'player': str(steamid64),
                                  'mode': api_mode_id, 'top': 'true',
                                  'limit': '100000'}
        if tp_type == Type.TP:
            params['has_teleports'] = 'true'
        elif tp_type == Type.PRO:
            params['has_teleports'] = 'false'
        query = urlencode(params)
        url = f'https://api.cs2kz.org/records?{query}'
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise APIHTTPError("Couldn't get global API PBs "
                                   f'(HTTP {r.status})')
            json = await r.data
        except HTTPError as e:
            raise APIHTTPError("Couldn't get global API PBs") from e
        try:
            records = _APIRecordResults.model_validate_json(json).values
        except ValidationError as e:
            raise APIDataError('Malformed global API PBs') from e

        pbs: list[ShallowRecord] = []
        for record in records:
            points = (record.pro_points if tp_type == Type.PRO
                      else record.nub_points)
            # A TP run slower than the player's PRO run has no points.
            pbs.append(ShallowRecord(
                id=record.id.int, map_id=record.map.id,
                map_name=record.map.name, course=record.course.name,
                time=record.time, teleports=record.teleports,
                points=points or 0, date=_record_date(record)))
        return pbs
