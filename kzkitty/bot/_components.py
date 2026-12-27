import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TYPE_CHECKING, override
if TYPE_CHECKING:
    from collections.abc import MutableMapping, Sequence
    from datetime import timedelta

from hikari import UNDEFINED, Color, UndefinedOr, User
if TYPE_CHECKING:
    from hikari.files import AsyncReader, Resource
from hikari.impl import (ContainerComponentBuilder,
                         MediaGalleryComponentBuilder,
                         SectionComponentBuilder, TextDisplayComponentBuilder,
                         ThumbnailComponentBuilder)

from kzkitty.api.a2s import QueryAppID, QueryGame
from kzkitty.api.kz import (API, APIError, APIMap, APIMapper, Profile, Rank,
                            Record)
from kzkitty.api.steam import SteamError, get_steam
from kzkitty.bot._markdown import escape, link
from kzkitty.cache import ttl_cache
from kzkitty.dns import InvalidAddressError, parse_address
from kzkitty.models import Game, Mode, QueryFailure, Type
if TYPE_CHECKING:
    from kzkitty.api.a2s import QueryServer
    from kzkitty.completions import Completions
    from kzkitty.models import AlertSettings, Player, Server

_STATUS_MAX_PLAYERS = 8
_STATUS_MAX_PLAYER_NAME = 20
_BAR_LENGTH = 10
_MAX_MAPPER_IMAGES = 6
_THUMBNAIL_TTL = 60 * 60
_MAX_TEXT = 4000  # Discord's limit for all of a message's text

_logger = logging.getLogger('kzkitty.bot._components')

class _Container(ContainerComponentBuilder):
    """A container that only links to its images.

    hikari's REST bot server would otherwise download and upload them itself,
    and fail to reply if one is missing.
    """

    @override
    def build(self) -> tuple[MutableMapping[str, Any],
                             Sequence[Resource[AsyncReader]]]:
        payload, _ = super().build()
        return payload, ()

async def _avatar_url(steamid64: int) -> str | None:
    steam = get_steam()
    try:
        steam_profile = await steam.profile_for_steamid64(steamid64)
    except SteamError:
        _logger.exception("Couldn't get player avatar")
        return None
    return steam_profile.avatar_url

def _avatar_container(avatar_url: str | None,
                      accent_color: UndefinedOr[Color], *texts: str
                      ) -> ContainerComponentBuilder:
    """Show an avatar next to up to 3 texts"""
    container = _Container(accent_color=accent_color)
    if avatar_url is not None:
        thumbnail = ThumbnailComponentBuilder(media=avatar_url)
        section = SectionComponentBuilder(accessory=thumbnail)
        for text in texts:
            section.add_text_display(text)
        container.add_component(section)
    else:
        for text in texts:
            container.add_text_display(text)
    return container

def _formattime(td: timedelta, microseconds: bool=True,
                force_minutes: bool=False) -> str:
    secs, ms = divmod((td.days * 86400 + td.seconds) * 1000
                      + (td.microseconds + 500) // 1000, 1000)
    days, secs = divmod(secs, 86400)
    mm, ss = divmod(secs, 60)
    hh, mm = divmod(mm, 60)
    if hh:
        s = f'{hh:d}:{mm:02d}:{ss:02d}'
    elif mm or force_minutes:
        s = f'{mm:d}:{ss:02d}'
    else:
        s = f'{ss:d}'
    if days:
        def plural(n: int) -> str:
            return 's' if abs(n) != 1 else ''
        d = f'{days:d} day{plural(days)}'
        if not hh and not mm:
            s = f'{d}, {s} second{plural(ss)}' if ss else d
        else:
            s = f'{d}, {s}'
    if ms and microseconds:
        s = f'{s}.{ms:03d}'.rstrip('0')
    return s

def _map_color(api_map: APIMap) -> int:
    if api_map.bonus is not None:
        return 0xcccccc
    elif api_map.max_tier == 7:
        return {1: 0x049c49, 2: 0x007053, 3: 0xf39c12, 4: 0xfd7e14,
                5: 0xe74c3c, 6: 0xc52412, 7: 0xd22ce5}.get(api_map.tier or 0,
                                                           0xcccccc)
    else:
        return {1: 0x049c49, 2: 0x007053, 3: 0xb6b007, 4: 0xf39c12,
                5: 0xfd7e14, 6: 0xe74c3c, 7: 0xc52412, 8: 0xd22ce5,
                9: 0x555555, 10: 0x000000}.get(api_map.tier or 0, 0xcccccc)

def short_tiers(api_map: APIMap) -> str | None:
    """Show a map's TP and PRO tiers, or just one if they're the same"""
    if (api_map.tier is not None and api_map.pro_tier is not None and
        api_map.tier != api_map.pro_tier):
        return f'T{api_map.tier}/T{api_map.pro_tier}'
    elif api_map.tier is not None:
        return f'T{api_map.tier}'
    return None

def _short_tier_info(api_map: APIMap) -> str | None:
    mode = {Mode.VNL: 'VNL', Mode.VNL2: 'VNL'}.get(api_map.mode,
                                                   api_map.mode)
    tiers = short_tiers(api_map)
    return None if tiers is None else f'{mode} {tiers}'

def _tier_info(api_map: APIMap, tp_type: Type=Type.ANY) -> str | None:
    mode = {Mode.VNL: 'VNL', Mode.VNL2: 'VNL'}.get(api_map.mode,
                                                   api_map.mode)
    if (tp_type == Type.ANY and api_map.tier is not None and
        api_map.pro_tier is not None and api_map.tier != api_map.pro_tier):
        info = f'**TP Tier**: {api_map.tier} · {api_map.tier_name} ({mode})'
        info += f"""
**PRO Tier**: {api_map.pro_tier} · {api_map.pro_tier_name} ({mode})"""
        return info
    if tp_type == Type.PRO and api_map.pro_tier is not None:
        tier: int | None = api_map.pro_tier
        tier_name: str | None = api_map.pro_tier_name
    else:
        tier = api_map.tier
        tier_name = api_map.tier_name
    if tier is not None:
        return f'**Tier**: {tier} · {tier_name} ({mode})'
    else:
        return None

def _course_info(api_map: APIMap) -> str | None:
    if api_map.bonus is not None:
        return f'**Bonus**: {api_map.bonus}'
    elif api_map.course is not None:
        return f'**Course**: {api_map.course}'
    return None

def _map_info(api_map: APIMap, tp_type: Type=Type.ANY) -> str:
    info = _course_info(api_map) or ''
    tier_info = _tier_info(api_map, tp_type)
    if tier_info is not None:
        info += f"""
{tier_info}"""
    return info

def _points_emoji(record: Record) -> str | None:
    """Get the emoji for a run worth at least 80% of a WR's points"""
    if record.points == record.point_scale:
        return ':trophy:'
    elif record.points >= record.point_scale * 9 // 10:
        return ':fire:'
    elif record.points >= record.point_scale * 8 // 10:
        return ':sparkles:'
    return None

async def pb_component(pb: Record, player: Player, user: User
                       ) -> ContainerComponentBuilder:
    player_name = pb.player_name or str(user.display_name)
    map_info = _map_info(pb.map, Type.PRO if pb.teleports == 0 else Type.TP)

    if pb.place is not None:
        medal = {1: ':first_place:', 2: ':second_place:',
                 3: ':third_place:'}.get(pb.place)
        top_100 = pb.place <= 100
    else:
        medal = None
        top_100 = False

    points = f'{int(pb.points):,}'
    emoji = _points_emoji(pb)
    if emoji is not None:
        points += f' {emoji}'
        if medal is None and emoji != ':trophy:':
            medal = emoji

    body = f'## {medal} ' if medal is not None else '## '
    body += (f'{link(player_name, pb.player_url)} on '
             f'[{pb.map.name}]({pb.map.url})')
    body += f"""
{map_info}
**Time**: {_formattime(pb.time)}{f' (#{pb.place})' if top_100 else ''}
"""
    if pb.teleports:
        body += f"""**Teleports**: {pb.teleports:,}
"""
    body += f"""**Points**: {points}
"""

    accent_color = Color(0x1e90ff) if pb.teleports == 0 else Color(0xffa500)
    avatar_url = await _avatar_url(player.steamid64)
    container = _avatar_container(avatar_url, accent_color, body)
    gallery = MediaGalleryComponentBuilder()
    gallery.add_media_gallery_item(pb.map.thumbnail_url)
    container.add_component(gallery)
    container.add_text_display(f'-# <t:{int(pb.date.timestamp())}> '
                               f'on {escape(pb.server)}')
    return container

def _teleports(pb: Record) -> str:
    return '1 TP' if pb.teleports == 1 else f'{pb.teleports:,} TPs'

def _recent_run(pb: Record) -> str:
    """Describe a run in a few lines, which fit next to its map's thumbnail"""
    details: list[str] = []
    if pb.map.course is not None:
        details.append(escape(pb.map.course))
    if pb.teleports == 0:
        tier, tier_name = pb.map.pro_tier, pb.map.pro_tier_name
    else:
        tier, tier_name = pb.map.tier, pb.map.tier_name
    if tier is not None:
        details.append(f'Tier {tier} · {tier_name}')

    run_type = 'PRO' if pb.teleports == 0 else _teleports(pb)
    points = f'{int(pb.points):,} pts'
    emoji = _points_emoji(pb)
    if emoji is not None:
        points += f' {emoji}'

    lines = [f'**[{pb.map.name}]({pb.map.url})**']
    if details:
        lines.append(f"-# {' · '.join(details)}")
    lines += [f'-# {_formattime(pb.time)} · {run_type} · {points}',
              f'-# <t:{int(pb.date.timestamp())}:R> on {escape(pb.server)}']
    return '\n'.join(lines)

def recent_component(pbs: list[Record], tp_type: Type, user: User
                     ) -> ContainerComponentBuilder:
    """Show a player's most recent personal bests of a type"""
    player_name = pbs[0].player_name or str(user.display_name)
    mode = pbs[0].map.mode
    mode_name = {Mode.VNL: 'CSGO VNL', Mode.VNL2: 'CS2 VNL'}.get(mode, mode)
    runs = 'runs' if tp_type == Type.ANY else f'{tp_type} runs'
    accent_color = {Type.PRO: 0x1e90ff, Type.TP: 0xffa500,
                    Type.ANY: 0xcccccc}[tp_type]
    container = _Container(accent_color=Color(accent_color))
    container.add_text_display(f"## {link(player_name, pbs[0].player_url)}'s "
                               f'recent {runs} ({mode_name})')
    for pb in pbs:
        thumbnail = ThumbnailComponentBuilder(media=pb.map.thumbnail_url)
        section = SectionComponentBuilder(accessory=thumbnail)
        section.add_text_display(_recent_run(pb))
        container.add_component(section)
    return container

@dataclass
class _TierRow:
    tier: int
    count: str
    bar: str
    average: str

def _completion_bar(square: str, finished: int, total: int) -> str:
    """Draw a bar that's only empty or full if the tier's completions are"""
    if finished in {0, total}:
        length = _BAR_LENGTH if finished else 0
    else:
        length = round(finished / total * _BAR_LENGTH)
        length = min(max(length, 1), _BAR_LENGTH - 1)
    return square * length + '⬛' * (_BAR_LENGTH - length)

def _tier_rows(completions: Completions, max_tier: int) -> list[_TierRow]:
    """Graph the completions of each tier that has maps"""
    squares = '🟩🟦🟨🟧🟫🟥🟪' if max_tier == 7 else '🟩🟦🟨🟨🟧🟫🟥🟪'
    return [_TierRow(t.tier, f'{t.finished}/{t.total}',
                     _completion_bar(squares[t.tier - 1], t.finished, t.total),
                     str(int(t.average)))
            for t in completions.tiers]

def _completions_summary(api: API, completions: Completions) -> str:
    """Show the totals of every tier, and how many runs are WRs or worth at
    least 90% or 80% of a WR's points"""
    name = {Type.ANY: 'Overall', Type.TP: 'TP',
            Type.PRO: 'PRO'}[completions.tp_type]
    finished = sum(t.finished for t in completions.tiers)
    total = sum(t.total for t in completions.tiers)
    summary = f'-# **{name}** · {finished}/{total}'
    if api.profile_points_are_sum:
        summary += f' · {int(completions.points):,} pts'
    summary += f' · {int(completions.average):,} avg'

    if completions.wrs or completions.over_90 or completions.over_80:
        scale = api.point_scale
        summary += (f'\n-# :first_place: WRs: {completions.wrs} · '
                    f':fire: {scale * 9 // 10:,}+: {completions.over_90} · '
                    f':sparkles: {scale * 8 // 10:,}+: {completions.over_80}')
    return summary

async def profile_component(api: API, profile: Profile,
                            completions: list[Completions],
                            player: Player, user: User
                            ) -> ContainerComponentBuilder:
    if profile.name is None:
        steam = get_steam()
        try:
            steam_profile = await steam.profile_for_steamid64(player.steamid64)
        except SteamError:
            _logger.exception("Couldn't get new player name/avatar")
            name = str(user.display_name)
            avatar_url = None
        else:
            name = steam_profile.name
            avatar_url = steam_profile.avatar_url
    else:
        name = profile.name
        avatar_url = await _avatar_url(player.steamid64)
    colors = {Rank.BEGINNER_MINUS: 0xffffff,
              Rank.BEGINNER: 0xffffff,
              Rank.BEGINNER_PLUS: 0xffffff,
              Rank.AMATEUR_MINUS: 0x99ccff,
              Rank.AMATEUR: 0x99ccff,
              Rank.AMATEUR_PLUS: 0x99ccff,
              Rank.CASUAL_MINUS: 0x99ff99,
              Rank.CASUAL: 0x99ff99,
              Rank.CASUAL_PLUS: 0x99ff99,
              Rank.REGULAR_MINUS: 0x3eff3e,
              Rank.REGULAR: 0x3eff3e,
              Rank.REGULAR_PLUS: 0x3eff3e,
              Rank.SKILLED_MINUS: 0x800080,
              Rank.SKILLED: 0x800080,
              Rank.SKILLED_PLUS: 0x800080,
              Rank.EXPERT_MINUS: 0xda70d6,
              Rank.EXPERT: 0xda70d6,
              Rank.EXPERT_PLUS: 0xda70d6,
              Rank.SEMIPRO: 0xe84a49,
              Rank.PRO: 0xe84a49,
              Rank.MASTER: 0xff4040,
              Rank.LEGEND: 0xffd700}
    accent_color = Color(colors.get(profile.rank, 0xcccccc))
    body = f"""## {link(name, profile.url)}

**Mode**: {profile.mode}
**Rank**: {profile.rank}
**Points**: {int(profile.points):,}
"""
    if profile.average is not None:
        body += f"""**Average**: {int(profile.average)}
"""
    container = _avatar_container(avatar_url, accent_color, body)
    max_tier = api.max_possible_tier(profile.mode)
    graphs = [(_completions_summary(api, c), _tier_rows(c, max_tier))
              for c in completions if c.tiers]
    rows = [row for _, graph_rows in graphs for row in graph_rows]
    count_width = max((len(row.count) for row in rows), default=0)
    average_width = max((len(row.average) for row in rows), default=0)
    for summary, graph_rows in graphs:
        lines = [f'-# `T{row.tier}` `{row.count:>{count_width}}` {row.bar} '
                 f'`{row.average:>{average_width}} avg`' for row in graph_rows]
        container.add_text_display('\n'.join([summary, *lines]))
    return container

def _wr_info(pb: Record, *, show_pro: bool=False) -> str:
    player_name = pb.player_name or str(pb.steamid64)
    info = (f'{_formattime(pb.time)} by {link(player_name, pb.player_url)} '
            f'on <t:{int(pb.date.timestamp())}:d>')
    if pb.teleports:
        info += f' ({_teleports(pb)})'
    elif show_pro:
        info += ' (PRO)'
    return info

def _mapper_name(mapper: APIMapper) -> str:
    if mapper.steamid64 is None:
        return escape(mapper.name)
    return link(mapper.name,
                f'https://steamcommunity.com/profiles/{mapper.steamid64}')

def _mappers_info(api_map: APIMap) -> str | None:
    if not api_map.mappers:
        return None
    names = [_mapper_name(m) for m in api_map.mappers]
    return f"**Made by**: {', '.join(names)}"

def map_component(api_map: APIMap, wrs: list[Record] | None
                  ) -> ContainerComponentBuilder:
    map_info = [_course_info(api_map), _mappers_info(api_map),
                _tier_info(api_map)]
    body = f"""## [{api_map.name}]({api_map.url})

{'\n'.join(line for line in map_info if line is not None)}
"""

    if api_map.has_tp_wrs:
        if wrs is not None:
            tp_pb = pro_pb = None
            for pb in wrs:
                if pb.teleports == 0:
                    pro_pb = pb
                else:
                    tp_pb = pb
            tp_pb_time = pro_pb_time = '(none)'
            if tp_pb is not None:
                tp_pb_time = _wr_info(tp_pb)
            if pro_pb is not None:
                pro_pb_time = _wr_info(pro_pb)
        else:
            tp_pb_time = pro_pb_time = '(unknown)'
        body += f"""**TP WR**: {tp_pb_time}
**PRO WR**: {pro_pb_time}
"""
    elif wrs:
        wrs.sort(key=lambda pb: pb.time)
        body += f"""**WR**: {_wr_info(wrs[0], show_pro=True)}
"""
    elif wrs is not None:
        body += """**WR**: (none)
"""
    else:
        body += """**WR**: (unknown)
"""

    accent_color = Color(_map_color(api_map))
    container = _Container(accent_color=accent_color)
    container.add_text_display(body)
    gallery = MediaGalleryComponentBuilder()
    gallery.add_media_gallery_item(api_map.thumbnail_url)
    container.add_component(gallery)
    return container

def _made_map(api_map: APIMap, *, links: bool) -> str:
    name = (f'[{api_map.name}]({api_map.url})' if links
            else escape(api_map.name))
    if api_map.bonus is not None:
        return f'{name} (bonus {api_map.bonus})'
    elif api_map.course is not None and not api_map.is_main_course:
        return f'{name} ({escape(api_map.course)})'
    return name

def _made_maps_info(game: Game, maps: list[APIMap], *, links: bool) -> str:
    """List someone's maps for a game by tier"""
    count = len({m.name for m in maps})
    lines = [f'**{game}** · {count} {'map' if count == 1 else 'maps'}']
    tiers: dict[int | None, list[str]] = {}
    for api_map in sorted(maps, key=lambda m: (m.tier or m.max_tier + 1,
                                               m.name)):
        tiers.setdefault(api_map.tier, []).append(_made_map(api_map,
                                                            links=links))
    for tier, names in tiers.items():
        label = 'Unranked' if tier is None else f'Tier {tier}'
        lines.append(f"**{label}**: {', '.join(names)}")
    return '\n'.join(lines)

async def mapper_component(mapper: APIMapper, other_names: list[str],
                           csgo_maps: list[APIMap], cs2_maps: list[APIMap]
                           ) -> ContainerComponentBuilder:
    """Show the maps someone made (given newest first)"""
    body = f'## {_mapper_name(mapper)}'
    if other_names:
        body += f"\n-# Also listed as {', '.join(map(escape, other_names))}"

    games = [(game, maps) for game, maps in ((Game.CSGO, csgo_maps),
                                             (Game.CS2, cs2_maps)) if maps]
    infos = [_made_maps_info(game, maps, links=True) for game, maps in games]
    if len(body) + sum(map(len, infos)) > _MAX_TEXT:
        infos = [_made_maps_info(game, maps, links=False)
                 for game, maps in games]

    avatar_url = (await _avatar_url(mapper.steamid64)
                  if mapper.steamid64 is not None else None)
    container = _avatar_container(avatar_url, UNDEFINED, body, *infos)
    # All of a CS:GO map's bonuses have the same image.
    images = {m.thumbnail_url: m.name for m in [*cs2_maps, *csgo_maps]}
    gallery = MediaGalleryComponentBuilder()
    for url, name in list(images.items())[:_MAX_MAPPER_IMAGES]:
        gallery.add_media_gallery_item(url, description=name)
    container.add_component(gallery)
    return container

def connect_hint_component() -> TextDisplayComponentBuilder:
    body = ("-# *If CSGO isn't already open, click the IP again after the "
            'game starts.*')
    return TextDisplayComponentBuilder(content=body)

def _connection_status(api_connected: bool) -> str:
    return f"Global {'☑️' if api_connected else '❌'}"

def api_status_component(api_statuses: list[tuple[Game, bool]],
                         api_connected: bool | None=None
                         ) -> TextDisplayComponentBuilder:
    statuses = [f"{game} API {'✅' if is_up else '❌'}"
                for game, is_up in api_statuses]
    if api_connected is not None:
        statuses.insert(0, _connection_status(api_connected))
    return TextDisplayComponentBuilder(content=f"-# {' · '.join(statuses)}")

@ttl_cache(_THUMBNAIL_TTL)
async def _get_workshop_thumbnail_url(api: API, name: str) -> str | None:
    return await api.get_workshop_thumbnail_url(name)

async def server_component(server: QueryServer, api: API | None,
                           api_map: APIMap | None, location: str | None=None,
                           truncate: bool=False, show_time: bool=True,
                           api_up: bool | None=None,
                           api_connected: bool | None=None,
                           ip_link: str | None=None
                           ) -> ContainerComponentBuilder:
    if api_map is not None:
        map_name = link(server.full_map_name, api_map.url)
    else:
        map_name = escape(server.full_map_name)
    port = f':{server.port}' if server.port != 27015 else ''
    game = {str(QueryGame.CSGO): 'CSGO',
            str(QueryGame.CS2): 'CS2'}.get(server.game, server.game)
    address = f'{server.host}{port}'
    if ip_link is not None:
        address = f'[{address}]({ip_link})'
    body = f"""## {escape(server.name)} ({escape(game)})

**IP**: {address}"""
    if location:
        body += f' ({location})'
    if server.app_id == QueryAppID.CS2 and server.game == QueryGame.CSGO:
        body += """
**Branch**: csgo_legacy"""
    body += f"""
**Map**: {map_name}"""
    if api_map is not None:
        tier = _short_tier_info(api_map)
        if tier is not None:
            body += f' ({tier})'
    body += f"""
**Players**: {server.player_count}/{server.max_players}"""
    # If the server isn't sending player names, just include these players in
    # the player count.
    players = [p for p in server.players if p.name]
    shown = players[:_STATUS_MAX_PLAYERS] if truncate else players
    for player in shown:
        name = player.name
        if truncate and len(name) > _STATUS_MAX_PLAYER_NAME:
            name = f'{name[:_STATUS_MAX_PLAYER_NAME - 1]}…'
        player_time = _formattime(player.duration, microseconds=False,
                                  force_minutes=True)
        body += f"""
- {escape(name)} ({player_time})"""
    if len(shown) < len(players):
        body += f"""
- +{len(players) - len(shown)} more"""

    thumbnail_url = None
    if api_map is not None:
        thumbnail_url = api_map.thumbnail_url
    elif api is not None:
        try:
            thumbnail_url = await _get_workshop_thumbnail_url(api,
                                                              server.map_name)
        except APIError:
            _logger.exception("Couldn't get workshop thumbnail for %s",
                              server.map_name)

    container = _Container()
    if thumbnail_url is not None:
        thumbnail = ThumbnailComponentBuilder(media=thumbnail_url)
        section = SectionComponentBuilder(accessory=thumbnail)
        section.add_text_display(body)
        container.add_component(section)
    else:
        container.add_text_display(body)
    if show_time:
        footer = f'-# <t:{int(server.queried_at.timestamp())}>'
        if api_connected is not None:
            footer += f' · {_connection_status(api_connected)}'
        container.add_text_display(footer)
    if api is not None and api_up is not None:
        container.add_component(api_status_component([(api.game, api_up)],
                                                     api_connected))
    return container

def _display_address(db_server: Server) -> str:
    try:
        host, port = parse_address(db_server.address)
    except InvalidAddressError:
        return db_server.address
    return host if port == 27015 else f'{host}:{port}'

def server_list_component(db_servers: Sequence[Server],
                          settings: AlertSettings | None
                          ) -> TextDisplayComponentBuilder:
    """List a Discord server's saved servers and alert settings"""
    lines: list[str] = []
    for db_server in db_servers:
        details = [f'`{_display_address(db_server)}`', str(db_server.game)]
        if db_server.preferred_mode:
            details.append(str(db_server.preferred_mode))
        if db_server.location:
            details.append(db_server.location)
        if db_server.is_default:
            details.append('default')
        channels = [f'<#{m.channel_id}>' for m in db_server.messages]
        if channels:
            details.append(f"status in {' '.join(channels)}")
        lines.append(f"- **{escape(db_server.name)}**: {', '.join(details)}")
    if settings is not None:
        alerts = f'Alerts in <#{settings.channel_id}>'
        ping = ping_mention(settings)
        if ping is not None:
            alerts += f', pinging {ping}'
        lines.append(alerts)
    return TextDisplayComponentBuilder(content='\n'.join(lines))

def ping_mention(settings: AlertSettings) -> str | None:
    """Get the mention of who alerts ping"""
    if settings.ping_user_id is not None:
        return f'<@{settings.ping_user_id}>'
    if settings.ping_role_id is not None:
        return f'<@&{settings.ping_role_id}>'
    return None

def _alert_component(accent_color: int, body: str, ping: str | None,
                     time: datetime) -> ContainerComponentBuilder:
    container = ContainerComponentBuilder(accent_color=Color(accent_color))
    container.add_text_display(body)
    footer = f'-# <t:{int(time.timestamp())}>'
    if ping is not None:
        footer += f' · {ping}'
    container.add_text_display(footer)
    return container

def api_down_component(db_servers: list[Server], api_up: bool,
                       ping: str | None, time: datetime
                       ) -> ContainerComponentBuilder:
    """Build an alert for servers that lost their CS2 API connection"""
    plural = 's' if len(db_servers) != 1 else ''
    if api_up:
        body = f"""### 🔴 CS2 server{plural} not connected to the API
Responding to queries, but not connected to the API:"""
    else:
        body = f"""### 🔴 CS2KZ API unavailable
The API isn't responding. Server{plural} affected:"""
    for db_server in db_servers:
        body += f"""
- **{escape(db_server.name)}** (`{_display_address(db_server)}`)"""
    return _alert_component(0xcc3333, body, ping, time)

def api_restored_component(servers: list[tuple[Server, datetime]],
                           ping: str | None, time: datetime
                           ) -> ContainerComponentBuilder:
    """Build an alert for servers that are connected to the CS2 API again,
    given when each one was reported as down"""
    plural = 's' if len(servers) != 1 else ''
    body = f'### 🟢 CS2 server{plural} connected to the API again'
    for db_server, down_since in servers:
        body += f"""
- **{escape(db_server.name)}** (`{_display_address(db_server)}`), down since \
<t:{int(down_since.timestamp())}:t>"""
    return _alert_component(0x33cc33, body, ping, time)

def server_unavailable_component(db_server: Server,
                                 failure: QueryFailure | None
                                 ) -> ContainerComponentBuilder:
    result_time = datetime.now(tz=UTC)
    if failure is None:
        reason = 'Not queried yet'
    else:
        reason = {QueryFailure.INVALID_ADDRESS: 'Invalid server address',
                  QueryFailure.TIMED_OUT: 'Server query timed out',
                  QueryFailure.FAILED: 'Server query failed'}[failure]
    body = f"""## {escape(db_server.name)} ({db_server.game})

**IP**: {_display_address(db_server)}"""
    if db_server.location:
        body += f' ({db_server.location})'
    body += f"""
**Status**: {reason}"""
    container = ContainerComponentBuilder()
    container.add_text_display(body)
    container.add_text_display(f'-# <t:{int(result_time.timestamp())}>')
    return container
