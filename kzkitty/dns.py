import asyncio
import ipaddress
import re
import socket

_match_hostname = re.compile(r'[A-Za-z0-9.-]+').fullmatch

class InvalidAddressError(Exception):
    pass

def is_hostname(host: str) -> bool:
    return _match_hostname(host) is not None

async def resolve_address(host: str, port: int, allow_private: bool=False
                          ) -> tuple[str, int]:
    loop = asyncio.get_running_loop()
    try:
        addrinfo = await loop.getaddrinfo(host, port, family=socket.AF_INET,
                                          type=socket.SOCK_DGRAM)
    except (socket.gaierror, UnicodeError) as e:
        raise InvalidAddressError from e
    if not addrinfo:
        raise InvalidAddressError
    addr = addrinfo[0]
    if len(addr) != 5:
        raise InvalidAddressError
    ip_addr = addr[4][:2][0]
    if not isinstance(ip_addr, str):
        raise InvalidAddressError
    ip = ipaddress.ip_address(ip_addr)
    if not allow_private and not ip.is_global:
        raise InvalidAddressError
    return ip_addr, port

def parse_address(address: str) -> tuple[str, int]:
    parts = address.split(':', 1)
    if len(parts) == 2:
        host, portstr = parts
        portstr = portstr or '27015'
        if not portstr.isascii() or not portstr.isdecimal():
            raise InvalidAddressError
        port = int(portstr)
    else:
        host, port = address, 27015
    if not is_hostname(host):
        raise InvalidAddressError
    return host, port
