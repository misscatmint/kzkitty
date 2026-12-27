"""Periodic deletion of data from Discord servers that the bot has left"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from arc.abc.client import Client

from kzkitty.models import (AlertSettings, MissingDiscordServer, Server,
                            ServerMessage)

type _Client = Client[Any]

_DELETE_AFTER = timedelta(days=7)

_logger = logging.getLogger('kzkitty.bot._cleanup')

async def _delete_discord_server(server_id: int) -> None:
    """Delete a Discord server's servers, status messages, and alert
    settings"""
    db_messages = await (ServerMessage.filter(servers__server_id=server_id)
                                      .distinct())
    await Server.filter(server_id=server_id).delete()
    for db_message in db_messages:
        if not await db_message.servers.all().exists():
            await db_message.delete()
    await AlertSettings.filter(server_id=server_id).delete()

async def _clean_up(client: _Client) -> None:
    """Delete data of Discord servers that the bot hasn't been in for a
    while"""
    current_ids = {int(guild.id)
                   async for guild in client.rest.fetch_my_guilds()}
    if not current_ids:
        _logger.warning('Not cleaning up, since Discord listed no servers')
        return
    saved_ids = ({s.server_id for s in await Server.all()}
                 | {s.server_id for s in await AlertSettings.all()})
    missing = {m.server_id: m for m in await MissingDiscordServer.all()}
    now = datetime.now(tz=UTC)
    for server_id in saved_ids - current_ids:
        if server_id not in missing:
            _logger.info('Not in Discord server %d, so its data will be '
                         'deleted in %d days', server_id, _DELETE_AFTER.days)
            await MissingDiscordServer.create(server_id=server_id, since=now)
        elif now - missing[server_id].since >= _DELETE_AFTER:
            _logger.info('Deleting data of Discord server %d', server_id)
            await _delete_discord_server(server_id)
            await missing[server_id].delete()
    for server_id in missing.keys() - (saved_ids - current_ids):
        await missing[server_id].delete()

async def cleanup_loop(client: _Client) -> None:
    """Wrapper to avoid hikari-arc's 4 failure limit in IntervalLoop"""
    try:
        await _clean_up(client)
    except Exception:
        _logger.exception('Cleaning up failed')
