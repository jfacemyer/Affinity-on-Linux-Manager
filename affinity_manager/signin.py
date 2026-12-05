"""Sign-in help (decision 18): the manual fallback for the Canva sign-in.

Signing in opens the browser; when it is done there, the browser hands an
affinity:// link to the Default prefix's handler, which passes it to the
running Affinity. When that handoff does not arrive (another prefix is the
Default, a browser that asks first and was told no, a handler that is not
installed), the link can be pasted here and is handed to this prefix's
Affinity the same way: its own launch command with the link as argument.

The link is a short-lived credential: never logged, only its length.
"""

from __future__ import annotations

import urllib.parse

SCHEME = "affinity://"


def extract(pasted: str | None) -> str | None:
    """The affinity:// link from a pasted browser address or link, else None.

    Takes the link itself, or the page address carrying it in its url=
    parameter."""
    text = (pasted or "").strip()
    if not text:
        return None
    if text.startswith(SCHEME):
        url = text
    else:
        try:
            values = urllib.parse.parse_qs(urllib.parse.urlparse(text).query).get("url")
        except ValueError:
            return None
        if not values:
            return None
        url = values[0]
    if not url.startswith(SCHEME) or not 20 < len(url) < 8192:
        return None
    return url
