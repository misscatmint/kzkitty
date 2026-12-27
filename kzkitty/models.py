from enum import StrEnum
from typing import TYPE_CHECKING, Any
if TYPE_CHECKING:
    from datetime import datetime

from tortoise import Model, Tortoise, fields
from tortoise.migrations.api import migrate

if TYPE_CHECKING:
    from kzkitty.api.a2s import QueryServerData

class Type(StrEnum):
    TP = 'TP'
    PRO = 'PRO'
    ANY = 'any'

class Mode(StrEnum):
    KZT = 'KZT'
    SKZ = 'SKZ'
    VNL = 'VNL (CSGO)'
    CKZ = 'CKZ'
    VNL2 = 'VNL (CS2)'

class Map(Model):
    name = fields.CharField(max_length=255)
    map_id = fields.IntField()
    is_cs2 = fields.BooleanField()
    tier = fields.IntField(null=True)
    pro_tier = fields.IntField(null=True)
    vnl_tier = fields.IntField(null=True)
    vnl_pro_tier = fields.IntField(null=True)
    skz_possible = fields.BooleanField(null=True)

class Course(Model):
    name = fields.CharField(max_length=255)
    course_id = fields.IntField()
    map_id = fields.IntField()
    tier = fields.IntField(null=True)
    pro_tier = fields.IntField(null=True)
    vnl_tier = fields.IntField(null=True)
    vnl_pro_tier = fields.IntField(null=True)
    state: fields.Field[str | None] = (
        fields.CharField(max_length=255, null=True))
    vnl_state: fields.Field[str | None] = (
        fields.CharField(max_length=255, null=True))

    class Meta: # pyright: ignore # pyrefly: ignore # ty: ignore
        unique_together = ('course_id', 'map_id')

class Mapper(Model):
    """Someone who made a map's course.

    The course is a CS2 map's course_id, or in CS:GO, a bonus number (or 0 for
    the main course). A course's main mapper has the lowest ID.
    """
    map_id = fields.IntField()
    is_cs2 = fields.BooleanField()
    course_id = fields.IntField()
    name = fields.CharField(max_length=255)
    steamid64: fields.Field[int | None] = fields.BigIntField(null=True)

    class Meta: # pyright: ignore # pyrefly: ignore # ty: ignore
        indexes = (('map_id', 'is_cs2'),)

class Player(Model):
    user_id: fields.Field[int] = fields.BigIntField(unique=True)
    steamid64: fields.Field[int] = fields.BigIntField()
    mode = fields.CharEnumField(Mode, default=Mode.KZT)

class Game(StrEnum):
    CSGO = 'CSGO'
    CS2 = 'CS2'

class QueryFailure(StrEnum):
    INVALID_ADDRESS = 'invalid address'
    TIMED_OUT = 'timed out'
    FAILED = 'failed'

class ServerMessage(Model):
    channel_id: fields.Field[int] = fields.BigIntField()
    message_id: fields.Field[int | None] = fields.BigIntField(null=True)
    servers: fields.ManyToManyRelation[Server]

class Server(Model):
    name = fields.CharField(max_length=255)
    address = fields.CharField(max_length=255)
    game = fields.CharEnumField(Game)
    preferred_mode = fields.CharEnumField(Mode, null=True)
    location = fields.CharField(max_length=255)
    server_id: fields.Field[int] = fields.BigIntField()
    messages: fields.ManyToManyRelation[ServerMessage] = (
        fields.ManyToManyField( # pyright: ignore[reportUnknownMemberType]
            'models.ServerMessage', related_name='servers'))
    is_default = fields.BooleanField(default=False)
    failure_count = fields.IntField(default=0)
    last_failure = fields.CharEnumField(QueryFailure, null=True)
    last_query: fields.JSONField[QueryServerData | None] = (
        fields.JSONField(null=True))
    cs2_server_id: fields.Field[int | None] = fields.IntField(null=True)
    api_down_since: fields.Field[datetime | None] = (
        fields.DatetimeField(null=True))

    class Meta: # pyright: ignore # pyrefly: ignore # ty: ignore
        unique_together = ('address', 'server_id')

class AlertSettings(Model):
    server_id: fields.Field[int] = fields.BigIntField(unique=True)
    channel_id: fields.Field[int] = fields.BigIntField()
    ping_user_id: fields.Field[int | None] = fields.BigIntField(null=True)
    ping_role_id: fields.Field[int | None] = fields.BigIntField(null=True)

class MissingDiscordServer(Model):
    server_id: fields.Field[int] = fields.BigIntField(unique=True)
    since = fields.DatetimeField()

class APIStatus(Model):
    game = fields.CharEnumField(Game, unique=True)
    is_up = fields.BooleanField()
    checked_at = fields.DatetimeField()

def db_config(db_url: str) -> dict[str, dict[str, Any]]:
    """Get the Tortoise config for a database"""
    return {'connections': {'default': db_url},
            'apps': {'models': {'models': ['kzkitty.models'],
                                'migrations': 'kzkitty.migrations',
                                'default_connection': 'default'}}}

async def migrate_db(db_url: str) -> None:
    """Apply any new migrations, creating the database if needed"""
    # Rebuilding a table would otherwise delete the rows that refer to it.
    config = db_config(f'{db_url}?foreign_keys=OFF')
    try:
        await migrate(config=config)
    finally:
        await close_db()

async def init_db(db_url: str) -> None:
    """Open a database that's already migrated"""
    await Tortoise.init(config=db_config(db_url),
                        _enable_global_fallback=True)

close_db = Tortoise.close_connections
