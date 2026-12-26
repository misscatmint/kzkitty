"""A local game server that answers A2S queries"""

import asyncio
import struct
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, override
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from kzkitty.api.a2s import QueryAppID, QueryGame

_PREFIX = b'\xff\xff\xff\xff'
_CHALLENGE = b'\x01\x02\x03\x04'
_EXTRA_GAME_ID = 0x01

@dataclass
class A2SServer:
    name: str = 'Test server'
    game: QueryGame = QueryGame.CS2
    app_id: QueryAppID = QueryAppID.CS2
    map: str = 'kz_grotto'
    max_players: int = 10
    players: list[tuple[str, float]] = field(default_factory=list)
    is_up: bool = True
    port: int = 0
    info_requests: int = 0

    @property
    def address(self) -> str:
        return f'127.0.0.1:{self.port}'

    def _info(self) -> bytes:
        strings = [self.name, self.map, 'csgo', self.game]
        # App IDs over 16 bits only fit in the extra game ID field.
        return (b'I\x11' + b''.join(s.encode() + b'\0' for s in strings) +
                struct.pack('<HBBB', self.app_id & 0xffff, len(self.players),
                            self.max_players, 0) +
                b'dl\0\x01' + b'1.0\0' +
                struct.pack('<BQ', _EXTRA_GAME_ID, self.app_id))

    def _players(self) -> bytes:
        return (b'D' + bytes([len(self.players)]) +
                b''.join(bytes([i]) + name.encode() + b'\0' +
                         struct.pack('<if', 0, duration)
                         for i, (name, duration) in enumerate(self.players)))

    def reply(self, data: bytes) -> bytes | None:
        if not self.is_up:
            return None
        if not data.endswith(_CHALLENGE):
            if data[4:5] == b'T':
                self.info_requests += 1
            return _PREFIX + b'A' + _CHALLENGE
        return _PREFIX + {b'T': self._info, b'U': self._players}[data[4:5]]()

class _Protocol(asyncio.DatagramProtocol):
    transport: asyncio.DatagramTransport

    def __init__(self, server: A2SServer) -> None:
        self._server = server

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        reply = self._server.reply(data)
        if reply is not None:
            self.transport.sendto(reply, addr)

@asynccontextmanager
async def run_a2s_server(server: A2SServer) -> AsyncGenerator[A2SServer]:
    """Run a game server on a free local port"""
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        lambda: _Protocol(server), local_addr=('127.0.0.1', 0))
    protocol.transport = transport
    server.port = transport.get_extra_info('sockname')[1]
    try:
        yield server
    finally:
        transport.close()
