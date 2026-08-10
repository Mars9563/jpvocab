"""PNG -> optimized JPEG, via ImageMagick.

ComfyUI's PNG is the generation *source*: reproducible from the seed, kept on
disk, and never shipped. The JPEG is the delivery artifact — it is what goes
into the .apkg, because a deck of 10,000 512x512 stickers is dominated by its
media and flat-shaded vector art compresses far better as JPEG than PNG.

The conversion is exactly the one requested:

    magick <source>.png -quality 95 <dest>.jpg

Nothing else is passed. ImageMagick already disables chroma subsampling at
quality >= 90 (4:4:4), which is the setting that matters here: these images are
saturated flat colour against white with hard black outlines, and 4:2:0 would
smear exactly those edges.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import config


class OptimizeError(RuntimeError):
    pass


def magick_available(binary: str = None) -> bool:
    return shutil.which(binary or config.MAGICK_BIN) is not None


def magick_version(binary: str = None) -> str:
    try:
        out = subprocess.run([binary or config.MAGICK_BIN, "-version"],
                             capture_output=True, text=True, timeout=15)
        return out.stdout.strip().splitlines()[0] if out.stdout else "?"
    except Exception:
        return "?"


def sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_jpeg(src: str | Path, dest: str | Path, quality: int = None,
            binary: str = None) -> dict:
    """Convert one validated PNG. Returns sizes and digests for the record.

    Raises OptimizeError on any failure — the caller treats that as a failed
    image rather than shipping a note with a missing media file.
    """
    src, dest = Path(src), Path(dest)
    quality = config.JPEG_QUALITY if quality is None else quality
    binary = binary or config.MAGICK_BIN
    if not src.exists():
        raise OptimizeError(f"source {src} does not exist")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [binary, str(src), "-quality", str(quality), str(dest)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise OptimizeError(
            f"'{binary}' not found on PATH — install ImageMagick, or set JPVOCAB_MAGICK"
        ) from None
    except subprocess.TimeoutExpired:
        raise OptimizeError(f"{binary} timed out converting {src.name}") from None
    if out.returncode != 0:
        raise OptimizeError(
            f"{binary} failed on {src.name}: {(out.stderr or out.stdout).strip()[:200]}")
    if not dest.exists() or dest.stat().st_size == 0:
        raise OptimizeError(f"{binary} reported success but {dest} is missing or empty")
    if not is_jpeg(dest):
        raise OptimizeError(f"{dest.name} is not a JPEG")
    return {
        "source_bytes": src.stat().st_size,
        "media_bytes": dest.stat().st_size,
        "source_sha256": sha256(src),
        "media_sha256": sha256(dest),
    }


JPEG_SOI = b"\xff\xd8\xff"


def is_jpeg(path: str | Path) -> bool:
    """Signature check plus a terminating EOI marker, which is what catches a
    conversion that died halfway through."""
    p = Path(path)
    try:
        if p.stat().st_size < 125:
            return False
        with open(p, "rb") as f:
            if f.read(3) != JPEG_SOI:
                return False
            f.seek(-2, 2)
            return f.read(2) == b"\xff\xd9"
    except OSError:
        return False


def jpeg_size(path: str | Path) -> tuple[int, int]:
    """(width, height) from the first SOF marker. No dependencies."""
    p = Path(path)
    with open(p, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise OptimizeError(f"{p.name} is not a JPEG")
        while True:
            marker = f.read(2)
            if len(marker) < 2 or marker[0] != 0xFF:
                raise OptimizeError(f"{p.name}: no frame header found")
            code = marker[1]
            length = int.from_bytes(f.read(2), "big")
            # SOF0..SOF15, excluding the non-frame markers DHT/JPG/DAC
            if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
                f.read(1)                     # sample precision
                height = int.from_bytes(f.read(2), "big")
                width = int.from_bytes(f.read(2), "big")
                return width, height
            f.seek(length - 2, 1)
