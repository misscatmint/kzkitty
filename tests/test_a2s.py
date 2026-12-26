import asyncio
from datetime import timedelta

import pytest

from kzkitty.api.a2s import (A2S, QueryAppID, QueryGame, QueryServer,
                             QueryServerDataError, QueryTimeoutError)
from kzkitty.dns import InvalidAddressError
from tests.a2s_server import A2SServer, run_a2s_server
from tests.fake_dns import fake_dns

async def _query(server: A2SServer) -> QueryServer:
    a2s = A2S(timeout=0.2, allow_private=True)
    try:
        return await a2s.query_server('127.0.0.1', server.port)
    finally:
        await a2s.close()

async def test_query_server() -> None:
    async with run_a2s_server(A2SServer(
            name='KZ', map='workshop/3121168339/kz_grotto', max_players=12,
            players=[('cat', 90.0), ('mint', 5.0)])) as server:
        result = await _query(server)
    assert result.name == 'KZ'
    assert result.game == QueryGame.CS2
    assert result.app_id == QueryAppID.CS2
    assert result.full_map_name == 'workshop/3121168339/kz_grotto'
    assert result.map_name == 'kz_grotto'
    assert (result.player_count, result.max_players) == (2, 12)
    assert [(p.name, p.duration) for p in result.players] == [
        ('cat', timedelta(seconds=90)), ('mint', timedelta(seconds=5))]

@pytest.mark.parametrize(('game', 'app_id', 'url'), [
    (QueryGame.CS2, QueryAppID.CS2, 'steam://run/730//+connect%20'),
    (QueryGame.CSGO, QueryAppID.CSGO, 'steam://run/4465480//+connect%20'),
    (QueryGame.CSGO, QueryAppID.CS2, None),
])
async def test_connect_url(game: QueryGame, app_id: QueryAppID,
                           url: str | None) -> None:
    async with run_a2s_server(A2SServer(game=game, app_id=app_id)) as server:
        result = await _query(server)
    expected = f'{url}127.0.0.1:{server.port}' if url is not None else None
    assert result.connect_url() == expected
    result.host = 'kz.example.com;quit'
    assert result.connect_url() is None

async def test_query_server_saves_and_loads() -> None:
    async with run_a2s_server(A2SServer(players=[('cat', 90.0)])) as server:
        result = await _query(server)
    assert QueryServer.from_dict(result.to_dict()) == result
    with pytest.raises(QueryServerDataError):
        QueryServer.from_dict({'name': 'KZ'})

async def test_query_server_shares_result_between_names() -> None:
    a2s = A2S(timeout=0.2, allow_private=True)
    fake_dns().hosts['kz.example.com'] = '127.0.0.1'
    async with run_a2s_server(A2SServer()) as server:
        try:
            by_name, by_ip = await asyncio.gather(
                a2s.query_server('kz.example.com', server.port),
                a2s.query_server('127.0.0.1', server.port))
            again = await a2s.query_server('kz.example.com', server.port)
        finally:
            await a2s.close()
    assert (by_name.host, by_ip.host) == ('kz.example.com', '127.0.0.1')
    assert again == by_name
    assert server.info_requests == 1

async def test_query_server_timeout() -> None:
    async with run_a2s_server(A2SServer(is_up=False)) as server:
        with pytest.raises(QueryTimeoutError):
            await _query(server)

async def test_query_server_rejects_private_addresses() -> None:
    a2s = A2S(timeout=0.2)
    with pytest.raises(InvalidAddressError):
        await a2s.query_server('127.0.0.1', 27015)

@pytest.mark.parametrize('port', [0, 80, 65536])
async def test_query_server_rejects_ports(port: int) -> None:
    a2s = A2S(timeout=0.2, allow_private=True)
    with pytest.raises(InvalidAddressError):
        await a2s.query_server('127.0.0.1', port)
