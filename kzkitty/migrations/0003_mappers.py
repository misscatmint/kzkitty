from tortoise import migrations
from tortoise.migrations import operations as ops
from tortoise import fields
from tortoise.indexes import Index

class Migration(migrations.Migration):
    dependencies = [('models', '0002_course_state')]

    initial = False

    operations = [
        ops.CreateModel(
            name='Mapper',
            fields=[
                ('id', fields.IntField(generated=True, primary_key=True, unique=True, db_index=True)),
                ('map_id', fields.IntField()),
                ('is_cs2', fields.BooleanField()),
                ('course_id', fields.IntField()),
                ('name', fields.CharField(max_length=255)),
                ('steamid64', fields.BigIntField(null=True)),
            ],
            options={'table': 'mapper', 'app': 'models', 'indexes': [Index(fields=['map_id', 'is_cs2'])], 'pk_attr': 'id', 'table_description': "Someone who made a map's course."},
            bases=['Model'],
        ),
    ]
