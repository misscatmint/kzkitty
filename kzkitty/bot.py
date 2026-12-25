"""Bot object and command implementations"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Annotated, Any, TYPE_CHECKING, cast
if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

from arc import (AutocompleteData, AutodeferMode, Context, GatewayClient,
                 IntParams, MemberParams, RESTClient, StrParams,
                 slash_command)
from arc.abc.client import Client
from arc.utils import IntervalLoop
from hikari import (ForbiddenError, GatewayBot, Intents, Member, MessageFlag,
                    NotFoundError, RESTBot)
from tortoise.exceptions import DoesNotExist
from tortoise.expressions import Q
if TYPE_CHECKING:
    from hikari.api import ComponentBuilder

from kzkitty.api.a2s import (QueryA2SError, QueryAppID, QueryGame,
                             QueryInvalidAddressError, QueryServer,
                             QueryTimeoutError, close_a2s, get_a2s, init_a2s,
                             parse_address)
from kzkitty.api.kz import (API, APIError, APIHTTPError, APIMap,
                            APIMapError, APIMapNotFoundError,
                            APIMapAmbiguousError, api_for_game, api_for_mode,
                            close_api, init_api, refresh_map_db)
from kzkitty.api.steam import (SteamError, SteamProfileNotFound,
                               SteamValueError, close_steam, get_steam,
                               init_steam)
from kzkitty.components import (api_down_component, api_restored_component,
                                api_status_component,
                                connect_hint_component, map_component,
                                pb_component, profile_component,
                                server_component,
                                server_unavailable_component)
from kzkitty.models import (APIStatus, Course, Game, Map, Mode, Player,
                            QueryFailure, Server, ServerMessage, Type,
                            close_db, import_defaults, init_db)

type _Client = Client[Any]
type _Context = Context[Any]

_SERVER_MESSAGE_SLACK = 5
_SERVER_DOWN_FAILURES = 5

HEALTHCHECK_USER_AGENT = 'kzkitty-healthcheck'

_logger = logging.getLogger('kzkitty.bot')

_public_url: str | None = None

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
async def _refresh_map_db_loop() -> None:
    try:
        await refresh_map_db()
    except Exception:
        _logger.exception('Map database refresh failed')

def _setup(client: _Client, db_url: str, refresh_db_hours: int,
           refresh_server_mins: int, api_timeout: int, steam_timeout: int,
           a2s_timeout: int, public_url: str | None,
           alert_channel_id: int | None,
           alert_user_ids: Sequence[int]) -> None:
    """Register bot commands and hooks"""
    global _public_url
    _public_url = public_url
    if a2s_timeout + _SERVER_MESSAGE_SLACK >= refresh_server_mins * 60:
        raise ValueError(f'a2s_timeout ({a2s_timeout}s) plus '
                         f'{_SERVER_MESSAGE_SLACK}s server message slack '
                         'must be shorter than the refresh interval '
                         f'({refresh_server_mins}m)')

    client.set_error_handler(_handle_error)
    client.include(_slash_register)
    client.include(_slash_unregister)
    client.include(_slash_mode)
    client.include(_slash_pb)
    client.include(_slash_latest)
    client.include(_slash_map)
    client.include(_slash_profile)
    client.include(_slash_server)

    refresh_db_loop = IntervalLoop(_refresh_map_db_loop,
                                   hours=refresh_db_hours,
                                   run_on_start=True)
    refresh_servers_loop = IntervalLoop(_refresh_server_loop,
                                        minutes=refresh_server_mins,
                                        run_on_start=True)
    async def startup(client: _Client) -> None:
        init_api(timeout=api_timeout)
        init_a2s(timeout=a2s_timeout)
        init_steam(timeout=steam_timeout)
        await init_db(db_url)
        try:
            await import_defaults()
        except Exception:
            _logger.exception('Importing defaults failed')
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
    client = GatewayClient(bot)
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
    client = RESTClient(bot)
    _setup(client, db_url, refresh_db_hours, refresh_server_mins, api_timeout,
           steam_timeout, a2s_timeout, public_url, alert_channel_id,
           alert_user_ids)
    # The health check would otherwise be in the access log every 30 seconds.
    logging.getLogger('hikari.interaction_server').addFilter(
        lambda record: HEALTHCHECK_USER_AGENT not in record.getMessage())
    bot.run(host=host, port=port, check_for_updates=False)

async def _autocomplete_map(data: AutocompleteData[_Client, str]) -> list[str]:
    """Autocomplete map names for slash commands"""
    if not data.focused_value:
        return []
    name = data.focused_value.lower()
    if len(name) < 3 or name in {'kz_', 'bkz', 'bkz_'}:
        return []
    maps = (await Map.filter(name__icontains=name)
                     .order_by('name')
                     .distinct()
                     .limit(25)
                     .values('name'))
    return [m['name'] for m in maps]

async def _autocomplete_course(data: AutocompleteData[_Client, str]
                               ) -> list[str]:
    options = [o for o in data.options
               if o.name == 'map' and isinstance(o.value, str)]
    if not options:
        return []
    map_name = str(options[0].value).lower()
    if not map_name:
        return []
    # This might be better as a foreign key at some point, but this works for
    # now.
    db_map = await Map.get_or_none(name=map_name, is_cs2=True)
    if db_map is None:
        return []
    course_filter = Q(map_id=db_map.map_id)
    if data.focused_value:
        name = data.focused_value.lower()
        course_filter &= Q(name__icontains=name)
    courses = (await Course.filter(course_filter)
                           .order_by('name')
                           .distinct()
                           .limit(25)
                           .values('name'))
    return [c['name'] for c in courses]

async def _autocomplete_address(data: AutocompleteData[_Client, str]
                                ) -> list[str]:
    """Autocomplete server addresses for slash commands"""
    servers = (Server.filter(server_id=data.guild_id)
                     .order_by('-is_default', 'address')
                     .limit(25))
    if data.focused_value:
        address = data.focused_value.lower()
        servers = servers.filter(address__istartswith=address)
    return [s['address'] for s in await servers.values('address')]

type _SteamProfileURLOption = Annotated[str, StrParams('Steam profile URL')]
type _MapOption = Annotated[str,
                            StrParams('Map name', name='map',
                                      autocomplete_with=_autocomplete_map)]
type _ModeOption = Annotated[str,
                             StrParams('Game mode', name='mode',
                                       choices=[Mode.KZT, Mode.SKZ, Mode.VNL,
                                                Mode.CKZ, Mode.VNL2])]
type _MaybeModeOption = Annotated[str | None,
                                  StrParams('Game mode', name='mode',
                                            choices=[Mode.KZT, Mode.SKZ,
                                                     Mode.VNL, Mode.CKZ,
                                                     Mode.VNL2])]
type _MaybePlayerOption = Annotated[Member | None,
                                    MemberParams('Player', name='player')]
type _TypeOption = Annotated[str,
                             StrParams('Pro or teleport run', name='type',
                                       choices=[Type.PRO, Type.TP, Type.ANY])]
type _MaybeCourseOption = Annotated[
    str | None,
    StrParams('Course', autocomplete_with=_autocomplete_course)
]
type _MaybeBonusOption = Annotated[int | None, IntParams('Bonus', min=1)]
type _MaybeAddressOption = Annotated[
    str | None,
    StrParams('Address', name='address',
              autocomplete_with=_autocomplete_address)
]

class _PlayerNotFound(Exception):
    pass

async def _get_player(ctx: _Context, player_member: Member | None=None
                      ) -> Player:
    """Look up a registered player.

    If the user isn't registered, this raises an error for the error handler
    to present a friendly error message.
    """
    try:
        return await Player.get(user_id=(player_member or ctx.user).id,
                                server_id=ctx.guild_id)
    except DoesNotExist:
        raise _PlayerNotFound

async def _get_map(mode: Mode, map_name: str, course: str | None=None,
                   bonus: int | None=None, fallback: bool=True,
                   impossible_fallback: bool=True, search: bool=True
                   ) -> tuple[API, APIMap]:
    """Look up a map/course/bonus for a given mode.

    If the user hasn't explicitly chosen a specific mode, this will fall back
    to looking up the map for both CS:GO and CS2.
    """
    api = api_for_mode(mode)
    try:
        api_map = await api.get_map(map_name, mode, course, bonus,
                                    search=search)
    except (APIHTTPError, APIMapNotFoundError) as e:
        if not fallback:
            raise
        mode = {Mode.KZT: Mode.CKZ,
                Mode.SKZ: Mode.CKZ,
                Mode.VNL: Mode.VNL2,
                Mode.CKZ: Mode.KZT,
                Mode.VNL2: Mode.VNL}[mode]
        if isinstance(e, APIHTTPError):
            _logger.exception('API HTTP error during map lookup')
        api = api_for_mode(mode)
        api_map = await api.get_map(map_name, mode, course, bonus,
                                    search=search)

    # If a player asks for a map impossible for their default mode (and an
    # explicit mode isn't set), try to return the map in a more possible mode
    # so times can still be shown.
    #
    # Note that on CSGO impossible is None for bonuses as we can't easily get
    # map record filters for all bonuses from the API. Automatic fallback
    # therefore isn't possible in this case.
    if api_map.impossible and impossible_fallback:
        old_mode = mode
        if api_map.name.startswith('vnl_'):
            mode = Mode.VNL
        elif api_map.name.startswith('skz_'):
            mode = Mode.SKZ
        else:
            mode = {Mode.KZT: Mode.KZT,
                    Mode.SKZ: Mode.KZT,
                    Mode.VNL: Mode.KZT,
                    Mode.CKZ: Mode.VNL2,
                    Mode.VNL2: Mode.CKZ}[mode]
        if mode != old_mode:
            old_api = api
            old_api_map = api_map
            api = api_for_mode(mode)
            api_map = await api.get_map(map_name, mode, course, bonus,
                                        search=search)
            if api_map.impossible:
                # This is unlikely to be possible, but if falling back
                # produces another impossible map response, we return things
                # in the original mode to avoid confusion around tiers, etc.
                return old_api, old_api_map

    return api, api_map

async def _get_server_map(server: QueryServer, mode: Mode | None
                          ) -> tuple[API | None, APIMap | None]:
    api = api_map = None
    if mode is None:
        mode = ({QueryGame.CSGO: Mode.KZT, QueryGame.CS2: Mode.CKZ}
                .get(cast('QueryGame', server.game)))
    if mode is not None:
        try:
            with contextlib.suppress(APIMapNotFoundError):
                api, api_map = await _get_map(mode, server.map_name,
                                              fallback=False, search=False)
        except APIError:
            _logger.exception('API error during server query')
        if api is None:
            api = api_for_mode(mode)
    return api, api_map

async def _api_is_up(game: Game) -> bool:
    api = api_for_game(game)
    try:
        return await api.is_up()
    except Exception:
        _logger.exception('Checking the %s API failed', game)
        return False

async def _get_cs2_connections() -> dict[int, bool] | None:
    """Get whether each CS2 server is connected to the API, by server ID (or
    None if the API is unavailable)"""
    try:
        servers = await api_for_game(Game.CS2).get_servers()
    except Exception:
        _logger.exception('Getting CS2 API servers failed')
        return None
    return {s.id: s.connected for s in servers}

def _is_connected(db_server: Server, connections: dict[int, bool] | None
                  ) -> bool | None:
    """Check if a server is connected to the CS2 API (None if unknown)"""
    if db_server.cs2_server_id is None:
        return None
    if connections is None:
        return False
    return connections.get(db_server.cs2_server_id)

async def _handle_error(ctx: _Context, exc: Exception) -> None:
    """Turn certain exceptions into friendly error messages.

    SteamError and APIError will still get raised.
    """
    if isinstance(exc, _PlayerNotFound):
        await ctx.respond('Not registered', flags=MessageFlag.EPHEMERAL)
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
    elif isinstance(exc, SteamProfileNotFound):
        await ctx.respond('Steam profile not found',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, SteamValueError):
        await ctx.respond('Invalid Steam profile URL',
                          flags=MessageFlag.EPHEMERAL)
        return
    elif isinstance(exc, SteamError):
        await ctx.respond("Couldn't access Steam API",
                          flags=MessageFlag.EPHEMERAL)
    elif isinstance(exc, APIError):
        await ctx.respond("Couldn't access global API",
                          flags=MessageFlag.EPHEMERAL)
    raise exc

@slash_command('register', 'Register account',
               autodefer=AutodeferMode.EPHEMERAL)
async def _slash_register(ctx: _Context, profile: _SteamProfileURLOption,
                          mode_name: _ModeOption) -> None:
    """Register the user with a given Steam profile and game mode"""
    steam = get_steam()
    steamid64 = await steam.steamid64_for_profile(profile)
    defaults: dict[str, int | Mode] = {'steamid64': steamid64}
    defaults['mode'] = Mode(mode_name)
    await Player.update_or_create( # pyright: ignore[reportUnknownMemberType]
                                  user_id=ctx.user.id,
                                  server_id=ctx.guild_id,
                                  defaults=defaults)
    await ctx.respond('Registered', flags=MessageFlag.EPHEMERAL)

@slash_command('unregister', 'Delete account settings')
async def _slash_unregister(ctx: _Context) -> None:
    """Unregister the user"""
    player = await _get_player(ctx)
    await player.delete()
    await ctx.respond('Unregistered', flags=MessageFlag.EPHEMERAL)

@slash_command('mode', 'Show or set default game mode')
async def _slash_mode(ctx: _Context, mode_name: _MaybeModeOption=None) -> None:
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
async def _slash_pb(ctx: _Context, map_name: _MapOption,
                    type_name: _TypeOption=Type.ANY,
                    mode_name: _MaybeModeOption=None,
                    course: _MaybeCourseOption=None,
                    bonus: _MaybeBonusOption=None,
                    player_member: _MaybePlayerOption=None) -> None:
    """Look up a personal best time"""
    player = await _get_player(ctx, player_member)
    mode = player.mode if mode_name is None else Mode(mode_name)
    fallback = impossible_fallback = mode_name is None
    api, api_map = await _get_map(mode, map_name, course, bonus,
                                  fallback=fallback,
                                  impossible_fallback=impossible_fallback)
    pb = await api.get_pb(player.steamid64, api_map, Type(type_name))
    if not pb:
        await ctx.respond('No times found', flags=MessageFlag.EPHEMERAL)
        return
    component = await pb_component(pb, player, ctx.user)
    await ctx.respond(component=component)

@slash_command('latest', 'Show most recent personal best', autodefer=True)
async def _slash_latest(ctx: _Context, type_name: _TypeOption=Type.ANY,
                        mode_name: _MaybeModeOption=None,
                        player_member: _MaybePlayerOption=None) -> None:
    """Look up the user's latest personal best for a given game mode"""
    player = await _get_player(ctx, player_member)
    mode = player.mode if mode_name is None else Mode(mode_name)
    api = api_for_mode(mode)
    pb = await api.get_latest(player.steamid64, mode, Type(type_name))
    if not pb:
        await ctx.respond('No times found', flags=MessageFlag.EPHEMERAL)
        return

    component = await pb_component(pb, player, ctx.user)
    await ctx.respond(component=component)

@slash_command('map', 'Show map info and world record times', autodefer=True)
async def _slash_map(ctx: _Context, map_name: _MapOption,
                     mode_name: _MaybeModeOption=None,
                     course: _MaybeCourseOption=None,
                     bonus: _MaybeBonusOption=None) -> None:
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

    fallback = impossible_fallback = mode_name is None
    api, api_map = await _get_map(mode, map_name, course, bonus,
                                  fallback=fallback,
                                  impossible_fallback=impossible_fallback)
    try:
        wrs = await api.get_wrs(api_map)
    except APIHTTPError:
        _logger.exception('API HTTP error during map WR lookup')
        wrs = None
    component = map_component(api_map, wrs)
    await ctx.respond(component=component)

@slash_command('profile', 'Show rank, point total, and point average',
               autodefer=True)
async def _slash_profile(ctx: _Context, mode_name: _MaybeModeOption=None,
                         player_member: _MaybePlayerOption=None) -> None:
    """Look up the user's profile information"""
    player = await _get_player(ctx, player_member)
    mode = player.mode if mode_name is None else Mode(mode_name)
    api = api_for_mode(mode)
    profile = await api.get_profile(player.steamid64, mode)
    component = await profile_component(profile, player, ctx.user)
    await ctx.respond(component=component)

@slash_command('server', "Show server's current map and players",
               autodefer=True)
async def _slash_server(ctx: _Context, address: _MaybeAddressOption=None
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

    a2s = get_a2s()
    try:
        host, port = parse_address(address)
        server = await a2s.query_server(host, port)
    except QueryA2SError:
        _logger.exception('a2s query failed for %s', address)
        await ctx.respond('Server query failed', flags=MessageFlag.EPHEMERAL)
        return
    except QueryTimeoutError:
        await ctx.respond('Server query timed out',
                          flags=MessageFlag.EPHEMERAL)
        return
    except QueryInvalidAddressError:
        await ctx.respond('Invalid address', flags=MessageFlag.EPHEMERAL)
        return

    api, api_map = await _get_server_map(server, preferred_mode)
    api_up = await _api_is_up(api.game) if api is not None else None
    api_connected = None
    if db_server is not None and db_server.cs2_server_id is not None:
        api_connected = _is_connected(db_server, await _get_cs2_connections())
    elif api is not None:
        try:
            api_server = await api.get_server(server.host, server.ip,
                                              server.port)
        except APIError:
            _logger.exception('API error during server lookup')
        else:
            if api_server is not None:
                api_connected = api_server.connected
    ip_link = (_ip_link(db_server, server) if db_server is not None
               else None)
    component = await server_component(server, api, api_map,
                                       location=location, show_time=False,
                                       api_up=api_up,
                                       api_connected=api_connected,
                                       ip_link=ip_link)
    if _needs_connect_hint(server, ip_link):
        component.add_component(connect_hint_component())
    await ctx.respond(component=component)

async def _update_server_message(client: _Client, db_message: ServerMessage,
                                 components: Sequence[ComponentBuilder]
                                 ) -> None:
    """Create/update a status message"""
    message = None
    if db_message.message_id is not None:
        try:
            message = await client.rest.fetch_message(db_message.channel_id,
                                                      db_message.message_id)
        except ForbiddenError:
            _logger.info('server message %s in channel %s forbidden',
                         db_message.message_id, db_message.channel_id)
            return
        except NotFoundError:
            _logger.info('server message %s in channel %s not found',
                         db_message.message_id, db_message.channel_id)

    if message is None:
        try:
            message = await client.rest.create_message(
                channel=db_message.channel_id, components=components)
        except ForbiddenError:
            _logger.info('creating server message in channel %s forbidden',
                         db_message.channel_id)
            return
        except NotFoundError:
            _logger.info('server message channel %s not found',
                         db_message.channel_id)
            return
        db_message.message_id = int(message.id)
        await db_message.save(update_fields=['message_id'])
    else:
        try:
            await message.edit(components=components)
        except ForbiddenError:
            _logger.info('editing server message %s in channel %s forbidden',
                         message.id, db_message.channel_id)
        except NotFoundError:
            _logger.info('server message %s channel %s not found',
                         message.id, db_message.channel_id)

async def _query_server(db_server: Server) -> None:
    """Query a server and save its result, or why the query failed"""
    a2s = get_a2s()
    try:
        host, port = parse_address(db_server.address)
        server = await a2s.query_server(host, port)
    except QueryInvalidAddressError:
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

def _ip_link(db_server: Server, server: QueryServer) -> str | None:
    """Link to the sidecar's redirect for joining the server, if possible"""
    if _public_url is None or server.connect_url() is None:
        return None
    return f'{_public_url}/connect/{db_server.address}'

def _needs_connect_hint(server: QueryServer, ip_link: str | None) -> bool:
    # Steam drops the connect command if it has to start standalone CS:GO.
    return ip_link is not None and server.app_id == QueryAppID.CSGO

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
        api, api_map = await _get_server_map(server, db_server.preferred_mode)
        ip_link = _ip_link(db_server, server)
        api_connected = _is_connected(db_server, connections)
        component = await server_component(server, api, api_map,
                                           location=db_server.location,
                                           truncate=True,
                                           api_connected=api_connected,
                                           ip_link=ip_link)
        return component, _needs_connect_hint(server, ip_link)
    except Exception:
        # Anything raised here would stop the other servers' updates too.
        _logger.exception('Rendering %s failed', db_server.address)
        return (server_unavailable_component(db_server, QueryFailure.FAILED),
                False)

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

    results = await asyncio.gather(*(_server_status_component(s, connections)
                                     for s in db_servers))
    api_statuses = {s.game: s.is_up for s in await APIStatus.all()}
    components = [component for component, _ in results]
    components.append(api_status_component([(g, api_statuses[g])
                                            for g in Game
                                            if g in api_statuses]))
    if any(needs_hint for _, needs_hint in results):
        components.append(connect_hint_component())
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
        connected = _is_connected(db_server, connections)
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
        asyncio.gather(*(_api_is_up(g) for g in games)),
        _get_cs2_connections())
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
    spread = interval - (timeout + _SERVER_MESSAGE_SLACK)
    step = spread / max(len(db_messages), 1)
    for i, db_message in enumerate(db_messages):
        delay = i * step
        _create_task(_refresh_server_message(client, db_message, connections,
                                             delay),
                     name=f'refresh server message {db_message.channel_id}')

    if alert_channel_id is not None:
        await _send_api_alerts(client, alert_channel_id, alert_user_ids,
                               db_servers, connections)

async def _refresh_server_loop(client: _Client, interval: float,
                               alert_channel_id: int | None,
                               alert_user_ids: Sequence[int]) -> None:
    """Wrapper to avoid hikari-arc's 4 failure limit in IntervalLoop"""
    try:
        await _refresh_servers(client, interval, alert_channel_id,
                               alert_user_ids)
    except Exception:
        _logger.exception('Refreshing servers failed')
