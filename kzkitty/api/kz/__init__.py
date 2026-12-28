import logging

from kzkitty.api.kz._base import (API, APICourse, APIDataError, APIError,
                                  APIHTTPError, APIMap, APIMapAmbiguousError,
                                  APIMapError, APIMapNotFoundError, APIMapper,
                                  APIUninitializedError, Profile, Rank,
                                  Record, Server, ShallowRecord)
from kzkitty.api.kz.csgo import CSGOAPI, get_mapper_aliases
from kzkitty.api.kz.cs2 import CS2API
from kzkitty.models import Game, Mode

__all__ = ['API', 'APICourse', 'APIDataError', 'APIError', 'APIHTTPError',
           'APIMap', 'APIMapAmbiguousError', 'APIMapError',
           'APIMapNotFoundError', 'APIMapper', 'Profile', 'Rank', 'Record',
           'Server', 'ShallowRecord', 'api_for_game', 'api_for_mode',
           'get_mapper_aliases']

_csgo_api: CSGOAPI | None = None
_cs2_api: CS2API | None = None

_logger = logging.getLogger('kzkitty.api.kz')

def init_api(timeout: int | None=None) -> None:
    global _csgo_api, _cs2_api
    if _csgo_api is None:
        _csgo_api = CSGOAPI(timeout=timeout)
    if _cs2_api is None:
        _cs2_api = CS2API(timeout=timeout)

async def close_api() -> None:
    global _csgo_api, _cs2_api
    if _csgo_api is not None:
        await _csgo_api.close()
        _csgo_api = None
    if _cs2_api is not None:
        await _cs2_api.close()
        _cs2_api = None

def api_for_mode(mode: Mode) -> API:
    if _csgo_api is None or _cs2_api is None:
        raise APIUninitializedError
    if mode in {Mode.KZT, Mode.SKZ, Mode.VNL}:
        return _csgo_api
    else:
        return _cs2_api

def api_for_game(game: Game) -> API:
    if _csgo_api is None or _cs2_api is None:
        raise APIUninitializedError
    if game == Game.CSGO:
        return _csgo_api
    else:
        return _cs2_api

async def refresh_map_db() -> None:
    if _csgo_api is None or _cs2_api is None:
        raise APIUninitializedError

    new = updated = deleted = 0
    _logger.info('Refreshing map database')
    for api in (_csgo_api, _cs2_api):
        try:
            results = await api.refresh_map_db()
        except APIError:
            _logger.exception('API error when refreshing map database')
            continue
        else:
            new += results.new
            updated += results.updated
            deleted += results.deleted
    _logger.info('Refreshed map database (%d new, %d updated, %d deleted)',
                 new, updated, deleted)
