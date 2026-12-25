import pytest

from kzkitty.dns import (InvalidAddressError, is_hostname, parse_address,
                         resolve_address)
from tests.fake_dns import fake_dns

@pytest.mark.parametrize(('address', 'expected'), [
    ('kz.example.com', ('kz.example.com', 27015)),
    ('kz.example.com:', ('kz.example.com', 27015)),
    ('kz.example.com:27016', ('kz.example.com', 27016)),
    ('8.8.8.8:14018', ('8.8.8.8', 14018)),
])
def test_parse_address(address: str, expected: tuple[str, int]) -> None:
    assert parse_address(address) == expected

@pytest.mark.parametrize('address', [
    '', ':27015', 'kz example', 'kz;quit', 'kz.example.com\n',
    'kz.example.com:x', 'kz.example.com:-1', 'kz.example.com:٢٧', '::1',
])
def test_parse_address_rejects(address: str) -> None:
    with pytest.raises(InvalidAddressError):
        parse_address(address)

@pytest.mark.parametrize(('host', 'expected'), [
    ('eu.kz-example.com', True),
    ('8.8.8.8', True),
    ('kz;quit', False),
    ('kz.example.com\n', False),
    ('', False),
])
def test_is_hostname(host: str, expected: bool) -> None:
    assert is_hostname(host) is expected

async def test_resolve_address() -> None:
    fake_dns().hosts['kz.example.com'] = '8.8.8.8'
    assert await resolve_address('kz.example.com', 27016) == ('8.8.8.8', 27016)
    assert await resolve_address('8.8.4.4', 27015) == ('8.8.4.4', 27015)

@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.1', '192.168.1.1',
                                '169.254.169.254', '100.64.0.1'])
async def test_resolve_address_rejects_private(ip: str) -> None:
    fake_dns().hosts['kz.example.com'] = ip
    for host in ('kz.example.com', ip):
        with pytest.raises(InvalidAddressError):
            await resolve_address(host, 27015)

async def test_resolve_address_unknown_name() -> None:
    with pytest.raises(InvalidAddressError):
        await resolve_address('missing.example.com', 27015)
