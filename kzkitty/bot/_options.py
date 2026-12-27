"""Slash command options and their autocompletion"""

from typing import Annotated, Any

from arc import (AutocompleteData, BoolParams, ChannelParams, IntParams,
                 MentionableParams, StrParams, UserParams)
from arc.abc.client import Client
from hikari import Role, TextableGuildChannel, User

from kzkitty.bot._lookup import (count_maps, get_mappers, mapper_key,
                                 mapper_names)
from kzkitty.models import Course, Game, Map, Mode, Server, Type

type _Client = Client[Any]

def _chosen_game(data: AutocompleteData[_Client, str]) -> Game | None:
    """Get the only game that works with the other options given so far"""
    options = {o.name: o.value for o in data.options if not o.is_focused}
    mode = options.get('mode')
    if mode in {Mode.CKZ, Mode.VNL2}:
        return Game.CS2
    if mode in {Mode.KZT, Mode.SKZ, Mode.VNL}:
        return Game.CSGO
    if options.get('course'):
        return Game.CS2
    if options.get('bonus'):
        return Game.CSGO
    return None

async def _autocomplete_map(data: AutocompleteData[_Client, str]) -> list[str]:
    """Autocomplete map names for slash commands"""
    if not data.focused_value:
        return []
    name = data.focused_value.lower()
    if len(name) < 3 or name in {'kz_', 'bkz', 'bkz_'}:
        return []
    maps = Map.filter(name__icontains=name)
    game = _chosen_game(data)
    if game is not None:
        maps = maps.filter(is_cs2=game == Game.CS2)
    names = (await maps.order_by('name')
                       .distinct()
                       .limit(25)
                       .values('name'))
    return [m['name'] for m in names]

async def _autocomplete_course(data: AutocompleteData[_Client, str]
                               ) -> list[str]:
    """Autocomplete CS2 course names for slash commands"""
    if _chosen_game(data) == Game.CSGO:
        return []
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
    search = (data.focused_value or '').casefold()
    # Not filtered in the query, since SQLite only ignores the case of ASCII.
    courses = (await Course.filter(map_id=db_map.map_id)
                           .order_by('name')
                           .distinct()
                           .values('name'))
    return [c['name'] for c in courses if search in c['name'].casefold()][:25]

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
    choices = {f'{s.name[:70]} ({s.address})'[:100]: s.address
               for s in servers}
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
