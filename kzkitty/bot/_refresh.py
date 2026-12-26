"""Periodic map database and server refreshes, status messages and alerts"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

from arc.abc.client import Client
from hikari import ForbiddenError, NotFoundError
from tortoise.exceptions import DoesNotExist
if TYPE_CHECKING:
    from hikari.api import ComponentBuilder

from kzkitty.api.a2s import QueryServer, QueryTimeoutError, get_a2s
from kzkitty.api.kz import refresh_map_db
from kzkitty.bot._components import (api_down_component,
                                     api_restored_component,
                                     api_status_component,
                                     connect_hint_component, server_component,
                                     server_unavailable_component)
from kzkitty.bot._lookup import (api_is_up, get_cs2_connections, get_ip_link,
                                 get_server_map, is_connected,
                                 needs_connect_hint)
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import (APIStatus, Game, QueryFailure, Server,
                            ServerMessage)

type _Client = Client[Any]

SERVER_MESSAGE_SLACK = 5
_SERVER_DOWN_FAILURES = 5

_logger = logging.getLogger('kzkitty.bot._refresh')

_tasks: set[asyncio.Task[Any]] = set()

def _cleanup_task(task: asyncio.Task[Any]) -> None:
    _tasks.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        _logger.error('Task %s failed', task.get_name(), exc_info=exc)

def _create_task[T](coro: Coroutine[Any, Any, T], *, name: str | None=None
                    ) -> None:
    """Register a task (and keep a reference to it)"""
    task = asyncio.create_task(coro, name=name)
    _tasks.add(task)
    task.add_done_callback(_cleanup_task)

# Wrapper to avoid hikari-arc's 4 failure limit for IntervalLoop functions
async def refresh_map_db_loop() -> None:
    try:
        await refresh_map_db()
    except Exception:
        _logger.exception('Map database refresh failed')

async def _send_server_message(client: _Client, channel_id: int,
                               message_id: int | None,
                               components: Sequence[ComponentBuilder]) -> int:
    """Edit a status message, or create it if there isn't one, and get its
    ID"""
    if message_id is not None:
        try:
            await client.rest.edit_message(channel_id, message_id,
                                           components=components)
        except NotFoundError:
            _logger.info('server message %s in channel %s not found',
                         message_id, channel_id)
        else:
            return message_id
    message = await client.rest.create_message(channel=channel_id,
                                               components=components)
    return int(message.id)

async def _update_server_message(client: _Client, db_message: ServerMessage,
                                 components: Sequence[ComponentBuilder]
                                 ) -> None:
    """Create/update a saved status message"""
    try:
        message_id = await _send_server_message(
            client, db_message.channel_id, db_message.message_id, components)
    except ForbiddenError:
        _logger.info('sending server message in channel %s forbidden',
                     db_message.channel_id)
        return
    except NotFoundError:
        _logger.info('server message channel %s not found',
                     db_message.channel_id)
        return
    if message_id != db_message.message_id:
        db_message.message_id = message_id
        await db_message.save(update_fields=['message_id'])

async def _query_server(db_server: Server) -> None:
    """Query a server and save its result, or why the query failed"""
    a2s = get_a2s()
    try:
        host, port = parse_address(db_server.address)
        server = await a2s.query_server(host, port)
    except InvalidAddressError:
        _logger.info('a2s query to %s failed: invalid address',
                     db_server.address)
        failure = QueryFailure.INVALID_ADDRESS
    except QueryTimeoutError:
        _logger.info('a2s query to %s timed out', db_server.address)
        failure = QueryFailure.TIMED_OUT
    except Exception:
        _logger.info('a2s query to %s failed', db_server.address,
                     exc_info=True)
        failure = QueryFailure.FAILED
    else:
        db_server.last_query = server.to_dict()
        db_server.failure_count = 0
        await db_server.save(update_fields=['last_query', 'failure_count'])
        return

    db_server.failure_count += 1
    db_server.last_failure = failure
    await db_server.save(update_fields=['failure_count', 'last_failure'])

async def _server_status_component(db_server: Server,
                                   connections: dict[int, bool] | None
                                   ) -> tuple[ComponentBuilder, bool]:
    """Build a server's status component from its saved query, and whether it
    needs the connect hint"""
    last_query = db_server.last_query
    if (last_query is None
        or db_server.failure_count >= _SERVER_DOWN_FAILURES):
        return (server_unavailable_component(db_server,
                                             db_server.last_failure),
                False)
    try:
        server = QueryServer.from_dict(last_query)
        api, api_map = await get_server_map(server, db_server.preferred_mode)
        ip_link = get_ip_link(db_server, server)
        api_connected = is_connected(db_server, connections)
        component = await server_component(server, api, api_map,
                                           location=db_server.location,
                                           truncate=True,
                                           api_connected=api_connected,
                                           ip_link=ip_link)
        return component, needs_connect_hint(server, ip_link)
    except Exception:
        # Anything raised here would stop the other servers' updates too.
        _logger.exception('Rendering %s failed', db_server.address)
        return (server_unavailable_component(db_server, QueryFailure.FAILED),
                False)

async def _server_message_components(db_servers: Sequence[Server],
                                     connections: dict[int, bool] | None
                                     ) -> list[ComponentBuilder]:
    """Build a status message from its servers' saved queries"""
    results = await asyncio.gather(*(_server_status_component(s, connections)
                                     for s in db_servers))
    api_statuses = {s.game: s.is_up for s in await APIStatus.all()}
    components = [component for component, _ in results]
    components.append(api_status_component([(g, api_statuses[g])
                                            for g in Game
                                            if g in api_statuses]))
    if any(needs_hint for _, needs_hint in results):
        components.append(connect_hint_component())
    return components

async def add_server_status(client: _Client, channel_id: int,
                            db_server: Server) -> None:
    """Add a server to a channel's status message.

    Nothing is saved if Discord refuses the message, and its error is raised.
    """
    await _query_server(db_server)
    db_message = await ServerMessage.filter(channel_id=channel_id).first()
    message_id = None
    db_servers = [db_server]
    if db_message is not None:
        message_id = db_message.message_id
        db_servers = [*await db_message.servers.all().order_by('id'),
                      db_server]
    components = await _server_message_components(
        db_servers, await get_cs2_connections())
    message_id = await _send_server_message(client, channel_id, message_id,
                                            components)
    if db_message is None:
        db_message = await ServerMessage.create(channel_id=channel_id,
                                                message_id=message_id)
    elif message_id != db_message.message_id:
        db_message.message_id = message_id
        await db_message.save(update_fields=['message_id'])
    await db_server.messages.add(db_message)

async def remove_server_status(client: _Client, db_message: ServerMessage,
                               db_server: Server) -> None:
    """Remove a server from a status message, deleting the message if it was
    the last one"""
    await db_server.messages.remove(db_message)
    db_servers = await db_message.servers.all().order_by('id')
    if db_servers:
        components = await _server_message_components(
            db_servers, await get_cs2_connections())
        await _update_server_message(client, db_message, components)
        return
    await db_message.delete()
    if db_message.message_id is None:
        return
    try:
        await client.rest.delete_message(db_message.channel_id,
                                         db_message.message_id)
    except (ForbiddenError, NotFoundError):
        _logger.info('deleting server message %s in channel %s failed',
                     db_message.message_id, db_message.channel_id)

async def _refresh_server_message(client: _Client, db_message: ServerMessage,
                                  connections: dict[int, bool] | None,
                                  delay: float) -> None:
    """Update a status message from its servers' saved queries"""
    await asyncio.sleep(delay)
    try:
        await db_message.refresh_from_db()
    except DoesNotExist:
        return
    db_servers = await db_message.servers.all().order_by('id')
    if not db_servers:
        return

    components = await _server_message_components(db_servers, connections)
    await _update_server_message(client, db_message, components)

async def _send_api_alerts(client: _Client, channel_id: int,
                           user_ids: Sequence[int], db_servers: list[Server],
                           connections: dict[int, bool] | None) -> None:
    """Report servers that answer queries but whose connection to the CS2 API
    went down or came back"""
    servers = {s.cs2_server_id: s for s in db_servers
               if s.cs2_server_id is not None and s.failure_count == 0}
    down: dict[int, Server] = {}
    restored: dict[int, tuple[Server, datetime]] = {}
    for cs2_server_id, db_server in servers.items():
        connected = is_connected(db_server, connections)
        if connected is None:
            _logger.warning('CS2 server ID %d (%s) not found in the API',
                            cs2_server_id, db_server.address)
            continue
        down_since = db_server.api_down_since
        if not connected and down_since is None:
            down[cs2_server_id] = db_server
        elif connected and down_since is not None:
            restored[cs2_server_id] = db_server, down_since

    # The database is only updated once a message is sent, so failed messages
    # are retried on the next refresh.
    now = datetime.now(tz=UTC)
    if down:
        component = api_down_component(list(down.values()),
                                       api_up=connections is not None,
                                       user_ids=user_ids, time=now)
        await client.rest.create_message(channel=channel_id,
                                         component=component,
                                         user_mentions=user_ids)
        await (Server.filter(cs2_server_id__in=list(down))
                     .update(api_down_since=now))
    if restored:
        component = api_restored_component(list(restored.values()),
                                           user_ids=user_ids, time=now)
        await client.rest.create_message(channel=channel_id,
                                         component=component,
                                         user_mentions=user_ids)
        await (Server.filter(cs2_server_id__in=list(restored))
                     .update(api_down_since=None))

async def _refresh_servers(client: _Client, interval: float,
                           alert_channel_id: int | None,
                           alert_user_ids: Sequence[int]) -> None:
    """Query servers and APIs, then queue status message updates"""
    db_servers = await (Server.filter(messages__id__isnull=False)
                              .distinct())
    games = list(Game)
    query_results, are_up, connections = await asyncio.gather(
        asyncio.gather(*(_query_server(s) for s in db_servers),
                       return_exceptions=True),
        asyncio.gather(*(api_is_up(g) for g in games)),
        get_cs2_connections())
    for db_server, result in zip(db_servers, query_results, strict=True):
        if isinstance(result, BaseException):
            _logger.error('Saving the query for %s failed', db_server.address,
                          exc_info=result)
    checked_at = datetime.now(tz=UTC)
    for game, is_up in zip(games, are_up, strict=True):
        await APIStatus.update_or_create( # pyright: ignore[reportUnknownMemberType]
                                         game=game,
                                         defaults={'is_up': is_up,
                                                   'checked_at': checked_at})

    db_messages = await ServerMessage.all()
    timeout = get_a2s().timeout or 0
    spread = interval - (timeout + SERVER_MESSAGE_SLACK)
    step = spread / max(len(db_messages), 1)
    for i, db_message in enumerate(db_messages):
        delay = i * step
        _create_task(_refresh_server_message(client, db_message, connections,
                                             delay),
                     name=f'refresh server message {db_message.channel_id}')

    if alert_channel_id is not None:
        await _send_api_alerts(client, alert_channel_id, alert_user_ids,
                               db_servers, connections)

async def refresh_server_loop(client: _Client, interval: float,
                               alert_channel_id: int | None,
                               alert_user_ids: Sequence[int]) -> None:
    """Wrapper to avoid hikari-arc's 4 failure limit in IntervalLoop"""
    try:
        await _refresh_servers(client, interval, alert_channel_id,
                               alert_user_ids)
    except Exception:
        _logger.exception('Refreshing servers failed')
