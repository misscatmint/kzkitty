"""The sidecar's website"""

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kzkitty.sidecar import make_app

# The base64 part has to be a user ID.
_TOKEN = 'MTIzNDU2Nzg5MDEyMzQ1Njc4.x.y' # ruff: ignore[hardcoded-password-string]

async def test_front_page_redirects_to_the_install_link() -> None:
    async with TestClient(TestServer(make_app(_TOKEN))) as client:
        response = await client.get('/', allow_redirects=False)
        assert response.status == 302
        assert response.headers['Location'] == (
            'https://discord.com/oauth2/authorize?client_id=123456789012345678')

@pytest.mark.parametrize(('path', 'title'), [
    ('/privacy', 'Privacy policy'),
    ('/terms', 'Terms of service'),
])
async def test_pages(path: str, title: str) -> None:
    async with TestClient(TestServer(make_app(_TOKEN))) as client:
        response = await client.get(path)
        assert response.status == 200
        assert response.content_type == 'text/html'
        assert f'<h1>{title}</h1>' in await response.text()
