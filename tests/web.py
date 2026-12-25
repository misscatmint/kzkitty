"""A local HTTPS server that stands in for the services kzkitty uses"""

import asyncio
import atexit
import json
import os
import ssl
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import (AsyncGenerator, Awaitable, Callable,
                                 Mapping)

    from pydantic import JsonValue

import trustme
from aiohttp import web
from aiohttp.connector import (
    _SSL_CONTEXT_VERIFIED) # pyright: ignore[reportPrivateUsage]

from tests.fake_dns import fake_dns

type Handler = Callable[[web.BaseRequest], Awaitable[web.StreamResponse]]

_FIXTURES = Path(__file__).parent / 'fixtures'
_HOSTS = ('api.cs2kz.org', 'avatars.fastly.steamstatic.com', 'discord.com',
          'kztimerglobal.com', 'raw.githubusercontent.com',
          'steamcommunity.com', 'vnlkz.com')

def fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()

@cache
def _ssl_context() -> ssl.SSLContext:
    """Create a certificate for the services and make this process trust it"""
    temp_directory = TemporaryDirectory(prefix='kzkitty-tests-')
    atexit.register(temp_directory.cleanup)
    directory = Path(temp_directory.name)
    ca = trustme.CA()
    ca.cert_pem.write_to_path(directory / 'ca.pem')
    os.environ['SSL_CERT_FILE'] = str(directory / 'ca.pem')
    # aiohttp made its default context on import, before SSL_CERT_FILE.
    _SSL_CONTEXT_VERIFIED.load_verify_locations(directory / 'ca.pem')
    cert_path = directory / 'server.pem'
    ca.issue_cert(*_HOSTS).private_key_and_cert_chain_pem.write_to_path(
        cert_path)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert_path)
    return context

@dataclass
class _Response:
    text: str
    status: int
    content_type: str

class FakeWeb:
    """Answers requests by URL (without the query), or with a 404"""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self._handlers: dict[str, Handler] = {}
        self._responses: dict[str, _Response] = {}
        self._released = asyncio.Event()

    def handle(self, url: str, handler: Handler) -> None:
        self._handlers[url] = handler

    def remove(self, url: str) -> None:
        del self._handlers[url]

    def respond(self, url: str, text: str='', status: int=200,
                content_type: str='application/json') -> None:
        self._responses[url] = _Response(text, status, content_type)

    def respond_json(self, url: str, data: JsonValue) -> None:
        self.respond(url, json.dumps(data))

    def respond_query(self, url: str, query: Mapping[str, str | None],
                      text: str,
                      content_type: str='application/json') -> None:
        """Answer the query holding these values, with None for absent ones.

        Other queries of the URL get a 400, unless registered by another call.
        """
        earlier = self._handlers.get(url)

        async def handler(request: web.BaseRequest) -> web.StreamResponse:
            if all(request.query.get(k) == v for k, v in query.items()):
                return web.Response(
                    body=text.encode(),
                    headers={'Content-Type': content_type})
            if earlier is not None:
                return await earlier(request)
            return web.Response(status=400)

        self.handle(url, handler)

    def stall(self, url: str) -> None:
        """Never answer a URL's requests while the server runs"""
        async def handler(_: web.BaseRequest) -> web.StreamResponse:
            await self._released.wait()
            return web.Response()

        self.handle(url, handler)

    def release(self) -> None:
        """Let stalled requests finish"""
        self._released.set()

    async def dispatch(self, request: web.BaseRequest) -> web.StreamResponse:
        url = f'https://{request.host}{request.path}'
        self.requests.append((request.method, url))
        if url in self._handlers:
            return await self._handlers[url](request)
        response = self._responses.get(url)
        if response is None:
            return web.Response(status=404)
        return web.Response(text=response.text, status=response.status,
                            content_type=response.content_type)

@asynccontextmanager
async def run_fake_web() -> AsyncGenerator[FakeWeb]:
    """Serve the services' real URLs from a local server"""
    fake_web = FakeWeb()
    runner = web.ServerRunner(web.Server(fake_web.dispatch))
    await runner.setup()
    try:
        site = web.TCPSite(runner, '127.0.0.1', 0, ssl_context=_ssl_context())
        await site.start()
        port: int = runner.addresses[0][1]
        fake_dns().https_ports.update(dict.fromkeys(_HOSTS, port))
        yield fake_web
    finally:
        fake_web.release()
        await runner.cleanup()
