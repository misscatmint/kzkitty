"""Real game servers, looked up the way /server does it"""

import os

import pytest

from kzkitty.api.a2s import QueryGame, get_a2s
from kzkitty.bot._components import server_component
from kzkitty.bot._lookup import find_api_server, get_server_map
from kzkitty.bot._markdown import escape
from kzkitty.dns import parse_address
from tests.discord import texts
from tests.live.services import run_clients

@pytest.mark.parametrize(('variable', 'default', 'game', 'label'), [
    ('KZKITTY_TEST_CSGO_SERVER', 'serious.club', QueryGame.CSGO, 'CSGO'),
    ('KZKITTY_TEST_CS2_SERVER', '92.62.251.125', QueryGame.CS2, 'CS2'),
])
async def test_server(variable: str, default: str, game: QueryGame,
                      label: str) -> None:
    address = os.environ.get(variable, default)
    async with run_clients():
        host, port = parse_address(address)
        server = await get_a2s().query_server(host, port)
        assert server.game == game

        api, api_map = await get_server_map(server, None)
        assert api is not None
        api_server = await find_api_server(api, server.host, server.ip,
                                           server.port)
        # Only the CS2 API has a list of servers.
        assert (api_server is not None) == (game == QueryGame.CS2)

        component = await server_component(
            server, api, api_map,
            api_connected=api_server.connected if api_server else None)
        payload, _ = component.build()
        text = '\n'.join(texts(dict(payload)))
        assert f'## {escape(server.name)} ({label})' in text
        assert server.map_name in text
