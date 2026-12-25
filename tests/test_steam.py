"""The Steam profile client"""

import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest

from kzkitty.api.steam import (Steam, SteamError, SteamProfile,
                               SteamProfileNotFound, SteamValueError)
from tests.web import FakeWeb, fixture, run_fake_web

_STEAMID64 = 76561198000000001
_PROFILE_URL = f'https://steamcommunity.com/profiles/{_STEAMID64}'
_AVATAR_URL = ('https://avatars.fastly.steamstatic.com/'
               '0000000000000000000000000000000000000000_full.jpg')

@asynccontextmanager
async def _running(timeout: int | None=None
                   ) -> AsyncGenerator[tuple[Steam, FakeWeb]]:
    """Set up a client"""
    async with run_fake_web() as web:
        steam = Steam(timeout=timeout)
        try:
            yield steam, web
        finally:
            await steam.close()

def _serve(web: FakeWeb, xml: str, url: str=_PROFILE_URL,
           content_type: str='text/xml') -> None:
    """Serve a profile's XML, only to requests asking for XML"""
    web.respond_query(url, {'xml': '1', 'l': None}, xml, content_type)

def _replaced(tag: str, replacement: str='') -> str:
    """Get the recorded profile with one element replaced"""
    xml, count = re.subn(rf'<{tag}>.*?</{tag}>', replacement,
                         fixture('steam/profile.xml'))
    assert count == 1
    return xml

@pytest.mark.parametrize(('url', 'path'), [
    ('https://steamcommunity.com/id/cat', '/id/cat'),
    ('https://steamcommunity.com/id/cat/?l=german', '/id/cat/'),
    ('http://steamcommunity.com/id/cat', '/id/cat'),
    ('steamcommunity.com/id/cat', '/id/cat'),
    (_PROFILE_URL, f'/profiles/{_STEAMID64}'),
])
async def test_steamid64_for_profile(url: str, path: str) -> None:
    async with _running() as (steam, web):
        requested = f'https://steamcommunity.com{path}'
        _serve(web, fixture('steam/profile.xml'), requested)
        assert await steam.steamid64_for_profile(url) == _STEAMID64
        assert web.requests == [('GET', requested)]

@pytest.mark.parametrize('url', [
    '',
    'cat',
    'https://example.com/id/cat',
    'https://steamcommunity.com.example.com/id/cat',
    'https://steamcommunity.com',
    'https://steamcommunity.com/groups/cat',
    'https://steamcommunity.com:99999/id/cat',
])
async def test_steamid64_for_profile_rejects_url(url: str) -> None:
    async with _running() as (steam, web):
        with pytest.raises(SteamValueError):
            await steam.steamid64_for_profile(url)
        assert web.requests == []

async def test_profile_for_steamid64() -> None:
    async with _running() as (steam, web):
        _serve(web, fixture('steam/profile.xml'),
               content_type='text/xml; charset=utf-8')
        assert await steam.profile_for_steamid64(_STEAMID64) == SteamProfile(
            name='Cat', avatar_url=_AVATAR_URL)

async def test_profile_not_found() -> None:
    async with _running() as (steam, web):
        _serve(web, fixture('steam/not_found.xml'))
        with pytest.raises(SteamProfileNotFound):
            await steam.steamid64_for_profile(_PROFILE_URL)

@pytest.mark.parametrize(('error', 'message'), [
    ('<error>Try later.</error>', 'Try later'),
    ('<error/>', 'unspecified error'),
])
async def test_steam_error(error: str, message: str) -> None:
    async with _running() as (steam, web):
        _serve(web, f'<response>{error}</response>')
        with pytest.raises(SteamError, match=message) as e:
            await steam.steamid64_for_profile(_PROFILE_URL)
        assert not isinstance(e.value, SteamProfileNotFound)

@pytest.mark.parametrize('replacement', [
    '', '<steamID64/>', '<steamID64>x</steamID64>',
])
async def test_steamid64_for_profile_bad_field(replacement: str) -> None:
    async with _running() as (steam, web):
        _serve(web, _replaced('steamID64', replacement))
        with pytest.raises(SteamError, match='steamid64'):
            await steam.steamid64_for_profile(_PROFILE_URL)

@pytest.mark.parametrize(('tag', 'replacement', 'message'), [
    ('steamID', '', 'no steamID'),
    ('steamID', '<steamID/>', 'no steamID'),
    ('avatarFull', '', 'no avatar'),
    ('avatarFull', '<avatarFull/>', 'no avatar'),
])
async def test_profile_for_steamid64_bad_field(tag: str, replacement: str,
                                               message: str) -> None:
    async with _running() as (steam, web):
        _serve(web, _replaced(tag, replacement))
        with pytest.raises(SteamError, match=message):
            await steam.profile_for_steamid64(_STEAMID64)

_REQUESTS: list[Callable[[Steam], Awaitable[object]]] = [
    lambda steam: steam.steamid64_for_profile(_PROFILE_URL),
    lambda steam: steam.profile_for_steamid64(_STEAMID64),
]

@pytest.mark.parametrize('call', _REQUESTS)
@pytest.mark.parametrize(('text', 'status', 'content_type', 'message'), [
    ('', 500, 'text/xml', 'HTTP 500'),
    ('<html></html>', 200, 'text/html', 'not text/xml'),
    ('<profile>', 200, 'text/xml', 'parse'),
])
async def test_bad_response(call: Callable[[Steam], Awaitable[object]],
                            text: str, status: int, content_type: str,
                            message: str) -> None:
    async with _running() as (steam, web):
        web.respond(_PROFILE_URL, text, status, content_type)
        with pytest.raises(SteamError, match=message):
            await call(steam)

async def test_timeout() -> None:
    async with _running(timeout=1) as (steam, web):
        web.stall(_PROFILE_URL)
        with pytest.raises(SteamError):
            await steam.profile_for_steamid64(_STEAMID64)
