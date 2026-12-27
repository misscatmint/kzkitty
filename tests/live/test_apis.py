"""Whether the real APIs still answer the way kzkitty expects"""

import pytest

from kzkitty.api.kz import api_for_game, api_for_mode, refresh_map_db
from kzkitty.api.steam import get_steam
from kzkitty.completions import get_completions
from kzkitty.models import Course, Game, Map, Mode
from tests.live.services import run_clients

@pytest.mark.parametrize('game', Game)
async def test_api_is_up(game: Game) -> None:
    async with run_clients():
        assert await api_for_game(game).is_up()

@pytest.mark.parametrize(('mode', 'name'), [
    (Mode.KZT, 'bkz_apricity_v3'),
    (Mode.CKZ, 'kz_grotto'),
])
async def test_map_and_records(mode: Mode, name: str) -> None:
    async with run_clients():
        api = api_for_mode(mode)
        api_map = await api.get_map(name, mode)
        assert api_map.name == name
        assert api_map.tier is not None

        wr = (await api.get_wrs(api_map))[-1]
        assert wr.teleports == 0
        pb = await api.get_pb(wr.steamid64, api_map)
        assert pb is not None
        assert pb.steamid64 == wr.steamid64
        assert pb.time <= wr.time
        latest = await api.get_latest(wr.steamid64, mode)
        assert latest is not None
        recent = await api.get_recent(wr.steamid64, mode, 5)
        assert recent[0].id == latest.id
        assert len(recent) == 5
        assert (await api.get_profile(wr.steamid64, mode)).points > 0

@pytest.mark.parametrize(('mode', 'name'), [
    (Mode.KZT, 'bkz_apricity_v3'),
    (Mode.CKZ, 'kz_grotto'),
])
async def test_completions(mode: Mode, name: str) -> None:
    async with run_clients():
        await refresh_map_db()
        api = api_for_mode(mode)
        wr = (await api.get_wrs(await api.get_map(name, mode)))[-1]
        for completions in await get_completions(api, wr.steamid64, mode):
            assert any(t.finished for t in completions.tiers)
            assert completions.points > 0

async def test_skz_and_vnl_map_info() -> None:
    async with run_clients():
        api = api_for_game(Game.CSGO)
        skz_map = await api.get_map('bkz_apricity_v3', Mode.SKZ)
        assert skz_map.impossible is False
        vnl_map = await api.get_map('bkz_impulse', Mode.VNL)
        assert vnl_map.tier is not None
        assert vnl_map.impossible is False

async def test_cs2_servers() -> None:
    async with run_clients():
        servers = await api_for_game(Game.CS2).get_servers()
        assert any(server.connected for server in servers)

@pytest.mark.parametrize('game', Game)
async def test_map_refresh(game: Game) -> None:
    async with run_clients():
        results = await api_for_game(game).refresh_map_db()
        assert results.new > 100
        if game == Game.CSGO:
            assert await Map.exists(skz_possible=True)
            assert await Map.exists(vnl_tier__lt=10)
        else:
            assert await Course.exists(tier__not_isnull=True,
                                       vnl_tier__not_isnull=True)

async def test_steam_profile() -> None:
    async with run_clients():
        steam = get_steam()
        steamid64 = await steam.steamid64_for_profile(
            'https://steamcommunity.com/id/gabelogannewell')
        assert steamid64 == 76561197960287930
        profile = await steam.profile_for_steamid64(steamid64)
        assert profile.name
        assert profile.avatar_url.startswith('https://')
