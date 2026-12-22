"""HTTPS setup shared by the lookups (MusicBrainz, Wikipedia, Last.fm, Spotify, web pages)."""
from __future__ import annotations

import functools
import ssl


@functools.lru_cache(maxsize=None)
def ssl_context() -> ssl.SSLContext:
    """python.org builds on macOS ship without CA certs; use certifi's bundle when present (built once)."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()
