"""The bot as a REST bot, sent the signed requests that Discord would send"""

import asyncio
import json
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, TYPE_CHECKING, cast
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping

from aiohttp import ClientSession, web
from arc import RESTClient
from arc.utils import LimiterHook
from hikari import CommandType, RESTBot
from nacl.signing import SigningKey
from pydantic import JsonValue, TypeAdapter

from kzkitty.api.a2s import init_a2s
from kzkitty.api.kz import close_api, init_api
from kzkitty.bot import _setup # pyright: ignore[reportPrivateUsage]
from kzkitty.models import APIStatus, Game
from tests.db import migrated_db
from tests.discord import texts
from tests.web import FakeWeb, fixture, run_fake_web

GUILD_ID = 7

COMMAND = 2
AUTOCOMPLETE = 4

MESSAGE = 4
DEFERRED = 5

_EPHEMERAL = 64

# The base64 part has to be a user ID.
# ruff: ignore[hardcoded-password-string]
_TOKEN = 'MTIzNDU2Nzg5MDEyMzQ1Njc4.x.y'

_API = 'https://discord.com/api/v10'

_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])

@dataclass
class User:
    """A Discord user in the test server"""
    id: int
    name: str

    def user_payload(self) -> dict[str, JsonValue]:
        """The user, as in an interaction"""
        return {'id': str(self.id), 'username': self.name,
                'discriminator': '0', 'avatar': None, 'global_name': None}

    def member_payload(self) -> dict[str, JsonValue]:
        """The user's membership, without the user"""
        return {'roles': [], 'joined_at': '2026-01-01T00:00:00+00:00',
                'deaf': False, 'mute': False, 'permissions': '0', 'flags': 0}

@dataclass
class Role:
    """A role in the test server"""
    id: int
    is_mentionable: bool

    def payload(self) -> dict[str, JsonValue]:
        """The role, as in an interaction"""
        return {'id': str(self.id), 'name': 'role', 'color': 0,
                'colors': {'primary_color': 0, 'secondary_color': None,
                           'tertiary_color': None},
                'hoist': False, 'icon': None, 'unicode_emoji': None,
                'position': 1, 'permissions': '0', 'managed': False,
                'mentionable': self.is_mentionable, 'flags': 0}

CALLER = User(42, 'caller')
OTHER = User(43, 'other')

@dataclass
class Reply:
    """A response or follow-up message, as the bot sent it"""
    type: int
    data: dict[str, JsonValue]

    @property
    def text(self) -> str:
        """The content of the message and its components"""
        return '\n'.join(texts(self.data))

    @property
    def ephemeral(self) -> bool:
        """Whether only the caller sees the message"""
        flags = self.data.get('flags', 0)
        assert isinstance(flags, int)
        return bool(flags & _EPHEMERAL)

def _options(options: Mapping[str, str | int] | None
             ) -> list[dict[str, JsonValue]]:
    """Command options with Discord's type numbers"""
    return [{'name': k, 'value': v,
             'type': 5 if isinstance(v, bool) else
                     4 if isinstance(v, int) else 3}
            for k, v in (options or {}).items()]

def _reply(status: int, body: bytes) -> Reply:
    assert status == 200, body
    response = _OBJECT.validate_json(body)
    kind = response['type']
    assert isinstance(kind, int)
    return Reply(kind, _OBJECT.validate_python(response.get('data', {})))

@dataclass
class Bot:
    """A running bot and the services it talks to"""
    web: FakeWeb
    session: ClientSession
    url: str
    key: SigningKey
    in_dm: bool = False

    async def post(self, kind: int, command: str,
                   options: list[dict[str, JsonValue]],
                   player: User | None=None, interaction: str='one',
                   signed: bool=True, subcommand: str | None=None,
                   channel_id: int | None=None,
                   ping: User | Role | None=None) -> tuple[int, bytes]:
        """Send an interaction from the caller, and get the HTTP response"""
        data: dict[str, JsonValue] = {'id': '1', 'name': command, 'type': 1}
        if player is not None:
            options = [*options, {'name': 'player', 'type': 6,
                                  'value': str(player.id)}]
            resolved: dict[str, JsonValue] = {
                'users': {str(player.id): player.user_payload()}}
            if not self.in_dm:
                resolved['members'] = {str(player.id): player.member_payload()}
            data['resolved'] = resolved
        if channel_id is not None:
            options = [*options, {'name': 'channel', 'type': 7,
                                  'value': str(channel_id)}]
            entities: dict[str, JsonValue] = {'channels': {str(channel_id): {
                'id': str(channel_id), 'name': 'status', 'type': 0,
                'permissions': '0', 'parent_id': None}}}
            if ping is not None:
                options = [*options, {'name': 'ping', 'type': 9,
                                      'value': str(ping.id)}]
            if isinstance(ping, User):
                entities['users'] = {str(ping.id): ping.user_payload()}
                entities['members'] = {str(ping.id): ping.member_payload()}
            elif ping is not None:
                entities['roles'] = {str(ping.id): ping.payload()}
            data['resolved'] = entities
        if subcommand is not None:
            options = [{'name': subcommand, 'type': 1, 'options': [*options]}]
        data['options'] = [*options]
        place: dict[str, JsonValue]
        if self.in_dm:
            place = {'channel': {'id': '3', 'type': 1},
                     'user': CALLER.user_payload(), 'context': 1,
                     'authorizing_integration_owners': {'0': '0'}}
        else:
            place = {'channel': {'id': '3', 'type': 0},
                     'guild_id': str(GUILD_ID),
                     'member': {**CALLER.member_payload(),
                                'user': CALLER.user_payload()},
                     'context': 0,
                     'authorizing_integration_owners': {'0': str(GUILD_ID)}}
        body = json.dumps({
            'id': '2', 'application_id': '1', 'type': kind, 'data': data,
            'token': interaction, 'version': 1, 'channel_id': '3',
            'locale': 'en-US', 'app_permissions': '0', 'entitlements': [],
            'attachment_size_limit': 1, **place}).encode()
        timestamp = str(int(time.time()))
        signature = self.key.sign(timestamp.encode() + body).signature.hex()
        headers = {'Content-Type': 'application/json',
                   'X-Signature-Ed25519': signature if signed else '0' * 128,
                   'X-Signature-Timestamp': timestamp}
        async with (asyncio.timeout(10),
                    self.session.post(self.url, data=body,
                                      headers=headers) as response):
            return response.status, await response.read()

    async def command(self, name: str,
                      options: Mapping[str, str | int] | None=None,
                      player: User | None=None,
                      interaction: str='one') -> Reply:
        """Run a slash command, and get the bot's first response"""
        status, body = await self.post(COMMAND, name, _options(options),
                                       player, interaction)
        return _reply(status, body)

    async def setup(self, subcommand: str,
                    options: Mapping[str, str | int] | None=None,
                    channel_id: int | None=None,
                    ping: User | Role | None=None) -> Reply:
        """Run a /setup command, and get the bot's first response"""
        return _reply(*await self.post(COMMAND, 'setup', _options(options),
                                       subcommand=subcommand,
                                       channel_id=channel_id, ping=ping))

    async def autocomplete(self, command: str, focused: str, value: str,
                           options: Mapping[str, str] | None=None
                           ) -> list[str]:
        """Get the values of the choices offered for a partly typed option"""
        choices = await self.autocomplete_choices(command, focused, value,
                                                  options)
        return list(choices.values())

    async def autocomplete_choices(self, command: str, focused: str,
                                   value: str,
                                   options: Mapping[str, str] | None=None
                                   ) -> dict[str, str]:
        """Get the names and values of the choices for a partly typed option"""
        payload: list[dict[str, JsonValue]] = [
            {'name': k, 'type': 3, 'value': v}
            for k, v in (options or {}).items()]
        payload.append({'name': focused, 'type': 3, 'value': value,
                        'focused': True})
        status, body = await self.post(AUTOCOMPLETE, command, payload)
        assert status == 200, body
        response: dict[str, dict[str, list[dict[str, str]]]] = json.loads(body)
        return {choice['name']: choice['value']
                for choice in response['data']['choices']}

    def followups(self, interaction: str='one', status: int=200
                  ) -> asyncio.Queue[Reply]:
        """Collect an interaction's follow-ups, answering with a status"""
        replies: asyncio.Queue[Reply] = asyncio.Queue()

        async def execute(request: web.BaseRequest) -> web.Response:
            data = _OBJECT.validate_json(await request.read())
            replies.put_nowait(Reply(MESSAGE, data))
            if status != 200:
                return web.json_response({'code': 0, 'message': 'Refused'},
                                         status=status)
            return web.Response(text=fixture('discord/message.json'),
                                content_type='application/json')

        self.web.handle(f'{_API}/webhooks/1/{interaction}', execute)
        return replies

def _serve_startup(fake_web: FakeWeb) -> None:
    """Answer what the bot requests when it starts"""
    owner = CALLER.user_payload()
    fake_web.respond_json(f'{_API}/oauth2/applications/@me', {
        'id': '1', 'name': 'kzkitty', 'description': '', 'icon': None,
        'bot_public': True, 'bot_require_code_grant': False,
        'verify_key': '00', 'flags': 0, 'owner': owner, 'team': None,
        'approximate_guild_count': 1, 'approximate_user_install_count': 0,
        'approximate_user_authorization_count': 0,
        'integration_types_config': {}, 'redirect_uris': [],
        'event_webhooks_status': 1, 'event_webhooks_types': []})
    fake_web.respond(f'{_API}/applications/1/commands', '[]')
    fake_web.respond(f'{_API}/users/@me/guilds', '[]')
    fake_web.respond('https://api.cs2kz.org/maps', '{"values": []}')
    for url in ('https://kztimerglobal.com/api/v2.0/maps',
                'https://kztimerglobal.com/api/v2.0/record_filters',
                'https://vnlkz.com/api/maps'):
        fake_web.respond(url, '[]')

def _reset_cooldowns(client: RESTClient) -> None:
    """Forget the caller's use of commands, which outlive a client"""
    ctx = cast('Any', SimpleNamespace(author=CALLER))
    for command in client.walk_commands(CommandType.SLASH):
        for hook in command.hooks:
            if isinstance(hook, LimiterHook):
                hook.reset(ctx) # pyright: ignore[reportUnknownMemberType]

@asynccontextmanager
async def run_bot(public_url: str | None=None) -> AsyncGenerator[Bot]:
    """Run the bot with an empty database"""
    async with (run_fake_web() as fake_web, ClientSession() as session,
                migrated_db() as db_url):
        _serve_startup(fake_web)
        key = SigningKey.generate()
        rest_bot = RESTBot(_TOKEN, banner=None,
                           suppress_optimization_warning=True,
                           public_key=bytes(key.verify_key))
        client = RESTClient(rest_bot)
        _setup(client, db_url, 24, 1, 10, 10, 1, public_url)
        _reset_cooldowns(client)
        # The startup hook keeps this client, which may query local servers.
        init_a2s(timeout=0.2, allow_private=True)
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{listener.getsockname()[1]}/'
        await rest_bot.start(socket=listener, check_for_updates=False)
        # The first refresh saves these, and leaves the APIs' statuses cached.
        async with asyncio.timeout(10):
            while await APIStatus.all().count() < len(Game):
                await asyncio.sleep(0.01)
        await close_api()
        init_api(timeout=10)
        try:
            yield Bot(fake_web, session, url, key)
        finally:
            # The bot leaves its refresh loops to end with the process.
            loops = [t for t in asyncio.all_tasks()
                     if '_loopy_loop' in repr(t.get_coro())]
            for loop in loops:
                loop.cancel()
            await asyncio.wait(loops)
            await rest_bot.close()
