from __future__ import annotations

import mimetypes
from pathlib import Path

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"PK\x03\x04", "application/zip"),
    (b"\xd0\xcf\x11\xe0", "application/msword"),
    (b"ID3", "audio/mpeg"),
    (b"OggS", "audio/ogg"),
    (b"RIFF", "audio/wav"),
)


def sniff_mime(head: bytes, filename: str | None = None) -> str:
    for magic, mime in _MAGIC:
        if head.startswith(magic):
            if mime == "application/zip" and filename:
                guessed = mimetypes.guess_type(filename)[0]
                if guessed in {
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    "application/epub+zip",
                }:
                    return guessed
            return mime
    if filename:
        guessed = mimetypes.guess_type(filename)[0]
        if guessed:
            return guessed
    return "application/octet-stream"


def sniff_path(path: Path) -> str:
    with path.open("rb") as fh:
        return sniff_mime(fh.read(64), path.name)
