"""A stand-in for the parts of Discord's API that kzkitty uses"""

from dataclasses import dataclass
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from tests.web import FakeWeb

from aiohttp import web
from pydantic import JsonValue, TypeAdapter

from tests.web import fixture

_API = 'https://discord.com/api/v10'
_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(
    dict[str, JsonValue])

@dataclass
class SentMessage:
    """A message that was posted or edited"""
    id: int
    channel_id: int
    is_edit: bool
    payload: dict[str, JsonValue]

    @property
    def text(self) -> str:
        """The text of all of the message's components"""
        return '\n'.join(texts(self.payload['components']))

def texts(value: JsonValue) -> list[str]:
    """Get the content of a message and its components"""
    if isinstance(value, list):
        return [text for item in value for text in texts(item)]
    if isinstance(value, dict):
        content = value.get('content')
        own = [content] if isinstance(content, str) else []
        return own + [text for item in value.values()
                        for text in texts(item)]
    return []

class FakeDiscord:
    """Accepts messages posted to the given channels"""

    def __init__(self, fake_web: FakeWeb, channel_ids: list[int]) -> None:
        self.messages: list[SentMessage] = []
        self.refused_channels: set[int] = set()
        self.deleted: list[int] = []
        self.guild_ids: set[int] | None = set()
        self.deleted_channels: set[int] = set()
        self._web = fake_web
        self._next_id = 1000
        for channel_id in channel_ids:
            self._add_channel(channel_id)
        fake_web.handle(f'{_API}/users/@me/guilds', self._list_guilds)

    def in_channel(self, channel_id: int) -> list[SentMessage]:
        return [m for m in self.messages if m.channel_id == channel_id]

    def delete_message(self, message: SentMessage) -> None:
        self._web.remove(_message_url(message.channel_id, message.id))

    async def _list_guilds(self, request: web.BaseRequest) -> web.Response:
        """List the bot's Discord servers, or fail if they aren't set"""
        if self.guild_ids is None:
            return web.json_response({'code': 0, 'message': 'Refused'},
                                     status=403)
        after = int(request.query.get('after', 0))
        return web.json_response([
            {'id': str(i), 'name': 'server', 'icon': None, 'features': [],
             'owner': False, 'permissions': '0',
             'approximate_member_count': 1, 'approximate_presence_count': 1}
            for i in sorted(self.guild_ids) if i > after])

    def _add_channel(self, channel_id: int) -> None:
        async def post(request: web.BaseRequest) -> web.Response:
            if channel_id in self.refused_channels:
                return web.json_response({'code': 50001,
                                          'message': 'Missing Access'},
                                         status=403)
            if channel_id in self.deleted_channels:
                return _unknown_channel()
            self._next_id += 1
            self._add_message(channel_id, self._next_id)
            return await self._record(request, channel_id, self._next_id)
        self._web.handle(f'{_API}/channels/{channel_id}/messages', post)

    def _add_message(self, channel_id: int, message_id: int) -> None:
        async def edit(request: web.BaseRequest) -> web.Response:
            if channel_id in self.deleted_channels:
                return _unknown_channel()
            if request.method == 'DELETE':
                self.deleted.append(message_id)
                self._web.remove(_message_url(channel_id, message_id))
                return web.Response(status=204)
            return await self._record(request, channel_id, message_id)
        self._web.handle(_message_url(channel_id, message_id), edit)

    async def _record(self, request: web.BaseRequest, channel_id: int,
                      message_id: int) -> web.Response:
        payload = _JSON_OBJECT.validate_json(await request.read())
        self.messages.append(SentMessage(
            id=message_id, channel_id=channel_id,
            is_edit=request.method == 'PATCH', payload=payload))
        return _message_response(channel_id, message_id)

def _unknown_channel() -> web.Response:
    return web.json_response({'code': 10003, 'message': 'Unknown Channel'},
                             status=404)

def _message_url(channel_id: int, message_id: int) -> str:
    return f'{_API}/channels/{channel_id}/messages/{message_id}'

def _message_response(channel_id: int, message_id: int) -> web.Response:
    message = _JSON_OBJECT.validate_json(fixture('discord/message.json'))
    return web.json_response({**message, 'id': str(message_id),
                              'channel_id': str(channel_id)})
