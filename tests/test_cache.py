"""Keeping and sharing results"""

import asyncio

import pytest

from kzkitty.cache import TTLCache

class _Source:
    """Counts up with every fetch, once allowed to"""

    def __init__(self) -> None:
        self.count = 0
        self.ready = asyncio.Event()
        self.ready.set()

    async def fetch(self) -> int:
        self.count += 1
        count = self.count
        await self.ready.wait()
        return count

    async def fail(self) -> int:
        await self.fetch()
        raise ValueError('failed')

async def test_keeps_result_until_it_expires() -> None:
    cache: TTLCache[str, int] = TTLCache(0.1)
    source = _Source()
    assert await cache.get('a', source.fetch) == 1
    assert await cache.get('a', source.fetch) == 1
    assert await cache.get('b', source.fetch) == 2
    await asyncio.sleep(0.2)
    assert await cache.get('a', source.fetch) == 3

async def test_shares_fetch_in_progress() -> None:
    cache: TTLCache[str, int] = TTLCache(60)
    source = _Source()
    source.ready.clear()
    tasks = [asyncio.create_task(cache.get('a', source.fetch))
             for _ in range(3)]
    await asyncio.sleep(0)
    tasks[0].cancel()
    await asyncio.sleep(0)
    source.ready.set()
    assert await asyncio.gather(*tasks[1:]) == [1, 1]
    assert tasks[0].cancelled()

async def test_raises_to_all_callers_and_tries_again() -> None:
    cache: TTLCache[str, int] = TTLCache(60)
    source = _Source()
    results = await asyncio.gather(cache.get('a', source.fail),
                                   cache.get('a', source.fail),
                                   return_exceptions=True)
    assert [type(r) for r in results] == [ValueError, ValueError]
    assert source.count == 1
    with pytest.raises(ValueError, match='failed'):
        await cache.get('a', source.fail)
    assert await cache.get('a', source.fetch) == 3
