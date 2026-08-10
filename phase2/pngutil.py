"""Minimal PNG validation — no third-party image library needed.

"ComfyUI said it saved an image" is not the same as "there is a readable image
on disk" (§38). This reads the signature and the IHDR chunk, which is enough to
catch the failures that actually happen: a zero-byte file, a half-written file
from a crash, and a file that is not a PNG at all.
"""
from __future__ import annotations

import struct
from pathlib import Path

SIGNATURE = b"\x89PNG\r\n\x1a\n"


class InvalidImage(ValueError):
    pass


def read_png_size(path: str | Path) -> tuple[int, int]:
    """(width, height), or raise InvalidImage."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as e:
        raise InvalidImage(f"cannot stat {p}: {e}") from None
    if size < 33:                        # signature + IHDR is 33 bytes minimum
        raise InvalidImage(f"{p.name} is {size} bytes — truncated or empty")
    with open(p, "rb") as f:
        if f.read(8) != SIGNATURE:
            raise InvalidImage(f"{p.name} is not a PNG")
        length, ctype = struct.unpack(">I4s", f.read(8))
        if ctype != b"IHDR":
            raise InvalidImage(f"{p.name} has no IHDR chunk")
        width, height = struct.unpack(">II", f.read(8))
    if width <= 0 or height <= 0:
        raise InvalidImage(f"{p.name} reports a {width}x{height} image")
    return width, height


def is_valid(path: str | Path) -> bool:
    try:
        read_png_size(path)
        return True
    except InvalidImage:
        return False
