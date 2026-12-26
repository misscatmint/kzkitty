"""Importing the default servers"""

import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

import pytest

from kzkitty.models import (Game, Mode, Server, ServerMessage, close_db,
                            import_default_servers, init_db)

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
def _defaults(servers: str | None=None) -> Generator[None]:
    """Point the environment variable at a CSV file with these contents"""
    saved = os.environ.copy()
    with TemporaryDirectory() as directory:
        try:
            os.environ.pop('KZKITTY_DEFAULT_SERVERS', None)
            if servers is not None:
                path = Path(directory) / 'servers.csv'
                path.write_text(servers)
                os.environ['KZKITTY_DEFAULT_SERVERS'] = str(path)
            yield
        finally:
            os.environ.clear()
            os.environ.update(saved)

async def _messages() -> dict[str, list[tuple[int, int | None]]]:
    """Get the status messages of each server"""
    return {s.name: [(m.channel_id, m.message_id)
                     for m in await s.messages.all()]
            for s in await Server.all()}

async def test_imports_servers() -> None:
    async with _database():
        with _defaults(_SERVERS):
            await import_default_servers()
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
        with _defaults(text):
            await import_default_servers()
        assert [s.cs2_server_id for s in await Server.all()] == [None] * 3

async def test_importing_again_changes_nothing() -> None:
    async with _database():
        with _defaults(_SERVERS):
            await import_default_servers()
            servers = await Server.all().values()
            messages = await _messages()
            await import_default_servers()
        assert await Server.all().values() == servers
        assert await _messages() == messages
        assert await ServerMessage.all().count() == 1

async def test_importing_again_keeps_later_changes() -> None:
    async with _database():
        with _defaults(_SERVERS):
            await import_default_servers()
            await Server.filter(name='One').update(location='Elsewhere')
            await import_default_servers()
        assert (await Server.get(name='One')).location == 'Elsewhere'

async def test_imports_nothing_without_environment_variable() -> None:
    async with _database():
        with _defaults():
            await import_default_servers()
        assert await Server.all().count() == 0

async def test_server_in_two_channels_keeps_first_rows_details() -> None:
    text = _HEADER + ('One,one.example.com,CS2,,Here,1,10,,0,\n'
                      'Other,one.example.com,CS2,,There,1,20,,0,\n')
    async with _database():
        with _defaults(text):
            await import_default_servers()
        server = await Server.get()
        assert (server.name, server.location) == ('One', 'Here')
        assert sorted([m.channel_id
                       for m in await server.messages.all()]) == [10, 20]

async def test_fills_in_message_id_later() -> None:
    without = _SERVERS.replace(',500,', ',,')
    async with _database():
        with _defaults(without):
            await import_default_servers()
        assert (await ServerMessage.get()).message_id is None
        with _defaults(_SERVERS):
            await import_default_servers()
        assert (await ServerMessage.get()).message_id == 500

async def test_keeps_first_of_conflicting_message_ids() -> None:
    text = _SERVERS.replace('There,1,10,,', 'There,1,10,501,')
    async with _database():
        with _defaults(text):
            await import_default_servers()
        assert await _messages() == {
            'One': [(10, 500)], 'Two': [(10, 500)], 'Three': []}

async def test_importing_again_after_message_was_reposted() -> None:
    async with _database():
        with _defaults(_SERVERS):
            await import_default_servers()
            await ServerMessage.all().update(message_id=600)
            await import_default_servers()
        assert (await ServerMessage.get()).message_id == 600

@pytest.mark.parametrize('address', ['bad host', 'one.example.com:port'])
async def test_invalid_address(address: str) -> None:
    text = _SERVERS.replace('two.example.com:27016', address)
    async with _database():
        with (_defaults(text),
              pytest.raises(ValueError, match=repr(address))):
            await import_default_servers()
        assert [s.name for s in await Server.all()] == ['One']
