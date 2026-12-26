import asyncio
from functools import partial
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

class TTLCache[K, V]:
    """Keeps results for a number of seconds.

    Callers asking for the same key at once share one fetch. Exceptions are
    raised to all of them, but not kept.
    """

    def __init__(self, ttl: float) -> None:
        self._ttl = ttl
        self._tasks: dict[K, asyncio.Task[V]] = {}

    async def get(self, key: K, fetch: Callable[[], Coroutine[Any, Any, V]]
                  ) -> V:
        """Get the result for a key, fetching it if there isn't one"""
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.create_task(fetch())
            self._tasks[key] = task
            task.add_done_callback(partial(self._finish, key))
        # One caller giving up shouldn't cancel the fetch for the others.
        return await asyncio.shield(task)

    def _finish(self, key: K, task: asyncio.Task[V]) -> None:
        if task.cancelled() or task.exception() is not None:
            del self._tasks[key]
        else:
            loop = asyncio.get_running_loop()
            loop.call_later(self._ttl, self._tasks.pop, key)
