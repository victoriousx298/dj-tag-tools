"""Open an MP3's ID3 tag for writing, keeping its ID3v2 version."""
from __future__ import annotations


def open_id3(path) -> tuple:
    """(tags, version to save with: 3 or 4, text encoding for new frames). A file without a tag gets an empty v2.3 one."""
    from mutagen.id3 import ID3, ID3NoHeaderError
    try:
        tags = ID3(str(path))
        version = tags.version[1] if tags.version[1] in (3, 4) else 3
    except ID3NoHeaderError:
        tags, version = ID3(), 3
    return tags, version, 3 if version == 4 else 1
