"""Slash command options and their autocompletion"""

import logging
from typing import Annotated, Any

from arc import (AutocompleteData, BoolParams, ChannelParams, IntParams,
                 MentionableParams, StrParams, UserParams)
from arc.abc.client import Client
from hikari import Role, TextableGuildChannel, User

from kzkitty.api.kz import APIError, api_for_mode
from kzkitty.bot._components import short_tiers
from kzkitty.bot._lookup import (count_maps, get_map, get_mappers, map_game,
                                 map_key, mapper_key, mapper_names,
                                 mode_in_game, parse_map_key)
from kzkitty.models import Course, Game, Map, Mode, Player, Server, Type

type _Client = Client[Any]

_logger = logging.getLogger('kzkitty.bot._options')

def _other_options(data: AutocompleteData[_Client, str]) -> dict[str, object]:
    """Get the values of the other options given so far, by name"""
    return {o.name: o.value for o in data.options if not o.is_focused}

def _chosen_mode(data: AutocompleteData[_Client, str]) -> Mode | None:
    mode = str(_other_options(data).get('mode'))
    return Mode(mode) if mode in Mode else None

def _chosen_game(data: AutocompleteData[_Client, str]) -> Game | None:
    """Get the only game that works with the other options given so far"""
    mode = _chosen_mode(data)
    if mode is not None:
        return api_for_mode(mode).game
    options = _other_options(data)
    if options.get('course'):
        return Game.CS2
    if options.get('bonus'):
        return Game.CSGO
    return None

async def _default_mode(data: AutocompleteData[_Client, str]) -> Mode:
    """Get the default mode of the player a command looks up"""
    user_id = str(_other_options(data).get('player', data.interaction.user.id))
    if not user_id.isdecimal():
        return Mode.KZT
    player = await Player.get_or_none(user_id=int(user_id))
    return Mode.KZT if player is None else player.mode

async def _map_label(db_map: Map, course: str | None, mode: Mode,
                     impossible_fallback: bool) -> str:
    """Describe a map or its course with the tiers a command would show, and
    their mode if it isn't the player's"""
    game_mode = shown_mode = mode_in_game(mode, map_game(db_map))
    tiers = None
    try:
        _, api_map = await get_map(game_mode, db_map.name, course,
                                   fallback=False,
                                   impossible_fallback=impossible_fallback,
                                   search=False)
    except APIError:
        _logger.exception('API error during map autocompletion')
    else:
        shown_mode = api_map.mode
        tiers = short_tiers(api_map)
    details: list[str] = []
    # Courses are only in CS2, so the other game's players don't need the mode.
    if shown_mode != (mode if course is None else game_mode):
        details.append({Mode.VNL: 'CSGO VNL', Mode.VNL2: 'CS2 VNL'}
                       .get(shown_mode, shown_mode))
    if tiers is not None:
        details.append(tiers)
    name = course or db_map.name
    return f'{name} ({' '.join(details)})' if details else name

async def _autocomplete_map(data: AutocompleteData[_Client, str]
                            ) -> dict[str, str]:
    """Autocomplete map names for slash commands"""
    # The text of a suggestion that was already picked has more than a name.
    name = (data.focused_value or '').lower().partition(' ')[0]
    maps = Map.filter(name__icontains=name)
    game = _chosen_game(data)
    if game is not None:
        maps = maps.filter(is_cs2=game == Game.CS2)
    chosen_mode = _chosen_mode(data)
    mode = chosen_mode or await _default_mode(data)
    own_game_first = ('-is_cs2' if api_for_mode(mode).game == Game.CS2
                      else 'is_cs2')
    if 'kz_'.startswith(name) or 'bkz_'.startswith(name):
        # Too many maps match to find one by name, so show the newest.
        maps = maps.order_by(own_game_first, '-map_id')
    else:
        maps = maps.order_by('name', own_game_first)
    return {await _map_label(db_map, None, mode, chosen_mode is None):
            map_key(db_map) for db_map in await maps.limit(25)}

async def _autocomplete_course(data: AutocompleteData[_Client, str]
                               ) -> dict[str, str]:
    """Autocomplete CS2 course names for slash commands"""
    map_name, game = parse_map_key(str(_other_options(data).get('map', '')))
    if Game.CSGO in {game, _chosen_game(data)}:
        return {}
    # This might be better as a foreign key at some point, but this works for
    # now.
    db_map = await Map.get_or_none(name=map_name.lower(), is_cs2=True)
    if db_map is None:
        return {}
    chosen_mode = _chosen_mode(data)
    mode = chosen_mode or await _default_mode(data)
    labels = {await _map_label(db_map, c.name, mode,
                               chosen_mode is None): c.name
              for c in await Course.filter(map_id=db_map.map_id)
                                   .order_by('name')}
    # Not filtered in the query, since SQLite only ignores the case of ASCII.
    search = (data.focused_value or '').casefold()
    return dict([(label, name) for label, name in labels.items()
                 if search in name.casefold()
                 or label.casefold().startswith(search)][:25])

async def _autocomplete_mapper(data: AutocompleteData[_Client, str]
                               ) -> dict[str, str]:
    """Autocomplete mapper names for slash commands"""
    search = (data.focused_value or '').casefold()
    choices: dict[str, str] = {}
    for courses in await get_mappers():
        name = next((name for name in mapper_names(courses)
                     if search in name.casefold()), None)
        if name is None:
            continue
        key = mapper_key(courses)
        count = count_maps(courses)
        info = f'{count} {'map' if count == 1 else 'maps'}'
        label = f'{name[:70]} ({info})'
        # Someone else can have the same name and number of maps.
        if label in choices:
            label = f'{name[:70]} ({info}, {key})'
        choices[label] = key
        if len(choices) == 25:
            break
    return choices

async def _autocomplete_address(data: AutocompleteData[_Client, str]
                                ) -> dict[str, str]:
    """Autocomplete server addresses for slash commands"""
    search = (data.focused_value or '').casefold()
    servers = (await Server.filter(server_id=data.guild_id)
                           .order_by('-is_default', 'address'))
    choices: dict[str, str] = {}
    for server in servers:
        info = f'{server.address}{', default' if server.is_default else ''}'
        choices[f'{server.name[:60]} ({info})'[:100]] = server.address
    return {label: address for label, address in choices.items()
            if search in label.casefold()}

type SteamProfileURLOption = Annotated[str, StrParams('Steam profile URL')]
type MapOption = Annotated[str,
                            StrParams('Map name', name='map',
                                      autocomplete_with=_autocomplete_map)]
type MapperOption = Annotated[
    str,
    StrParams('Mapper name', name='name', max_length=100,
              autocomplete_with=_autocomplete_mapper)
]
type ModeOption = Annotated[str,
                             StrParams('Game mode', name='mode',
                                       choices=[Mode.CKZ, Mode.KZT, Mode.SKZ,
                                                Mode.VNL2, Mode.VNL])]
type MaybeModeOption = Annotated[str | None,
                                  StrParams('Game mode', name='mode',
                                            choices=[Mode.CKZ, Mode.KZT,
                                                     Mode.SKZ, Mode.VNL2,
                                                     Mode.VNL])]
type MaybePlayerOption = Annotated[User | None,
                                    UserParams('Player', name='player')]
type TypeOption = Annotated[str,
                             StrParams('Pro or teleport run', name='type',
                                       choices=[Type.PRO, Type.TP, Type.ANY])]
type MaybeCourseOption = Annotated[
    str | None,
    StrParams('Course', autocomplete_with=_autocomplete_course)
]
type MaybeBonusOption = Annotated[int | None, IntParams('Bonus', min=1)]
type MaybeAddressOption = Annotated[
    str | None,
    StrParams('Address', name='address',
              autocomplete_with=_autocomplete_address)
]
type AddressOption = Annotated[str,
                                StrParams('Address', name='address',
                                          max_length=255)]
type SavedAddressOption = Annotated[
    str,
    StrParams('Address', name='address',
              autocomplete_with=_autocomplete_address)
]
type MaybeNameOption = Annotated[
    str | None,
    StrParams('Name to show when the server is down', name='name',
              max_length=100)
]
type MaybeLocationOption = Annotated[str | None,
                                      StrParams('Location', name='location',
                                                max_length=100)]
type MaybeDefaultOption = Annotated[
    bool | None,
    BoolParams('Show this server when /server has no address',
               name='default')
]
type StatusChannelOption = Annotated[
    TextableGuildChannel,
    ChannelParams('Channel for the status message', name='channel')
]
type MaybeStatusChannelOption = Annotated[
    TextableGuildChannel | None,
    ChannelParams('Channel with the status message', name='channel')
]
type AlertChannelOption = Annotated[
    TextableGuildChannel,
    ChannelParams('Channel for alerts', name='channel')
]
type MaybePingOption = Annotated[
    Role | User | None,
    MentionableParams('User or role to ping in alerts', name='ping')
]
