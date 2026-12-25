"""Setup for the tests that use the real services"""

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from kzkitty.api.a2s import close_a2s, init_a2s
from kzkitty.api.kz import close_api, init_api
from kzkitty.api.steam import close_steam, init_steam
from kzkitty.models import close_db, init_db

@asynccontextmanager
async def run_clients() -> AsyncGenerator[None]:
    """Set up kzkitty's clients with an empty database"""
    init_api(timeout=10)
    init_steam(timeout=10)
    init_a2s(timeout=5)
    await init_db('sqlite://:memory:')
    try:
        yield
    finally:
        await close_db()
        await close_a2s()
        await close_steam()
        await close_api()
