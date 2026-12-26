"""Commands for managing a Discord server's game servers"""

from typing import Any, TYPE_CHECKING

from arc import AutodeferMode, Context, slash_subcommand
from hikari import (ApplicationContextType, ApplicationIntegrationType,
                    MessageFlag, Permissions)
if TYPE_CHECKING:
    from arc.abc.client import Client

from kzkitty.api.a2s import QueryGame, get_a2s
from kzkitty.api.kz import api_for_game, api_for_mode
from kzkitty.bot._components import server_list_component
from kzkitty.bot._options import (AddressOption, MaybeDefaultOption,
                                  MaybeLocationOption, MaybeModeOption,
                                  MaybeNameOption, SavedAddressOption)
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import Game, Mode, Server

type _Context = Context[Any]

_MAX_SERVERS = 10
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

@slash_subcommand('add-server', 'Add a game server')
async def _slash_add_server(ctx: _Context, address: AddressOption,
                            location: MaybeLocationOption=None,
                            mode_name: MaybeModeOption=None) -> None:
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
    await Server.create(
        name=server.name[:_MAX_NAME],
        address=host if port == 27015 else f'{host}:{port}', game=game,
        preferred_mode=preferred_mode, location=location or '',
        server_id=guild_id, is_default=not has_default,
        last_query=server.to_dict(),
        cs2_server_id=api_server.id if api_server is not None else None)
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
    await db_server.delete()
    await ctx.respond('Server removed', flags=MessageFlag.EPHEMERAL)

@slash_subcommand('list-servers', 'Show the game servers')
async def _slash_list_servers(ctx: _Context) -> None:
    """Show the saved servers and their details"""
    db_servers = await (Server.filter(server_id=_guild_id(ctx))
                              .order_by('id'))
    if not db_servers:
        raise AdminError('No servers added')
    await ctx.respond(component=server_list_component(db_servers),
                      flags=MessageFlag.EPHEMERAL)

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
    group.include(_slash_list_servers)
