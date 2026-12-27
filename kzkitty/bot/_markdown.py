"""Showing names from outside kzkitty in Discord's markdown"""

import re

_special = re.compile(r'([\\*_~`|\[\]<>#/.-])')
# Line breaks, control characters, and text direction overrides
_control = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]+')
_scheme = re.compile(r'(?:https?)?[:\uff1a]+/{2,}', re.IGNORECASE)

def _clean(text: str) -> str:
    return _control.sub(' ', text).strip()

def escape(text: str) -> str:
    """Escape text so that Discord shows it as is.

    This doesn't work in the text of a link, where Discord shows the
    backslashes.
    """
    return _special.sub(r'\\\1', _clean(text))

def link(text: str, url: str) -> str:
    """Link to a URL, with any text.

    Characters that would end the link early or change how its text looks are
    replaced by similar ones, since they can't be escaped there.
    """
    # Discord doesn't make a link if its text has a URL.
    text = _scheme.sub('', _clean(text))
    text = text.replace('](', '\uff3d(').replace('||', '\u2223\u2223')
    text = text.translate({ord('*'): '\u2217', ord('~'): '\u223c',
                           ord('`'): '\u02cb'})
    return f'[{text}]({url})'
