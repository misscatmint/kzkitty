"""Keeping and sharing results"""

import asyncio

from kzkitty.cache import ttl_cache

class _Source:
    """Counts up with every call, once allowed to"""

    def __init__(self) -> None:
        self.count = 0
        self.ready = asyncio.Event()
        self.ready.set()

    async def fetch(self, _name: str) -> int:
        self.count += 1
        count = self.count
        await self.ready.wait()
        return count

    async def fail_once(self, name: str) -> int:
        count = await self.fetch(name)
        if count == 1:
            raise ValueError('failed')
        return count

    @ttl_cache(60)
    async def cached_fetch(self, name: str) -> int:
        return await self.fetch(name)

async def test_keeps_result_until_it_expires() -> None:
    fetch = ttl_cache(0.1)(_Source().fetch)
    assert await fetch('a') == 1
    assert await fetch('a') == 1
    assert await fetch('b') == 2
    await asyncio.sleep(0.2)
    assert await fetch('a') == 3

async def test_keeps_results_of_each_instance() -> None:
    first, second = _Source(), _Source()
    assert await first.cached_fetch('a') == 1
    assert await first.cached_fetch('b') == 2
    assert await second.cached_fetch('b') == 1
    assert await first.cached_fetch('b') == 2

async def test_shares_call_in_progress() -> None:
    source = _Source()
    source.ready.clear()
    tasks = [asyncio.create_task(source.cached_fetch('a'))
             for _ in range(3)]
    await asyncio.sleep(0)
    tasks[0].cancel()
    await asyncio.sleep(0)
    source.ready.set()
    assert await asyncio.gather(*tasks[1:]) == [1, 1]
    assert tasks[0].cancelled()

async def test_raises_to_all_callers_and_tries_again() -> None:
    source = _Source()
    fetch = ttl_cache(60)(source.fail_once)
    results = await asyncio.gather(fetch('a'), fetch('a'),
                                   return_exceptions=True)
    assert [type(r) for r in results] == [ValueError, ValueError]
    assert source.count == 1
    assert await fetch('a') == 2
