"""Config for the tortoise command"""

import os

from kzkitty.models import db_config

TORTOISE_ORM = db_config(os.environ['KZKITTY_DB'])
