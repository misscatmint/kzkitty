"""An event loop that answers DNS lookups from a table"""

import asyncio
import ipaddress
import socket
from typing import Any, override

import uvloop

class FakeDNSLoop(uvloop.Loop):
    """Resolves names from hosts, and fails to resolve any others.

    Names in https_ports resolve to a local server's port, so that code using
    real HTTPS URLs connects to it instead.
    """

    def __init__(self) -> None:
        super().__init__()
        self.hosts: dict[str, str] = {}
        self.https_ports: dict[str, int] = {}
        self.lookups: list[str] = []

    @override
    async def getaddrinfo(self, host: str | bytes | None,
                          port: str | bytes | int | None, *, family: int=0,
                          type: int=0, proto: int=0, flags: int=0
                          ) -> list[Any]:
        name = host.decode() if isinstance(host, bytes) else host
        if name in self.https_ports:
            name, port = '127.0.0.1', self.https_ports[name]
        elif name is not None and not _is_ip(name):
            self.lookups.append(name)
            if name not in self.hosts:
                raise socket.gaierror(socket.EAI_NONAME,
                                      f'{name} is not in the fake DNS')
            name = self.hosts[name]
        return await super().getaddrinfo(name, port, family=family, type=type,
                                         proto=proto, flags=flags)

def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True

def fake_dns() -> FakeDNSLoop:
    """Get the running test's fake DNS"""
    loop = asyncio.get_running_loop()
    assert isinstance(loop, FakeDNSLoop)
    return loop
