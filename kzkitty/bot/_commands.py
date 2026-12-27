"""Slash command implementations"""

import asyncio
import logging
from math import ceil
from typing import Any, TYPE_CHECKING

from arc import (AutodeferMode, Context, UnderCooldownError, slash_command,
                 user_limiter, with_hook)
from hikari import MessageFlag, User
from tortoise.exceptions import DoesNotExist
if TYPE_CHECKING:
    from arc.abc.client import Client

from kzkitty.api.a2s import QueryA2SError, QueryTimeoutError, get_a2s
from kzkitty.api.kz import (API, APIError, APIHTTPError, APIMap,
                            APIMapAmbiguousError, APIMapError, APIMapper,
                            Profile, Record, api_for_mode)
from kzkitty.api.steam import (SteamError, SteamProfileNotFound,
                               SteamValueError, get_steam)
from kzkitty.bot._admin import AdminError, register_admin
from kzkitty.bot._components import (connect_hint_component, map_component,
                                     mapper_component,
                                     pb_component, profile_component,
                                     recent_component, server_component)
from kzkitty.bot._lookup import (api_is_up, find_api_server, find_mappers,
                                 get_cs2_connections, get_ip_link, get_map,
                                 get_server_map, is_connected, mapper_names,
                                 mode_in_game, needs_connect_hint,
                                 parse_map_key)
from kzkitty.bot._markdown import escape
from kzkitty.bot._options import (MapOption, MapperOption, MaybeAddressOption,
                                  MaybeBonusOption, MaybeCourseOption,
                                  MaybeModeOption, MaybePlayerOption,
                                  ModeOption, SteamProfileURLOption,
                                  TypeOption)
from kzkitty.cache import ttl_cache
from kzkitty.completions import Completions, get_completions
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import Mode, Player, Server, Type

_RECENT_PBS = 5
_WRS_TTL = 5 * 60
_PROFILE_TTL = 5 * 60

type _Context = Context[Any]

_logger = logging.getLogger('kzkitty.bot._commands')

class _PlayerNotFound(Exception):
    pass

async def _get_player(ctx: _Context, player_user: User | None=None
                      ) -> Player:
    """Look up a registered player.

    If the user isn't registered, this raises an error for the error handler
    to present a friendly error message.
    """
    try:
        return await Player.get(user_id=(player_user or ctx.user).id)
    except DoesNotExist:
        raise _PlayerNotFound

async def _resolve_player(ctx: _Context, player_user: User | None,
                          mode_name: str | None
                          ) -> tuple[Player, User, Mode]:
    """Look up a registered player (the caller if none was chosen), their
    Discord user, and the chosen game mode or else the player's default"""
    player = await _get_player(ctx, player_user)
    mode = player.mode if mode_name is None else Mode(mode_name)
    return player, player_user or ctx.user, mode

async def _get_chosen_map(mode: Mode, is_explicit_mode: bool, map_name: str,
                          course: str | None, bonus: int | None
                          ) -> tuple[API, APIMap]:
    """Look up a command's map, in a suggestion's game unless a mode was
    chosen"""
    name, game = parse_map_key(map_name)
    if is_explicit_mode:
        return await get_map(mode, name, course, bonus, fallback=False,
                             impossible_fallback=False)
    if game is not None:
        mode = mode_in_game(mode, game)
    return await get_map(mode, name, course, bonus, fallback=game is None)

async def _handle_error(ctx: _Context, exc: Exception) -> None:
    """Turn certain exceptions into friendly error messages"""
    if isinstance(exc, _PlayerNotFound):
        await ctx.respond('Not registered', flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, AdminError):
        await ctx.respond(str(exc), flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, UnderCooldownError):
        await ctx.respond('Too many commands, try again in '
                          f'{ceil(exc.retry_after)}s',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, APIMapAmbiguousError):
        if len(exc.db_maps) > 10:
            await ctx.respond('More than 10 maps found',
                              flags=MessageFlag.EPHEMERAL)
        else:
            map_names = sorted(m.name for m in exc.db_maps)
            await ctx.respond(f"Multiple maps found: {', '.join(map_names)}",
                              flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, APIMapError):
        await ctx.respond(str(exc), flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, InvalidAddressError):
        await ctx.respond('Invalid address', flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, QueryTimeoutError):
        await ctx.respond('Server query timed out',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, QueryA2SError):
        _logger.error('a2s query failed during /%s', ctx.command.name,
                      exc_info=exc)
        await ctx.respond('Server query failed', flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, SteamProfileNotFound):
        await ctx.respond('Steam profile not found',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, SteamValueError):
        await ctx.respond('Invalid Steam profile URL',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, SteamError):
        _logger.error('Steam error during /%s', ctx.command.name,
                      exc_info=exc)
        await ctx.respond("Couldn't access Steam API",
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, APIError):
        _logger.error('API error during /%s', ctx.command.name, exc_info=exc)
        await ctx.respond("Couldn't access global API",
                          flags=MessageFlag.EPHEMERAL)
        return
    raise exc

@slash_command('register', 'Register account',
               autodefer=AutodeferMode.EPHEMERAL)
async def _slash_register(ctx: _Context, profile: SteamProfileURLOption,
                          mode_name: ModeOption) -> None:
    """Register the user with a given Steam profile and game mode"""
    steam = get_steam()
    steamid64 = await steam.steamid64_for_profile(profile)
    defaults: dict[str, int | Mode] = {'steamid64': steamid64}
    defaults['mode'] = Mode(mode_name)
    await Player.update_or_create( # pyright: ignore[reportUnknownMemberType]
                                  user_id=ctx.user.id,
                                  defaults=defaults)
    await ctx.respond('Registered', flags=MessageFlag.EPHEMERAL)

@slash_command('unregister', 'Delete account settings')
async def _slash_unregister(ctx: _Context) -> None:
    """Unregister the user"""
    player = await _get_player(ctx)
    await player.delete()
    await ctx.respond('Unregistered', flags=MessageFlag.EPHEMERAL)

@slash_command('mode', 'Show or set default game mode')
async def _slash_mode(ctx: _Context, mode_name: MaybeModeOption=None) -> None:
    """Set the user's default game mode"""
    player = await _get_player(ctx)
    if mode_name is None:
        await ctx.respond(f'Mode set to {player.mode}',
                          flags=MessageFlag.EPHEMERAL)
        return
    player.mode = Mode(mode_name)
    await player.save()
    await ctx.respond(f'Mode set to {mode_name}',
                      flags=MessageFlag.EPHEMERAL)

@slash_command('pb', 'Show personal best times', autodefer=True)
async def _slash_pb(ctx: _Context, map_name: MapOption,
                    type_name: TypeOption=Type.ANY,
                    mode_name: MaybeModeOption=None,
                    course: MaybeCourseOption=None,
                    bonus: MaybeBonusOption=None,
                    player_user: MaybePlayerOption=None) -> None:
    """Look up a personal best time"""
    player, user, mode = await _resolve_player(ctx, player_user, mode_name)
    api, api_map = await _get_chosen_map(mode, mode_name is not None, map_name,
                                         course, bonus)
    pb = await api.get_pb(player.steamid64, api_map, Type(type_name))
    if not pb:
        await ctx.respond('No times found', flags=MessageFlag.EPHEMERAL)
        return
    component = await pb_component(pb, player, user)
    await ctx.respond(component=component)

@slash_command('latest', 'Show most recent personal best', autodefer=True)
async def _slash_latest(ctx: _Context, type_name: TypeOption=Type.ANY,
                        mode_name: MaybeModeOption=None,
                        player_user: MaybePlayerOption=None) -> None:
    """Look up the user's latest personal best for a given game mode"""
    player, user, mode = await _resolve_player(ctx, player_user, mode_name)
    api = api_for_mode(mode)
    pb = await api.get_latest(player.steamid64, mode, Type(type_name))
    if not pb:
        await ctx.respond('No times found', flags=MessageFlag.EPHEMERAL)
        return

    component = await pb_component(pb, player, user)
    await ctx.respond(component=component)

@slash_command('recent', 'Show most recent personal bests', autodefer=True)
async def _slash_recent(ctx: _Context, type_name: TypeOption=Type.ANY,
                        mode_name: MaybeModeOption=None,
                        player_user: MaybePlayerOption=None) -> None:
    """Look up the user's most recent personal bests for a given game mode"""
    player, user, mode = await _resolve_player(ctx, player_user, mode_name)
    tp_type = Type(type_name)
    pbs = await api_for_mode(mode).get_recent(player.steamid64, mode,
                                              _RECENT_PBS, tp_type)
    if not pbs:
        await ctx.respond('No times found', flags=MessageFlag.EPHEMERAL)
        return
    await ctx.respond(component=recent_component(pbs, tp_type, user))

@ttl_cache(_WRS_TTL)
async def _get_wrs(api: API, api_map: APIMap) -> list[Record]:
    return await api.get_wrs(api_map)

@slash_command('map', 'Show map info and world record times', autodefer=True)
async def _slash_map(ctx: _Context, map_name: MapOption,
                     mode_name: MaybeModeOption=None,
                     course: MaybeCourseOption=None,
                     bonus: MaybeBonusOption=None) -> None:
    """Look up map info"""
    if mode_name is not None:
        mode = Mode(mode_name)
    else:
        try:
            player = await _get_player(ctx)
        except _PlayerNotFound:
            mode = Mode.KZT
        else:
            mode = player.mode

    api, api_map = await _get_chosen_map(mode, mode_name is not None, map_name,
                                         course, bonus)
    try:
        wrs = await _get_wrs(api, api_map)
    except APIHTTPError:
        _logger.exception('API HTTP error during map WR lookup')
        wrs = None
    component = map_component(api_map, wrs)
    await ctx.respond(component=component)

@slash_command('mapper', 'Show the maps someone made', autodefer=True)
async def _slash_mapper(ctx: _Context, name: MapperOption) -> None:
    """Look up a mapper's maps in both games"""
    mappers = await find_mappers(name)
    if not mappers:
        await ctx.respond('Mapper not found', flags=MessageFlag.EPHEMERAL)
        return
    elif len(mappers) > 10:
        await ctx.respond('More than 10 mappers found',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif len(mappers) > 1:
        found = ', '.join(escape(mapper_names(m)[0]) for m in mappers)
        await ctx.respond('Multiple mappers found, choose one from the '
                          f'suggestions: {found}',
                          flags=MessageFlag.EPHEMERAL)
        return
    names = mapper_names(mappers[0])
    mapper = APIMapper(names[0], mappers[0][0].steamid64)
    csgo_maps = await api_for_mode(Mode.KZT).get_maps_by(mapper, Mode.KZT)
    cs2_maps = await api_for_mode(Mode.CKZ).get_maps_by(mapper, Mode.CKZ)
    await ctx.respond(component=await mapper_component(
        mapper, names[1:], csgo_maps, cs2_maps))

@ttl_cache(_PROFILE_TTL)
async def _get_profile(api: API, steamid64: int, mode: Mode
                       ) -> tuple[Profile, list[Completions]]:
    return await asyncio.gather(api.get_profile(steamid64, mode),
                                get_completions(api, steamid64, mode))

@slash_command('profile', 'Show rank, points, and completions',
               autodefer=True)
async def _slash_profile(ctx: _Context, mode_name: MaybeModeOption=None,
                         player_user: MaybePlayerOption=None) -> None:
    """Look up the user's profile information"""
    player, user, mode = await _resolve_player(ctx, player_user, mode_name)
    api = api_for_mode(mode)
    try:
        profile, completions = await _get_profile(api, player.steamid64, mode)
    except APIError:
        _logger.exception('API error during completions lookup')
        profile = await api.get_profile(player.steamid64, mode)
        completions = list[Completions]()
    component = await profile_component(api, profile, completions,
                                        player, user)
    await ctx.respond(component=component)

@with_hook(user_limiter(period=30, limit=5))
@slash_command('server', "Show server's current map and players",
               autodefer=True)
async def _slash_server(ctx: _Context, address: MaybeAddressOption=None
                        ) -> None:
    """Look up a server's curent map and players"""
    if address is None:
        db_server = (await Server.filter(server_id=ctx.guild_id,
                                         is_default=True)
                                 .order_by('id')
                                 .first())
        if db_server is None:
            await ctx.respond('No default server',
                              flags=MessageFlag.EPHEMERAL)
            return
        address = db_server.address
        location: str | None = db_server.location
        preferred_mode: Mode | None = db_server.preferred_mode
    else:
        db_server = (await Server.filter(server_id=ctx.guild_id,
                                         address=address)
                                 .first())
        if db_server is not None:
            location = db_server.location
            preferred_mode = db_server.preferred_mode
        else:
            location = preferred_mode = None

    host, port = parse_address(address)
    server = await get_a2s().query_server(host, port)
    api, api_map = await get_server_map(server, preferred_mode)
    api_up = await api_is_up(api) if api is not None else None
    api_connected = None
    if db_server is not None and db_server.cs2_server_id is not None:
        api_connected = is_connected(db_server, await get_cs2_connections())
    elif api is not None:
        try:
            api_server = await find_api_server(api, server.host, server.ip,
                                               server.port)
        except APIError:
            _logger.exception('API error during server lookup')
        else:
            if api_server is not None:
                api_connected = api_server.connected
    # The sidecar accepts servers saved for any Discord server.
    linked_server = (db_server
                     or await Server.filter(address=address).first())
    ip_link = None
    if linked_server is not None:
        # The sidecar needs a saved query to know which game to launch.
        await (Server.filter(address=address)
                     .update(last_query=server.to_dict()))
        ip_link = get_ip_link(linked_server, server)
    component = await server_component(server, api, api_map,
                                       location=location, show_time=False,
                                       api_up=api_up,
                                       api_connected=api_connected,
                                       ip_link=ip_link)
    if needs_connect_hint(server, ip_link):
        component.add_component(connect_hint_component())
    await ctx.respond(component=component)

def register(client: Client[Any]) -> None:
    """Add the commands, their rate limit, and error handler to a client"""
    client.set_error_handler(_handle_error)
    client.add_hook(user_limiter(period=30, limit=10))
    client.include(_slash_register)
    client.include(_slash_unregister)
    client.include(_slash_mode)
    client.include(_slash_pb)
    client.include(_slash_latest)
    client.include(_slash_recent)
    client.include(_slash_map)
    client.include(_slash_mapper)
    client.include(_slash_profile)
    client.include(_slash_server)
    register_admin(client)
