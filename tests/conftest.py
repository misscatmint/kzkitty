import inspect
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable

import pytest
import uvloop

from kzkitty.bot._lookup import (
    _find_map, # pyright: ignore[reportPrivateUsage]
)
from kzkitty.cache import ttl_cache
from tests.fake_dns import FakeDNSLoop

def pytest_asyncio_loop_factories(item: pytest.Item
                                  ) -> dict[str, Callable[
                                      [], asyncio.AbstractEventLoop]]:
    """Run tests on uvloop, with real DNS only for the live tests"""
    if item.path.is_relative_to(item.config.rootpath / 'tests' / 'live'):
        return {'uvloop': uvloop.new_event_loop}
    return {'uvloop': FakeDNSLoop}

@pytest.fixture(autouse=True)
def _forget_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep maps found in one test out of the next"""
    monkeypatch.setattr('kzkitty.bot._lookup._find_map',
                        ttl_cache(60)(inspect.unwrap(_find_map)))
