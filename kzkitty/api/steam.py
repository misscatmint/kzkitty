from dataclasses import dataclass
from xml.etree import ElementTree

from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

from kzkitty.api.http import AsyncPoolManager, HTTPError, make_http_pool
from kzkitty.cache import TTLCache

_PROFILE_TTL = 3 * 60 * 60

class SteamError(Exception):
    pass

class SteamProfileNotFound(SteamError):
    pass

class SteamUninitializedError(SteamError):
    pass

class SteamValueError(SteamError):
    pass

@dataclass
class SteamProfile:
    name: str
    avatar_url: str

class Steam:
    def __init__(self, timeout: int | None=None) -> None:
        self._pool: AsyncPoolManager = make_http_pool(timeout=timeout)
        self._profiles: TTLCache[int, SteamProfile] = TTLCache(_PROFILE_TTL)

    async def close(self) -> None:
        await self._pool.clear()

    async def _get_profile(self, url: str) -> ElementTree.Element[str]:
        try:
            r = await self._pool.request('GET', url)
            if r.status != 200:
                raise SteamError("Couldn't get Steam profile "
                                 f'(HTTP {r.status})')
            elif (r.headers.get('Content-Type', '').split(';', 1)[0] !=
                  'text/xml'):
                raise SteamError("Couldn't get Steam profile (not text/xml)")
            data = await r.data
        except HTTPError as e:
            raise SteamError("Couldn't get Steam profile") from e

        try:
            return ElementTree.fromstring(data)
        except ElementTree.ParseError as e:
            raise SteamError("Couldn't parse Steam profile XML") from e

    async def steamid64_for_profile(self, url: str) -> int:
        try:
            u = parse_url(url)
        except LocationParseError as e:
            raise SteamValueError from e
        if u.host != 'steamcommunity.com':
            raise SteamValueError
        if u.path is None or not u.path.startswith(('/id/', '/profiles/')):
            raise SteamValueError

        url = f'https://steamcommunity.com{u.path}?xml=1'
        xml = await self._get_profile(url)
        error = xml.find('error')
        if error is not None:
            if error.text is None:
                raise SteamError("Couldn't get Steam profile (unspecified "
                                 "error)")
            elif 'profile could not be found' in error.text:
                raise SteamProfileNotFound(error.text)
            raise SteamError(error.text)
        steamid64 = xml.find('steamID64')
        if steamid64 is None or steamid64.text is None:
            raise SteamError('Malformed Steam profile XML (no steamid64)')
        try:
            return int(steamid64.text)
        except ValueError as e:
            raise SteamError('Malformed Steam profile XML '
                             '(bad steamid64)') from e

    async def profile_for_steamid64(self, steamid64: int) -> SteamProfile:
        return await self._profiles.get(
            steamid64, lambda: self._fetch_profile(steamid64))

    async def _fetch_profile(self, steamid64: int) -> SteamProfile:
        url = f'https://steamcommunity.com/profiles/{steamid64}?xml=1'
        xml = await self._get_profile(url)
        steam_id = xml.find('steamID')
        if steam_id is None or steam_id.text is None:
            raise SteamError('Malformed Steam profile XML (no steamID)')
        avatar = xml.find('avatarFull')
        if avatar is None or avatar.text is None:
            raise SteamError('Malformed Steam profile XML (no avatar)')
        return SteamProfile(name=steam_id.text, avatar_url=avatar.text)

_steam: Steam | None = None

def init_steam(timeout: int | None=None) -> None:
    global _steam
    if _steam is None:
        _steam = Steam(timeout=timeout)

async def close_steam() -> None:
    global _steam
    if _steam is not None:
        await _steam.close()
        _steam = None

def get_steam() -> Steam:
    if _steam is None:
        raise SteamUninitializedError
    return _steam
