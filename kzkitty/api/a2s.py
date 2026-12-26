import asyncio
import posixpath
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import IntEnum, StrEnum

from little_a2s import AsyncA2S, Error as A2SError
from pydantic import JsonValue, TypeAdapter, ValidationError

from kzkitty.cache import TTLCache
from kzkitty.dns import InvalidAddressError, is_hostname, resolve_address

_QUERY_TTL = 10

type QueryServerData = dict[str, JsonValue]

class QueryError(Exception):
    pass

class QueryTimeoutError(QueryError):
    pass

class QueryA2SError(QueryError):
    pass

class QueryUninitializedError(QueryError):
    pass

class QueryServerDataError(Exception):
    pass

class QueryGame(StrEnum):
    CSGO = 'Counter-Strike: Global Offensive'
    CS2 = 'Counter-Strike 2'

class QueryAppID(IntEnum):
    CS2 = 730
    CSGO = 4465480

@dataclass
class QueryPlayer:
    name: str
    duration: timedelta

@dataclass
class QueryServer:
    host: str
    ip: str
    port: int
    app_id: int
    game: str
    name: str
    full_map_name: str
    map_name: str
    player_count: int
    max_players: int
    players: list[QueryPlayer]
    queried_at: datetime

    def connect_url(self) -> str | None:
        if not (self.app_id == QueryAppID.CSGO or
                (self.app_id == QueryAppID.CS2 and
                 self.game == QueryGame.CS2)):
            return None
        # The host ends up in a console command, so only allow host characters.
        if not is_hostname(self.host):
            return None
        return f'steam://run/{self.app_id}//+connect%20{self.host}:{self.port}'

    def to_dict(self) -> QueryServerData:
        data: QueryServerData = _ServerAdapter.dump_python(self, mode='json')
        return data

    @classmethod
    def from_dict(cls, data: QueryServerData) -> QueryServer:
        try:
            return _ServerAdapter.validate_python(data)
        except ValidationError as e:
            raise QueryServerDataError from e

_ServerAdapter = TypeAdapter(QueryServer)

class A2S:
    def __init__(self, timeout: float | None=None,
                 allow_private: bool=False) -> None:
        self._client: AsyncA2S | None = None
        self._lock = asyncio.Lock()
        self.timeout = timeout
        self._allow_private = allow_private
        self._queries: TTLCache[tuple[str, int], QueryServer] = (
            TTLCache(_QUERY_TTL))

    async def close(self) -> None:
        async with self._lock:
            if self._client is not None:
                await self._client.close()
                self._client = None

    async def _get_client(self) -> AsyncA2S:
        async with self._lock:
            if self._client is None or self._client.transport.is_closing():
                client = AsyncA2S.from_ipv4()
                await client.start()
                self._client = client
            return self._client

    async def _query(self, ip: str, port: int) -> QueryServer:
        async with asyncio.timeout(self.timeout):
            client = await self._get_client()
            info = await client.info((ip, port))
            player_info = await client.players((ip, port))
        players = [QueryPlayer(p.name,
                               duration=timedelta(seconds=p.duration))
                   for p in player_info.players]
        return QueryServer(host=ip, ip=ip, port=port, app_id=info.app_id,
                           game=info.game, name=info.name,
                           full_map_name=info.map,
                           map_name=posixpath.basename(info.map),
                           player_count=info.players,
                           max_players=info.max_players, players=players,
                           queried_at=datetime.now(tz=UTC))

    async def query_server(self, host: str, port: int | None) -> QueryServer:
        port = port if port is not None else 27015
        if port < 1024 or port > 65535:
            raise InvalidAddressError

        try:
            async with asyncio.timeout(self.timeout):
                ip, port = await resolve_address(
                    host, port, allow_private=self._allow_private)
                server = await self._queries.get(
                    (ip, port), lambda: self._query(ip, port))
        except A2SError as e:
            raise QueryA2SError from e
        except TimeoutError as e:
            raise QueryTimeoutError from e
        return replace(server, host=host)

_a2s: A2S | None = None

def init_a2s(timeout: float | None=None, allow_private: bool=False) -> None:
    global _a2s
    if _a2s is None:
        _a2s = A2S(timeout=timeout, allow_private=allow_private)

async def close_a2s() -> None:
    global _a2s
    if _a2s is not None:
        await _a2s.close()
        _a2s = None

def get_a2s() -> A2S:
    if _a2s is None:
        raise QueryUninitializedError
    return _a2s
