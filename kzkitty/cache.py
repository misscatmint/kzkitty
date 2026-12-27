import asyncio
from functools import wraps
from typing import Any, TYPE_CHECKING, cast
if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from types import CoroutineType

class ttl_cache:
    """Keeps an async function's results for a number of seconds.

    The arguments have to be hashable. In a method, that includes self, so
    each instance has its own results.

    Callers using the same arguments at once share one call. Exceptions are
    raised to all of them, but not kept.
    """

    def __init__(self, ttl: float) -> None:
        self._ttl = ttl

    def __call__[**P, R](self, func: Callable[P, Coroutine[Any, Any, R]]
                         ) -> Callable[P, CoroutineType[Any, Any, R]]:
        tasks: dict[object, asyncio.Task[R]] = {}

        @wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            key = args, frozenset(kwargs.items())

            def finish(task: asyncio.Task[R]) -> None:
                if task.cancelled() or task.exception() is not None:
                    del tasks[key]
                else:
                    loop = asyncio.get_running_loop()
                    loop.call_later(self._ttl, tasks.pop, key)

            task = tasks.get(key)
            if task is None:
                task = asyncio.create_task(func(*args, **kwargs))
                tasks[key] = task
                task.add_done_callback(finish)
            # One caller giving up shouldn't cancel the call for the others.
            return await asyncio.shield(task)

        # Type checkers disagree on which of these an async function returns.
        return cast('Callable[P, CoroutineType[Any, Any, R]]', wrapper)
