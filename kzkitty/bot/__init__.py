"""Discord bot setup and startup"""

import logging
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import Sequence

from arc import GatewayClient, RESTClient
from arc.abc.client import Client
from arc.utils import IntervalLoop
from hikari import (ApplicationIntegrationType, GatewayBot, Intents,
                    RESTBot)

from kzkitty.api.a2s import close_a2s, init_a2s
from kzkitty.api.kz import close_api, init_api
from kzkitty.api.steam import close_steam, init_steam
from kzkitty.bot._commands import register
from kzkitty.bot._lookup import init_links
from kzkitty.bot._refresh import (SERVER_MESSAGE_SLACK, refresh_map_db_loop,
                                  refresh_server_loop)
from kzkitty.models import close_db, import_default_servers, init_db

type _Client = Client[Any]

HEALTHCHECK_USER_AGENT = 'kzkitty-healthcheck'

_INTEGRATION_TYPES = [ApplicationIntegrationType.GUILD_INSTALL,
                      ApplicationIntegrationType.USER_INSTALL]

_logger = logging.getLogger('kzkitty.bot')

def _setup(client: _Client, db_url: str, refresh_db_hours: int,
           refresh_server_mins: int, api_timeout: int, steam_timeout: int,
           a2s_timeout: int, public_url: str | None,
           alert_channel_id: int | None,
           alert_user_ids: Sequence[int]) -> None:
    """Register bot commands and hooks"""
    init_links(public_url)
    if a2s_timeout + SERVER_MESSAGE_SLACK >= refresh_server_mins * 60:
        raise ValueError(f'a2s_timeout ({a2s_timeout}s) plus '
                         f'{SERVER_MESSAGE_SLACK}s server message slack '
                         'must be shorter than the refresh interval '
                         f'({refresh_server_mins}m)')

    register(client)

    refresh_db_loop = IntervalLoop(refresh_map_db_loop,
                                   hours=refresh_db_hours,
                                   run_on_start=True)
    refresh_servers_loop = IntervalLoop(refresh_server_loop,
                                        minutes=refresh_server_mins,
                                        run_on_start=True)
    async def startup(client: _Client) -> None:
        init_api(timeout=api_timeout)
        init_a2s(timeout=a2s_timeout)
        init_steam(timeout=steam_timeout)
        await init_db(db_url)
        try:
            await import_default_servers()
        except Exception:
            _logger.exception('Importing default servers failed')
        refresh_db_loop.start()
        refresh_servers_loop.start(client, refresh_server_mins * 60,
                                   alert_channel_id, alert_user_ids)
    client.add_startup_hook(startup)

    async def shutdown(_: _Client) -> None:
        await close_api()
        await close_steam()
        await close_a2s()
        await close_db()
    client.add_shutdown_hook(shutdown)

def run(discord_token: str, db_url: str, refresh_db_hours: int=24,
        refresh_server_mins: int=1, api_timeout: int=3, steam_timeout: int=5,
        a2s_timeout: int=5, public_url: str | None=None,
        alert_channel_id: int | None=None,
        alert_user_ids: Sequence[int]=()) -> None:
    """Start the bot's main event loop (as a gateway bot)"""
    bot = GatewayBot(discord_token, intents=Intents.NONE, banner=None,
                     suppress_optimization_warning=True)
    client = GatewayClient(bot, integration_types=_INTEGRATION_TYPES)
    _setup(client, db_url, refresh_db_hours, refresh_server_mins, api_timeout,
           steam_timeout, a2s_timeout, public_url, alert_channel_id,
           alert_user_ids)
    bot.run(check_for_updates=False)

def runrest(host: str, port: int, discord_token: str, db_url: str,
            refresh_db_hours: int=24, refresh_server_mins: int=1,
            api_timeout: int=3, steam_timeout: int=5, a2s_timeout: int=5,
            public_url: str | None=None,
            alert_channel_id: int | None=None,
            alert_user_ids: Sequence[int]=()) -> None:
    """Start the bot's main event loop (as a REST bot)"""
    bot = RESTBot(discord_token, banner=None,
                  suppress_optimization_warning=True)
    client = RESTClient(bot, integration_types=_INTEGRATION_TYPES)
    _setup(client, db_url, refresh_db_hours, refresh_server_mins, api_timeout,
           steam_timeout, a2s_timeout, public_url, alert_channel_id,
           alert_user_ids)
    # The health check would otherwise be in the access log every 30 seconds.
    logging.getLogger('hikari.interaction_server').addFilter(
        lambda record: HEALTHCHECK_USER_AGENT not in record.getMessage())
    bot.run(host=host, port=port, check_for_updates=False)
