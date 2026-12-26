"""Presence and website for running alongside the REST bot"""

import asyncio
import logging
from pathlib import Path

from aiohttp import web
from hikari import GatewayBot, Intents, StoppingEvent
from hikari.applications import get_token_id

from kzkitty.api.a2s import QueryServer, QueryServerDataError
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import Server, close_db, init_db

_PAGES = Path(__file__).parent / 'pages'

_logger = logging.getLogger('kzkitty.sidecar')

async def _connect(request: web.Request) -> web.Response:
    """Redirect to the Steam URL for joining a server"""
    address = request.match_info['address']
    try:
        parse_address(address)
    except InvalidAddressError:
        raise web.HTTPNotFound from None
    # The same address can have a row per Discord server.
    for db_server in await Server.filter(address=address):
        if db_server.last_query is None:
            continue
        try:
            url = QueryServer.from_dict(db_server.last_query).connect_url()
        except QueryServerDataError:
            continue
        if url is not None:
            raise web.HTTPFound(url)
    raise web.HTTPNotFound

# ruff: ignore[unused-async]
async def _page(request: web.Request) -> web.FileResponse:
    """Serve the privacy policy or terms of service"""
    return web.FileResponse(_PAGES / f'{request.match_info["page"]}.html')

def make_app(discord_token: str) -> web.Application:
    """Create the website, with the bot's install link as its front page"""
    install_url = ('https://discord.com/oauth2/authorize?client_id='
                   f'{get_token_id(discord_token)}')

    # ruff: ignore[unused-async]
    async def install(_: web.Request) -> web.Response:
        raise web.HTTPFound(install_url)

    app = web.Application()
    app.add_routes([web.get('/', install),
                    web.get('/{page:privacy|terms}', _page),
                    web.get('/connect/{address}', _connect)])
    return app

def run(discord_token: str, db_url: str, host: str, port: int) -> None:
    """Show the bot as online and serve its website"""
    bot = GatewayBot(discord_token, intents=Intents.NONE, banner=None,
                     suppress_optimization_warning=True)
    runner = web.AppRunner(make_app(discord_token))

    # Set up before the bot starts so that a failure here exits the process
    # (hikari only logs exceptions raised in its event listeners).
    async def start() -> None:
        await init_db(db_url)
        try:
            await runner.setup()
            await web.TCPSite(runner, host, port).start()
        except:
            # The open database would otherwise keep the process from exiting.
            await close_db()
            raise
        _logger.info('Serving the website on %s:%d', host, port)
    asyncio.get_event_loop().run_until_complete(start())

    async def stopping(_: StoppingEvent) -> None:
        await runner.cleanup()
        await close_db()
    bot.event_manager.subscribe(StoppingEvent, stopping)

    bot.run(check_for_updates=False)
