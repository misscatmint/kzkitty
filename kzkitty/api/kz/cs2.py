import asyncio
import logging
import re
from datetime import datetime, timedelta, UTC
from typing import override
from urllib.parse import quote, urlencode

from pydantic import BaseModel, JsonValue, ValidationError, UUID7
from tortoise.exceptions import DoesNotExist
from tortoise.transactions import in_transaction

from kzkitty.api.http import HTTPError
from kzkitty.api.kz._base import (API, MAP_TTL, PROFILE_TTL, RECORDS_TTL,
                                  STATUS_TTL, APIDataError, APIHTTPError,
                                  APIMap, APIMapAmbiguousError, APIMapError,
                                  APIMapNotFoundError, CategoryCompletions,
                                  Rank, RefreshMapDBResult, PersonalBest,
                                  Profile, Server, TierCompletions)
from kzkitty.cache import ttl_cache
from kzkitty.models import Course, Game, Map, Mode, Type

_logger = logging.getLogger('kzkitty.api.kz.cs2')

class _APICourseFilter(BaseModel):
    nub_tier: str
    pro_tier: str
    state: str | None

class _APICourseFilters(BaseModel):
    classic: _APICourseFilter
    vanilla: _APICourseFilter

class _APICourse(BaseModel):
    name: str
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

def _record_to_pb(record: _APIRecord, api_map: APIMap) -> PersonalBest:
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
    submitted_at = datetime.fromtimestamp(record.id.time / 1000.0, tz=UTC)
    return PersonalBest(id=record.id.int, steamid64=steamid64,
                        player_name=record.player.name, player_url=player_url,
                        map=api_map, time=record.time,
                        teleports=record.teleports, points=int(points),
                        point_scale=10000, place=place, date=submitted_at,
                        server=record.server.name)

class CS2API(API):
    game = Game.CS2

    @override
    async def close(self) -> None:
        await self._pool.clear()

    @override
    @ttl_cache(STATUS_TTL)
    async def is_up(self) -> bool:
        url = 'https://api.cs2kz.org/maps?limit=1'
        try:
            r = await self._pool.request('GET', url, retries=False)
        except HTTPError:
            return False
        return r.status == 200

    @override
    @ttl_cache(STATUS_TTL)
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

                db_api_courses: list[_APICourse] = []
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
                    db_api_courses.append(_APICourse(name=db_course.name,
                                                     filters=filters))

                if api_map.courses != db_api_courses:
                    if not is_new:
                        _logger.info('Updating courses for map %s',
                                     api_map.name)
                    await Course.filter(map_id=api_map.id).delete()
                    for course_id, course in enumerate(api_map.courses,
                                                       start=1):
                        filters = course.filters
                        tier = _tier_num(filters.classic.nub_tier)
                        pro_tier = _tier_num(filters.classic.pro_tier)
                        vnl_tier = _tier_num(filters.vanilla.nub_tier)
                        vnl_pro_tier = _tier_num(filters.vanilla.pro_tier)
                        await Course(name=course.name, course_id=course_id,
                                     map_id=api_map.id, tier=tier,
                                     pro_tier=pro_tier, vnl_tier=vnl_tier,
                                     vnl_pro_tier=vnl_pro_tier,
                                     state=filters.classic.state,
                                     vnl_state=filters.vanilla.state).save()
                    if not is_new:
                        is_updated = True

                if is_new:
                    new += 1
                elif is_updated:
                    updated += 1

        return RefreshMapDBResult(new, updated, deleted)

    async def _top_record(self, mode: Mode, latest: bool=True,
                          steamid64: int | None=None,
                          api_map: APIMap | None=None,
                          tp_type: Type | None=None) -> _APIRecord | None:
        api_mode_id = {Mode.CKZ: 'classic', Mode.VNL2: 'vanilla'}[mode]
        params: dict[str, str] = {'mode': api_mode_id, 'top': 'true',
                                  'limit': '1'}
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
            records = _APIRecordResults.model_validate_json(json)
        except ValidationError as e:
            raise APIDataError('Malformed global API PBs') from e
        return records.values[0] if records.values else None

    @ttl_cache(MAP_TTL)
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

    @override
    async def get_map(self, name: str, mode: Mode, course: str | None=None,
                      bonus: int | None=None, search: bool=False) -> APIMap:
        if bonus is not None:
            raise APIMapError("Bonuses aren't supported on CS2. "
                              'Did you mean to specify a course?')
        if not re.fullmatch(r'[A-Za-z0-9_]+', name):
            raise APIMapError('Invalid map name')

        db_map = None
        try:
            db_map = await Map.get(name__iexact=name, is_cs2=True)
        except DoesNotExist:
            if search:
                db_maps = list(await Map.filter(name__icontains=name,
                                                is_cs2=True))
                if len(db_maps) > 1:
                    raise APIMapAmbiguousError(db_maps)
                elif db_maps:
                    db_map = db_maps[0]

        course_id = course_name = tier = pro_tier = None
        if db_map is not None:
            name = db_map.name
            if course is None:
                db_course = (await Course.filter(course_id=1,
                                                 map_id=db_map.map_id)
                                         .first())
            else:
                db_course = (await Course.filter(name__iexact=course,
                                                 map_id=db_map.map_id)
                                         .order_by('course_id')
                                         .first())
                if db_course is None:
                    db_course = (await Course.filter(name__icontains=course,
                                                     map_id=db_map.map_id)
                                             .order_by('course_id')
                                             .first())
            if db_course is not None:
                course_id = db_course.course_id
                course_name = db_course.name
                if mode == Mode.VNL2:
                    tier = db_course.vnl_tier
                    pro_tier = db_course.vnl_pro_tier
                else:
                    tier = db_course.tier
                    pro_tier = db_course.pro_tier

        if course_id is None:
            api_map = await self._fetch_map(name)
            if api_map is None:
                raise APIMapNotFoundError('Map not found')
            name = api_map.name

            courses = api_map.courses
            if course is None:
                if courses:
                    course_id = 1
                    course_info = courses[0]
                    course_name = course_info.name
                else:
                    raise APIMapError('Map has no courses')
            else:
                course = course.lower()
                for course_id, course_info in enumerate(courses, start=1):
                    course_name = course_info.name
                    if course_name.lower() == course:
                        break
                else:
                    for course_id, course_info in enumerate(courses, start=1):
                        course_name = course_info.name
                        if course in course_name.lower():
                            break
                    else:
                        raise APIMapError('Map course not found')

            course_filters = course_info.filters
            course_filter = {Mode.CKZ: course_filters.classic,
                             Mode.VNL2: course_filters.vanilla}[mode]
            tier = _tier_num(course_filter.nub_tier)
            pro_tier = _tier_num(course_filter.pro_tier)

        tier_name = _tier_name(tier)
        pro_tier_name = _tier_name(pro_tier)
        impossible = (tier > 8 and pro_tier > 8
                      if tier is not None and pro_tier is not None
                      else None)

        url = f'https://cs2kz.org/maps/{quote(name)}'
        if mode == Mode.VNL2:
            url += '?mode=vanilla'
        thumbnail_url = ('https://raw.githubusercontent.com/KZGlobalTeam/'
                         'cs2kz-images/public/webp/full/'
                         f'{quote(name)}/{course_id}.webp')

        return APIMap(name=name, mode=mode, bonus=None,
                      course=course_name, tier=tier, tier_name=tier_name,
                      pro_tier=pro_tier, pro_tier_name=pro_tier_name,
                      max_tier=10, has_tp_wrs=False, url=url,
                      impossible=impossible, thumbnail_url=thumbnail_url)

    @override
    async def get_workshop_thumbnail_url(self, name: str) -> str | None:
        try:
            return await self._fetch_workshop_thumbnail_url(name)
        except (APIHTTPError, HTTPError):
            _logger.exception('Failed to get workshop thumbnail URL for %s',
                              name)
            return None

    @ttl_cache(MAP_TTL)
    async def _fetch_workshop_thumbnail_url(self, name: str) -> str | None:
        url = _workshop_thumbnail_url(name)
        r = await self._pool.request('HEAD', url)
        if r.status == 200:
            return url
        elif r.status == 404:
            return None
        raise APIHTTPError("Couldn't get workshop thumbnail "
                           f'(HTTP {r.status})')

    @override
    async def get_pb(self, steamid64: int, api_map: APIMap,
                     tp_type: Type=Type.ANY) -> PersonalBest | None:
        record = await self._top_record(mode=api_map.mode,
                                        steamid64=steamid64, api_map=api_map,
                                        tp_type=tp_type)
        if record is None:
            return None
        return _record_to_pb(record, api_map)

    @override
    async def get_latest(self, steamid64: int, mode: Mode,
                         tp_type: Type=Type.ANY) -> PersonalBest | None:
        record = await self._top_record(mode=mode, steamid64=steamid64,
                                        tp_type=tp_type)
        if record is None:
            return None
        api_map = await self.get_map(record.map.name, mode,
                                     course=record.course.name)
        return _record_to_pb(record, api_map)

    @override
    @ttl_cache(RECORDS_TTL)
    async def get_wrs(self, api_map: APIMap) -> list[PersonalBest]:
        record = await self._top_record(mode=api_map.mode, api_map=api_map,
                                        latest=False)
        if record is None:
            return []
        pbs = [_record_to_pb(record, api_map)]
        if record.pro_rank is not None:
            return pbs
        pro_record = await self._top_record(mode=api_map.mode,
                                            api_map=api_map, tp_type=Type.PRO,
                                            latest=False)
        if pro_record is not None:
            pbs.append(_record_to_pb(pro_record, api_map))
        return pbs

    @override
    @ttl_cache(PROFILE_TTL)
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
                       rank=player_rank, points=int(points), average=None)

    async def _player_records(self, steamid64: int, mode: Mode,
                              **filters: str) -> list[_APIRecord]:
        api_mode_id = {Mode.CKZ: 'classic', Mode.VNL2: 'vanilla'}[mode]
        params: dict[str, str] = {'player': str(steamid64),
                                  'mode': api_mode_id, 'limit': '100000',
                                  **filters}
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

    @override
    @ttl_cache(PROFILE_TTL)
    async def get_completions(self, steamid64: int, mode: Mode
                              ) -> list[CategoryCompletions]:
        # The API doesn't rank a TP run slower than the player's PRO run, so
        # this counts overall runs instead of TP runs.
        records, pro_records = await asyncio.gather(
            self._player_records(steamid64, mode, top='true'),
            self._player_records(steamid64, mode, top='true',
                                 has_teleports='false'))
        points = {(r.map.id, r.course.name): r.nub_points for r in records
                  if r.nub_points is not None}
        pro_points = {(r.map.id, r.course.name): r.pro_points
                      for r in pro_records if r.pro_points is not None}

        is_vnl = mode == Mode.VNL2
        db_courses = [c for c in await Course.all()
                      if (c.vnl_state if is_vnl else c.state) == 'ranked']
        tiers = {(c.map_id, c.name): c.vnl_tier if is_vnl else c.tier
                 for c in db_courses}
        pro_tiers = {(c.map_id, c.name): (c.vnl_pro_tier if is_vnl
                                          else c.pro_tier)
                     for c in db_courses}
        max_possible_tier = 8
        categories: list[CategoryCompletions] = []
        for name, course_tiers, course_points in (
                ('Overall', tiers, points), ('PRO', pro_tiers, pro_points)):
            completions: list[TierCompletions] = []
            for tier in range(1, max_possible_tier + 1):
                courses = [course for course, course_tier
                           in course_tiers.items() if course_tier == tier]
                if courses:
                    completions.append(TierCompletions(
                        tier, len(courses),
                        [course_points[c] for c in courses
                         if c in course_points]))
            categories.append(CategoryCompletions(name, completions, 10, 10000,
                                                  None))
        return categories
