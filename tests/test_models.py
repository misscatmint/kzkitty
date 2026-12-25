"""Importing, exporting and dumping the default players and servers"""

import csv
import io
import os
from contextlib import asynccontextmanager, contextmanager, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

import pytest

from kzkitty.models import (Game, Mode, Player, Server, ServerMessage,
                            close_db, dump_players, export_default_players,
                            import_defaults, init_db)

_PLAYERS = """user_id,server_id,steamid64,mode
111,1,76561198000000001,KZT
222,1,76561198000000002,SKZ
"""
_HEADER = ('name,address,game,preferred_mode,location,server_id,channel_id,'
           'message_id,is_default,cs2_server_id\n')
_SERVERS = _HEADER + """One,one.example.com,CS2,CKZ,Here,1,10,500,1,4
Two,two.example.com:27016,CSGO,,There,1,10,,0,
Three,one.example.com,CS2,VNL (CS2),There,2,,,0,
"""

@asynccontextmanager
async def _database() -> AsyncGenerator[None]:
    """Set up an empty database"""
    await init_db('sqlite://:memory:')
    try:
        yield
    finally:
        await close_db()

@contextmanager
def _defaults(players: str | None=None, servers: str | None=None
              ) -> Generator[None]:
    """Point the environment variables at CSV files with these contents"""
    saved = os.environ.copy()
    with TemporaryDirectory() as directory:
        try:
            for name, text in (('KZKITTY_DEFAULT_PLAYERS', players),
                               ('KZKITTY_DEFAULT_SERVERS', servers)):
                os.environ.pop(name, None)
                if text is not None:
                    path = Path(directory) / name
                    path.write_text(text)
                    os.environ[name] = str(path)
            yield
        finally:
            os.environ.clear()
            os.environ.update(saved)

async def _players() -> set[tuple[int, int, int, Mode]]:
    return {(p.user_id, p.server_id, p.steamid64, p.mode)
            for p in await Player.all()}

async def _messages() -> dict[str, list[tuple[int, int | None]]]:
    """Get the status messages of each server"""
    return {s.name: [(m.channel_id, m.message_id)
                     for m in await s.messages.all()]
            for s in await Server.all()}

async def test_imports_players() -> None:
    async with _database():
        with _defaults(players=_PLAYERS):
            await import_defaults()
        assert await _players() == {
            (111, 1, 76561198000000001, Mode.KZT),
            (222, 1, 76561198000000002, Mode.SKZ)}

async def test_imports_servers() -> None:
    async with _database():
        with _defaults(servers=_SERVERS):
            await import_defaults()
        servers = await Server.all().order_by('id').values_list(
            'name', 'address', 'game', 'preferred_mode', 'location',
            'server_id', 'is_default', 'cs2_server_id')
        assert servers == [
            ('One', 'one.example.com', Game.CS2, Mode.CKZ, 'Here', 1, True, 4),
            ('Two', 'two.example.com:27016', Game.CSGO, None, 'There', 1,
             False, None),
            ('Three', 'one.example.com', Game.CS2, Mode.VNL2, 'There', 2,
             False, None)]
        assert await _messages() == {
            'One': [(10, 500)], 'Two': [(10, 500)], 'Three': []}
        assert await ServerMessage.all().count() == 1

async def test_imports_servers_without_cs2_server_id_column() -> None:
    text = _SERVERS.replace(',cs2_server_id', '').replace(',1,4\n', ',1\n')
    text = text.replace(',0,\n', ',0\n')
    async with _database():
        with _defaults(servers=text):
            await import_defaults()
        assert [s.cs2_server_id for s in await Server.all()] == [None] * 3

async def test_importing_again_changes_nothing() -> None:
    async with _database():
        with _defaults(_PLAYERS, _SERVERS):
            await import_defaults()
            players = await _players()
            servers = await Server.all().values()
            messages = await _messages()
            await import_defaults()
        assert await _players() == players
        assert await Server.all().values() == servers
        assert await _messages() == messages
        assert await ServerMessage.all().count() == 1

async def test_importing_again_keeps_later_changes() -> None:
    async with _database():
        with _defaults(_PLAYERS, _SERVERS):
            await import_defaults()
            await Player.filter(user_id=111).update(
                steamid64=76561198000000009, mode=Mode.VNL)
            await Server.filter(name='One').update(location='Elsewhere')
            await import_defaults()
        player = await Player.get(user_id=111)
        assert player.steamid64 == 76561198000000009
        assert player.mode == Mode.VNL
        assert (await Server.get(name='One')).location == 'Elsewhere'

async def test_imports_nothing_without_environment_variables() -> None:
    async with _database():
        with _defaults():
            await import_defaults()
        assert await Player.all().count() == 0
        assert await Server.all().count() == 0

async def test_server_in_two_channels_keeps_first_rows_details() -> None:
    text = _HEADER + ('One,one.example.com,CS2,,Here,1,10,,0,\n'
                      'Other,one.example.com,CS2,,There,1,20,,0,\n')
    async with _database():
        with _defaults(servers=text):
            await import_defaults()
        server = await Server.get()
        assert (server.name, server.location) == ('One', 'Here')
        assert sorted([m.channel_id
                       for m in await server.messages.all()]) == [10, 20]

async def test_fills_in_message_id_later() -> None:
    without = _SERVERS.replace(',500,', ',,')
    async with _database():
        with _defaults(servers=without):
            await import_defaults()
        assert (await ServerMessage.get()).message_id is None
        with _defaults(servers=_SERVERS):
            await import_defaults()
        assert (await ServerMessage.get()).message_id == 500

async def test_keeps_first_of_conflicting_message_ids() -> None:
    text = _SERVERS.replace('There,1,10,,', 'There,1,10,501,')
    async with _database():
        with _defaults(servers=text):
            await import_defaults()
        assert await _messages() == {
            'One': [(10, 500)], 'Two': [(10, 500)], 'Three': []}

async def test_importing_again_after_message_was_reposted() -> None:
    async with _database():
        with _defaults(servers=_SERVERS):
            await import_defaults()
            await ServerMessage.all().update(message_id=600)
            await import_defaults()
        assert (await ServerMessage.get()).message_id == 600

@pytest.mark.parametrize('address', ['bad host', 'one.example.com:port'])
async def test_invalid_address(address: str) -> None:
    text = _SERVERS.replace('two.example.com:27016', address)
    async with _database():
        with (_defaults(servers=text),
              pytest.raises(ValueError, match=repr(address))):
            await import_defaults()
        assert [s.name for s in await Server.all()] == ['One']

async def test_exports_default_players() -> None:
    text = """note,user_id,server_id,steamid64,mode
second,222,1,76561198000000002,SKZ
first,111,1,76561198000000001,KZT
"""
    async with _database():
        await Player.create(user_id=111, server_id=1,
                            steamid64=76561198000000003, mode=Mode.VNL)
        await Player.create(user_id=222, server_id=1,
                            steamid64=76561198000000004, mode=Mode.CKZ)
        await Player.create(user_id=222, server_id=2,
                            steamid64=76561198000000005, mode=Mode.KZT)
        with (_defaults(players=text),
              redirect_stdout(io.StringIO()) as output):
            await export_default_players()
    assert output.getvalue().splitlines() == [
        'note,user_id,server_id,steamid64,mode',
        'second,222,1,76561198000000004,CKZ',
        'first,111,1,76561198000000003,VNL']

async def test_export_without_header() -> None:
    async with _database():
        with (_defaults(players=''),
              pytest.raises(ValueError, match='header')):
            await export_default_players()

async def test_dumped_players_can_be_imported() -> None:
    players = {(111, 1, 76561198000000001, Mode.VNL2),
               (111, 2, 76561198000000002, Mode.SKZ)}
    async with _database():
        for user_id, server_id, steamid64, mode in players:
            await Player.create(user_id=user_id, server_id=server_id,
                                steamid64=steamid64, mode=mode)
        with redirect_stdout(io.StringIO()) as output:
            await dump_players()
    dumped = output.getvalue()
    assert next(csv.reader(dumped.splitlines())) == [
        'user_id', 'server_id', 'steamid64', 'mode']
    async with _database():
        with _defaults(players=dumped):
            await import_defaults()
        assert await _players() == players
