from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable

    import pytest

import uvloop

from tests.fake_dns import FakeDNSLoop

def pytest_asyncio_loop_factories(item: pytest.Item
                                  ) -> dict[str, Callable[
                                      [], asyncio.AbstractEventLoop]]:
    """Run tests on uvloop, with real DNS only for the live tests"""
    if item.path.is_relative_to(item.config.rootpath / 'tests' / 'live'):
        return {'uvloop': uvloop.new_event_loop}
    return {'uvloop': FakeDNSLoop}
