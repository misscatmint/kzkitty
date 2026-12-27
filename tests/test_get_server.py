"""Finding a game server in the CS2 API's server list"""

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pydantic import JsonValue

import pytest

from kzkitty.api.kz.cs2 import CS2API
from kzkitty.bot._lookup import find_api_server
from tests.fake_dns import fake_dns
from tests.web import run_fake_web

_URL = 'https://api.cs2kz.org/servers'
_IP = '1.1.1.1'

def _server(server_id: int, host: str, port: int=27015,
            connected: bool=True) -> dict[str, JsonValue]:
    """Build a server as the API lists it"""
    return {'id': server_id, 'host': host, 'port': port,
            'connection_info': {} if connected else None}

async def _find(servers: list[JsonValue], host: str, ip: str=_IP,
                port: int=27015) -> int | None:
    """Get the ID of the server found in a list of servers"""
    async with run_fake_web() as web:
        web.respond_json(_URL, {'values': servers})
        api = CS2API(timeout=5)
        try:
            server = await find_api_server(api, host, ip, port)
        finally:
            await api.close()
    return None if server is None else server.id

@pytest.mark.parametrize(('listed', 'host'), [
    ('kz.example.com', 'kz.example.com'),
    ('KZ.Example.com', 'kz.example.COM'),
    (_IP, 'kz.example.com'),
])
async def test_matches_listed_host(listed: str, host: str) -> None:
    servers: list[JsonValue] = [_server(1, 'other.example.com'),
                                _server(2, listed)]
    assert await _find(servers, host) == 2
    assert fake_dns().lookups == []

async def test_matches_resolved_host() -> None:
    fake_dns().hosts['other.example.com'] = '8.8.8.8'
    fake_dns().hosts['listed.example.com'] = _IP
    servers: list[JsonValue] = [_server(1, 'other.example.com'),
                                _server(2, 'listed.example.com')]
    assert await _find(servers, 'kz.example.com') == 2

async def test_port_must_match() -> None:
    fake_dns().hosts['listed.example.com'] = _IP
    servers: list[JsonValue] = [
        _server(1, 'kz.example.com', port=27016),
        _server(2, _IP, port=27016),
        _server(3, 'listed.example.com', port=27016)]
    assert await _find(servers, 'kz.example.com') is None
    assert await _find(servers, 'kz.example.com', port=27016) == 1

@pytest.mark.parametrize('host', ['kz.example.com', 'listed.example.com'])
async def test_prefers_connected_server(host: str) -> None:
    fake_dns().hosts['listed.example.com'] = _IP
    servers: list[JsonValue] = [_server(1, host, connected=False),
                                _server(2, host)]
    assert await _find(servers, 'kz.example.com') == 2

async def test_finds_unconnected_server() -> None:
    servers: list[JsonValue] = [_server(1, _IP, connected=False)]
    assert await _find(servers, 'kz.example.com') == 1

async def test_skips_unresolvable_hosts() -> None:
    fake_dns().hosts['private.example.com'] = '10.0.0.1'
    fake_dns().hosts['listed.example.com'] = _IP
    servers: list[JsonValue] = [
        _server(1, 'missing.example.com'),
        _server(2, 'private.example.com'),
        _server(3, 'not a host'),
        _server(4, 'listed.example.com')]
    assert await _find(servers, 'kz.example.com') == 4

async def test_no_match() -> None:
    fake_dns().hosts['other.example.com'] = '8.8.8.8'
    servers: list[JsonValue] = [_server(1, 'other.example.com')]
    assert await _find(servers, 'kz.example.com') is None
    assert await _find([], 'kz.example.com') is None
