"""Commands for managing a Discord server's game servers"""

import logging
from typing import Any, TYPE_CHECKING

from arc import AutodeferMode, Context, slash_subcommand
from hikari import (ApplicationContextType, ApplicationIntegrationType,
                    BadRequestError, ForbiddenError, MessageFlag,
                    NotFoundError, Permissions, Role)
from hikari.impl import TextDisplayComponentBuilder
if TYPE_CHECKING:
    from arc.abc.client import Client

from kzkitty.api.a2s import QueryGame, get_a2s
from kzkitty.api.kz import api_for_game, api_for_mode
from kzkitty.bot._components import server_list_component
from kzkitty.bot._options import (AddressOption, AlertChannelOption,
                                  MaybeDefaultOption, MaybeLocationOption,
                                  MaybeModeOption, MaybeNameOption,
                                  MaybePingOption, MaybeStatusChannelOption,
                                  SavedAddressOption, StatusChannelOption)
from kzkitty.bot._refresh import add_server_status, remove_server_status
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import AlertSettings, Game, Mode, Server

type _Context = Context[Any]

_logger = logging.getLogger('kzkitty.bot._admin')

_MAX_SERVERS = 10
_MAX_STATUS_SERVERS = 5
_MAX_NAME = 100

class AdminError(Exception):
    """A reason to refuse a command, to show to the user"""

def _guild_id(ctx: _Context) -> int:
    if ctx.guild_id is None:
        raise AdminError('This only works in a Discord server')
    return ctx.guild_id

def _parse_address(address: str) -> tuple[str, int]:
    host, port = parse_address(address.strip())
    return host.lower(), port

async def _find_server(guild_id: int, address: str) -> Server | None:
    """Look up a saved server, however its address is written"""
    parsed = _parse_address(address)
    for db_server in await Server.filter(server_id=guild_id):
        try:
            if _parse_address(db_server.address) == parsed:
                return db_server
        except InvalidAddressError:
            continue
    return None

async def _get_server(ctx: _Context, address: str) -> Server:
    db_server = await _find_server(_guild_id(ctx), address)
    if db_server is None:
        raise AdminError('Server not found')
    return db_server

def _game_mode(mode_name: str, game: Game) -> Mode:
    mode = Mode(mode_name)
    if api_for_mode(mode).game != game:
        raise AdminError(f"{mode} isn't a {game} mode")
    return mode

def _missing_permissions(channel_id: int) -> AdminError:
    return AdminError('The bot needs the View Channel and Send Messages '
                      f'permissions in <#{channel_id}>')

async def _add_status(ctx: _Context, channel_id: int, db_server: Server
                      ) -> None:
    """Add a server to a channel's status message, if there's room"""
    db_servers = await Server.filter(messages__channel_id=channel_id)
    if db_server in db_servers:
        raise AdminError(f'Server already shown in <#{channel_id}>')
    if len(db_servers) >= _MAX_STATUS_SERVERS:
        raise AdminError("Can't show more than "
                         f'{_MAX_STATUS_SERVERS} servers in <#{channel_id}>')
    try:
        await add_server_status(ctx.client, channel_id, db_server)
    except (ForbiddenError, NotFoundError):
        raise _missing_permissions(channel_id) from None
    except BadRequestError:
        _logger.exception('Status message for channel %d refused', channel_id)
        raise AdminError('Discord refused the status message, which may be '
                         'too long') from None

@slash_subcommand('add-server', 'Add a game server')
async def _slash_add_server(ctx: _Context, address: AddressOption,
                            location: MaybeLocationOption=None,
                            mode_name: MaybeModeOption=None,
                            channel: MaybeStatusChannelOption=None) -> None:
    """Save a server, filling in its details from a query"""
    guild_id = _guild_id(ctx)
    if await _find_server(guild_id, address) is not None:
        raise AdminError('Server already added')
    if await Server.filter(server_id=guild_id).count() >= _MAX_SERVERS:
        raise AdminError(f"Can't add more than {_MAX_SERVERS} servers")

    host, port = _parse_address(address)
    server = await get_a2s().query_server(host, port)
    if server.game == QueryGame.CS2:
        game = Game.CS2
    elif server.game == QueryGame.CSGO:
        game = Game.CSGO
    else:
        raise AdminError("That isn't a CSGO or CS2 server")
    preferred_mode = (_game_mode(mode_name, game) if mode_name is not None
                      else None)
    api_server = await api_for_game(game).get_server(server.host, server.ip,
                                                     server.port)
    has_default = await Server.exists(server_id=guild_id, is_default=True)
    db_server = await Server.create(
        name=server.name[:_MAX_NAME],
        address=host if port == 27015 else f'{host}:{port}', game=game,
        preferred_mode=preferred_mode, location=location or '',
        server_id=guild_id, is_default=not has_default,
        last_query=server.to_dict(),
        cs2_server_id=api_server.id if api_server is not None else None)
    if channel is not None:
        try:
            await _add_status(ctx, channel.id, db_server)
        except AdminError as e:
            raise AdminError(f'Server added without a status: {e}') from e
    await ctx.respond('Server added', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('edit-server', "Change a game server's details")
async def _slash_edit_server(ctx: _Context, address: SavedAddressOption,
                             name: MaybeNameOption=None,
                             location: MaybeLocationOption=None,
                             mode_name: MaybeModeOption=None,
                             is_default: MaybeDefaultOption=None) -> None:
    """Change the given details of a saved server"""
    db_server = await _get_server(ctx, address)
    if name is not None:
        db_server.name = name
    if location is not None:
        db_server.location = location
    if mode_name is not None:
        db_server.preferred_mode = _game_mode(mode_name, db_server.game)
    if is_default is not None:
        if is_default:
            await (Server.filter(server_id=db_server.server_id)
                         .update(is_default=False))
        db_server.is_default = is_default
    await db_server.save(update_fields=['name', 'location', 'preferred_mode',
                                        'is_default'])
    await ctx.respond('Server changed', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('remove-server', 'Remove a game server')
async def _slash_remove_server(ctx: _Context, address: SavedAddressOption
                               ) -> None:
    """Delete a saved server"""
    db_server = await _get_server(ctx, address)
    for db_message in await db_server.messages.all():
        await remove_server_status(ctx.client, db_message, db_server)
    await db_server.delete()
    await ctx.respond('Server removed', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('add-server-status',
                  "Show a game server in a channel's status message")
async def _slash_add_server_status(ctx: _Context, address: SavedAddressOption,
                                   channel: StatusChannelOption) -> None:
    """Add a saved server to a channel's status message"""
    await _add_status(ctx, channel.id, await _get_server(ctx, address))
    await ctx.respond('Server status added', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('remove-server-status',
                  'Remove a game server from status messages')
async def _slash_remove_server_status(ctx: _Context,
                                      address: SavedAddressOption,
                                      channel: MaybeStatusChannelOption=None
                                      ) -> None:
    """Remove a saved server from a channel's status message, or all of
    them"""
    db_server = await _get_server(ctx, address)
    db_messages = db_server.messages.all()
    if channel is not None:
        db_messages = db_messages.filter(channel_id=channel.id)
    removed = await db_messages
    if not removed:
        raise AdminError('Server status not found')
    for db_message in removed:
        await remove_server_status(ctx.client, db_message, db_server)
    await ctx.respond('Server status removed', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('list-servers', 'Show the game servers')
async def _slash_list_servers(ctx: _Context) -> None:
    """Show the saved servers and the alert settings"""
    guild_id = _guild_id(ctx)
    db_servers = await (Server.filter(server_id=guild_id)
                              .order_by('id')
                              .prefetch_related('messages'))
    if not db_servers:
        raise AdminError('No servers added')
    settings = await AlertSettings.get_or_none(server_id=guild_id)
    await ctx.respond(component=server_list_component(db_servers, settings),
                      flags=MessageFlag.EPHEMERAL)

@slash_subcommand('set-alerts',
                  'Send alerts when CS2 servers lose their API connection')
async def _slash_set_alerts(ctx: _Context, channel: AlertChannelOption,
                            ping: MaybePingOption=None) -> None:
    """Set where alerts are sent and who they ping"""
    guild_id = _guild_id(ctx)
    ping_user_id = ping_role_id = None
    text = 'Alerts set'
    if isinstance(ping, Role):
        # The @everyone role has the Discord server's ID.
        if ping.id == guild_id:
            raise AdminError("Alerts can't ping everyone")
        ping_role_id = int(ping.id)
        if not ping.is_mentionable:
            text += (". The role won't be pinged unless its settings let "
                     'anyone mention it')
    elif ping is not None:
        ping_user_id = int(ping.id)

    confirmation = TextDisplayComponentBuilder(
        content='CS2 API alerts will be sent here')
    try:
        await ctx.client.rest.create_message(channel=channel.id,
                                             component=confirmation)
    except (ForbiddenError, NotFoundError):
        raise _missing_permissions(channel.id) from None
    defaults = {'channel_id': int(channel.id), 'ping_user_id': ping_user_id,
                'ping_role_id': ping_role_id}
    await AlertSettings.update_or_create( # pyright: ignore[reportUnknownMemberType]
                                         server_id=guild_id,
                                         defaults=defaults)
    await ctx.respond(text, flags=MessageFlag.EPHEMERAL)

@slash_subcommand('remove-alerts', 'Stop sending alerts')
async def _slash_remove_alerts(ctx: _Context) -> None:
    """Delete the alert settings"""
    guild_id = _guild_id(ctx)
    if not await AlertSettings.filter(server_id=guild_id).delete():
        raise AdminError("Alerts aren't set")
    await Server.filter(server_id=guild_id).update(api_down_since=None)
    await ctx.respond('Alerts removed', flags=MessageFlag.EPHEMERAL)

def register_admin(client: Client[Any]) -> None:
    """Add the /setup commands to a client"""
    group = client.include_slash_group(
        'setup', 'Manage game servers', autodefer=AutodeferMode.EPHEMERAL,
        default_permissions=Permissions.MANAGE_GUILD,
        integration_types=[ApplicationIntegrationType.GUILD_INSTALL],
        invocation_contexts=[ApplicationContextType.GUILD])
    group.include(_slash_add_server)
    group.include(_slash_edit_server)
    group.include(_slash_remove_server)
    group.include(_slash_add_server_status)
    group.include(_slash_remove_server_status)
    group.include(_slash_list_servers)
    group.include(_slash_set_alerts)
    group.include(_slash_remove_alerts)
