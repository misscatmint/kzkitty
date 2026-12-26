"""Names in Discord's markdown"""

import pytest

from kzkitty.bot._markdown import escape, link

_URL = 'https://example.com'

@pytest.mark.parametrize(('text', 'expected'), [
    ('Kitty 猫 🐱', 'Kitty 猫 🐱'),
    ('[free skins](https://x)', r'\[free skins\](https:\/\/x)'),
    ('_a_ *b* ~~c~~ ||d|| `e`',
     r'\_a\_ \*b\* \~\~c\~\~ \|\|d\|\| \`e\`'),
    (r'¯\_(ツ)_/¯', r'¯\\\_(ツ)\_\/¯'),
    ('<@1>', r'\<@1\>'),
    ('# a', r'\# a'),
    ('1. a', r'1\. a'),
    ('a\n## b\r\nc\u202ed\n', r'a \#\# b c d'),
])
def test_escape(text: str, expected: str) -> None:
    assert escape(text) == expected

@pytest.mark.parametrize(('text', 'expected'), [
    ('Kitty 猫 🐱', 'Kitty 猫 🐱'),
    ('[KZ] snake_case | cat', '[KZ] snake_case | cat'),
    ('x](https://bad) [y', 'x\uff3d(bad) [y'),
    ('x]\n(https://bad) [y', 'x] (bad) [y'),
    ('*a* ~~b~~', '\u2217a\u2217 \u223c\u223cb\u223c\u223c'),
    ('||c|| `d`', '\u2223\u2223c\u2223\u2223 \u02cbd\u02cb'),
    ('HTTPS://evil.example', 'evil.example'),
    ('https\uff1a//evil.example', 'evil.example'),
    (':https:////evil.example', ':evil.example'),
    ('a\nb\u202ec', 'a b c'),
])
def test_link(text: str, expected: str) -> None:
    assert link(text, _URL) == f'[{expected}]({_URL})'
