from tortoise import migrations
from tortoise.migrations import operations as ops
import functools
from json import dumps, loads
from kzkitty.models import Game, Mode, QueryFailure
from tortoise.fields.base import OnDelete
from tortoise import fields

class Migration(migrations.Migration):
    initial = True

    operations = [
        ops.CreateModel(
            name='APIStatus',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('game', fields.CharEnumField(unique=True, description='CSGO: CSGO\nCS2: CS2', enum_type=Game, max_length=4)),
                ('is_up', fields.BooleanField()),
                ('checked_at', fields.DatetimeField(auto_now=False, auto_now_add=False)),
            ],
            options={'table': 'apistatus', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='AlertSettings',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('server_id', fields.BigIntField(unique=True)),
                ('channel_id', fields.BigIntField()),
                ('ping_user_id', fields.BigIntField(null=True)),
                ('ping_role_id', fields.BigIntField(null=True)),
            ],
            options={'table': 'alertsettings', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='Course',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('name', fields.CharField(max_length=255)),
                ('course_id', fields.IntField()),
                ('map_id', fields.IntField()),
                ('tier', fields.IntField(null=True)),
                ('pro_tier', fields.IntField(null=True)),
                ('vnl_tier', fields.IntField(null=True)),
                ('vnl_pro_tier', fields.IntField(null=True)),
            ],
            options={'table': 'course', 'app': 'models', 'unique_together': (('course_id', 'map_id'),), 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='Map',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('name', fields.CharField(max_length=255)),
                ('map_id', fields.IntField()),
                ('is_cs2', fields.BooleanField()),
                ('tier', fields.IntField(null=True)),
                ('pro_tier', fields.IntField(null=True)),
                ('vnl_tier', fields.IntField(null=True)),
                ('vnl_pro_tier', fields.IntField(null=True)),
                ('skz_possible', fields.BooleanField(null=True)),
            ],
            options={'table': 'map', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='MissingDiscordServer',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('server_id', fields.BigIntField(unique=True)),
                ('since', fields.DatetimeField(auto_now=False, auto_now_add=False)),
            ],
            options={'table': 'missingdiscordserver', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='Player',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('user_id', fields.BigIntField(unique=True)),
                ('steamid64', fields.BigIntField()),
                ('mode', fields.CharEnumField(default=Mode.KZT, description='KZT: KZT\nSKZ: SKZ\nVNL: VNL (CSGO)\nCKZ: CKZ\nVNL2: VNL (CS2)', enum_type=Mode, max_length=10)),
            ],
            options={'table': 'player', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='ServerMessage',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('channel_id', fields.BigIntField()),
                ('message_id', fields.BigIntField(null=True)),
            ],
            options={'table': 'servermessage', 'app': 'models', 'pk_attr': 'id'},
            bases=['Model'],
        ),
        ops.CreateModel(
            name='Server',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('name', fields.CharField(max_length=255)),
                ('address', fields.CharField(max_length=255)),
                ('game', fields.CharEnumField(description='CSGO: CSGO\nCS2: CS2', enum_type=Game, max_length=4)),
                ('preferred_mode', fields.CharEnumField(null=True, description='KZT: KZT\nSKZ: SKZ\nVNL: VNL (CSGO)\nCKZ: CKZ\nVNL2: VNL (CS2)', enum_type=Mode, max_length=10)),
                ('location', fields.CharField(max_length=255)),
                ('server_id', fields.BigIntField()),
                ('messages', fields.ManyToManyField( # pyright: ignore[reportUnknownMemberType]
                    'models.ServerMessage', unique=True, db_constraint=True, through='server_servermessage', forward_key='servermessage_id', backward_key='server_id', related_name='servers', on_delete=OnDelete.CASCADE)),
                ('is_default', fields.BooleanField(default=False)),
                ('failure_count', fields.IntField(default=0)),
                ('last_failure', fields.CharEnumField(null=True, description='INVALID_ADDRESS: invalid address\nTIMED_OUT: timed out\nFAILED: failed', enum_type=QueryFailure, max_length=15)),
                ('last_query', fields.JSONField(null=True, encoder=functools.partial(dumps, separators=(',', ':')), decoder=loads)),
                ('cs2_server_id', fields.IntField(null=True)),
                ('api_down_since', fields.DatetimeField(null=True, auto_now=False, auto_now_add=False)),
            ],
            options={'table': 'server', 'app': 'models', 'unique_together': (('address', 'server_id'),), 'pk_attr': 'id'},
            bases=['Model'],
        ),
    ]
