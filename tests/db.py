"""Temporary databases with the tables set up by the migrations"""

from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from kzkitty.models import close_db, init_db, migrate_db

@asynccontextmanager
async def migrated_db() -> AsyncGenerator[str]:
    """Create an empty database, and get its URL"""
    with TemporaryDirectory() as path:
        db_url = f'sqlite://{path}/kzkitty.db'
        await migrate_db(db_url)
        yield db_url

@asynccontextmanager
async def open_db() -> AsyncGenerator[None]:
    """Create and open an empty database"""
    async with migrated_db() as db_url:
        await init_db(db_url)
        try:
            yield
        finally:
            await close_db()
