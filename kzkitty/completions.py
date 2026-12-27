"""Counting the maps (or CS2 courses) that a player has finished"""

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from kzkitty.api.kz import API, APICourse, ShallowRecord

from kzkitty.models import Mode, Type

@dataclass
class TierCompletions:
    """How many maps (or CS2 courses) of a tier a player has finished"""
    tier: int
    finished: int
    total: int
    average: int

@dataclass
class Completions:
    """A player's TP, PRO or overall completions of each possible tier that
    has maps.

    Each run is only counted once as a WR, or as worth at least 90% or 80% of
    a WR's points.
    """
    tp_type: Type
    tiers: list[TierCompletions]
    points: int
    average: int
    wrs: int
    over_90: int
    over_80: int

def _average(points: list[float]) -> int:
    return int(sum(points) / len(points)) if points else 0

def _count(api: API, mode: Mode, tp_type: Type, courses: list[APICourse],
           pbs: list[ShallowRecord]) -> Completions:
    course_points = {(pb.map_id, pb.course): pb.points for pb in pbs}
    tiers: list[TierCompletions] = []
    points: list[float] = []
    for tier in range(1, api.max_possible_tier(mode) + 1):
        keys = [(c.map_id, c.name) for c in courses
                if (c.pro_tier if tp_type == Type.PRO else c.tier) == tier]
        if keys:
            tier_points = [course_points[k] for k in keys
                           if k in course_points]
            tiers.append(TierCompletions(tier, len(tier_points), len(keys),
                                         _average(tier_points)))
            points += tier_points

    scale = api.point_scale
    over_90 = scale * 9 // 10
    over_80 = scale * 8 // 10
    return Completions(tp_type=tp_type, tiers=tiers,
                       points=int(sum(points)), average=_average(points),
                       wrs=sum(p >= scale for p in points),
                       over_90=sum(over_90 <= p < scale for p in points),
                       over_80=sum(over_80 <= p < over_90 for p in points))

async def get_completions(api: API, steamid64: int, mode: Mode
                          ) -> list[Completions]:
    """Count a player's completions for each of the API's profile types"""
    courses, pbs = await asyncio.gather(
        api.get_courses(mode),
        asyncio.gather(*(api.get_pbs(steamid64, mode, tp_type)
                         for tp_type in api.profile_types)))
    return [_count(api, mode, tp_type, courses, type_pbs)
            for tp_type, type_pbs in zip(api.profile_types, pbs, strict=True)]
