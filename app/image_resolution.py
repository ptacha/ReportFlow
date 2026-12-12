"""Read physical image density without the decoder's display-DPI defaults."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import struct
from typing import BinaryIO
import zlib


ImageDpi = tuple[float, float]


def _tiff_resolutions(stream: BinaryIO, frame_count: int) -> tuple[ImageDpi | None, ...]:
    header = stream.read(4)
    byte_order = {b"II": "<", b"MM": ">"}.get(header[:2])
    if not byte_order or len(header) < 4:
        return ()
    version = struct.unpack(byte_order + "H", header[2:])[0]
    if version == 42:
        count_format, index_format, first_directory = "H", "I", 8
    elif version == 43 and stream.read(4) == struct.pack(byte_order + "HH", 8, 0):
        count_format, index_format, first_directory = "Q", "Q", 16
    else:
        return ()
    count = struct.Struct(byte_order + count_format)
    index = struct.Struct(byte_order + index_format)
    entry = struct.Struct(byte_order + "HH" + index_format)
    entry_size = entry.size + index.size
    offset = index.unpack(stream.read(index.size))[0]
    end = stream.seek(0, 2)
    result = []
    seen = set()
    for _ in range(frame_count):
        if not first_directory <= offset <= end - count.size or offset in seen:
            break
        seen.add(offset)
        stream.seek(offset)
        tag_count = count.unpack(stream.read(count.size))[0]
        if tag_count > 4096 or stream.tell() + tag_count * entry_size + index.size > end:
            break
        entries = stream.read(tag_count * entry_size)
        offset = index.unpack(stream.read(index.size))[0]
        resolutions = {}
        unit = 2  # The TIFF default is inches when ResolutionUnit is omitted.
        for row in range(0, len(entries), entry_size):
            tag, value_format, length = entry.unpack_from(entries, row)
            payload = entries[row + entry.size:row + entry_size]
            if (tag, value_format, length) == (296, 3, 1):
                unit = struct.unpack(byte_order + "H", payload[:2])[0]
            elif tag in (282, 283) and value_format == 5 and length == 1:
                # One rational is inline in BigTIFF and referenced in classic TIFF.
                if index.size == 4:
                    position = index.unpack(payload)[0]
                    if not first_directory <= position <= end - 8:
                        continue
                    stream.seek(position)
                    payload = stream.read(8)
                numerator, denominator = struct.unpack(byte_order + "II", payload)
                if numerator and denominator:
                    resolutions[tag] = numerator / denominator
        factor = {2: 1.0, 3: 2.54}.get(unit)
        dpi = (resolutions[282] * factor, resolutions[283] * factor) if factor and len(resolutions) == 2 else None
        result.append(dpi)
    return tuple(result)


def _exif_resolution(payload: bytes) -> ImageDpi | None:
    if payload.startswith(b"Exif\x00\x00"):
        payload = payload[6:]
    try:
        return next(iter(_tiff_resolutions(BytesIO(payload), 1)), None)
    except (OSError, OverflowError, struct.error):
        return None


def _png_resolution(stream: BinaryIO) -> ImageDpi | None:
    stream.seek(8)
    while header := stream.read(8):
        size, kind = struct.unpack(">I4s", header)
        if kind in (b"IDAT", b"IEND"):
            return None
        if kind == b"pHYs" and size == 9:
            payload = stream.read(size)
            x, y, unit = struct.unpack(">IIB", payload)
            checksum = struct.unpack(">I", stream.read(4))[0]
            if unit == 1 and x and y and checksum == zlib.crc32(kind + payload):
                return x * 0.0254, y * 0.0254
            return None
        stream.seek(size + 4, 1)
    return None


def _jpeg_resolution(stream: BinaryIO) -> ImageDpi | None:
    stream.seek(2)
    jfif = None
    exif = None
    while stream.read(1) == b"\xff":
        marker = stream.read(1)
        while marker == b"\xff":
            marker = stream.read(1)
        if marker in (b"", b"\xda", b"\xd9"):
            break
        size = struct.unpack(">H", stream.read(2))[0] - 2
        if size < 0:
            break
        if marker in (b"\xe0", b"\xe1"):
            payload = stream.read(size)
            if marker == b"\xe0" and len(payload) >= 12 and payload.startswith(b"JFIF\x00"):
                unit, x, y = struct.unpack(">BHH", payload[7:12])
                factor = {1: 1.0, 2: 2.54}.get(unit)
                if factor and x and y:
                    jfif = (x * factor, y * factor)
            elif marker == b"\xe1" and payload.startswith(b"Exif\x00\x00"):
                exif = _exif_resolution(payload) or exif
        else:
            stream.seek(size, 1)
    return exif or jfif


def _webp_resolution(stream: BinaryIO) -> ImageDpi | None:
    stream.seek(4)
    end = 8 + struct.unpack("<I", stream.read(4))[0]
    stream.seek(12)
    while stream.tell() + 8 <= end:
        kind, size = struct.unpack("<4sI", stream.read(8))
        if stream.tell() + size > end:
            break
        if kind == b"EXIF" and size <= 1_048_576:
            return _exif_resolution(stream.read(size))
        stream.seek(size + (size % 2), 1)
    return None


def image_resolutions(path: Path, frame_count: int) -> tuple[ImageDpi | None, ...]:
    """Return physical DPI by frame, leaving absent or unitless metadata unknown."""
    try:
        with path.open("rb") as stream:
            signature = stream.read(12)
            stream.seek(0)
            if signature[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
                return _tiff_resolutions(stream, frame_count)
            if signature.startswith(b"\x89PNG\r\n\x1a\n"):
                dpi = _png_resolution(stream)
            elif signature.startswith(b"\xff\xd8"):
                dpi = _jpeg_resolution(stream)
            elif signature.startswith(b"RIFF") and signature[8:12] == b"WEBP":
                dpi = _webp_resolution(stream)
            elif signature.startswith(b"BM"):
                stream.seek(14)
                if struct.unpack("<I", stream.read(4))[0] < 40:
                    return ()
                stream.seek(38)
                x, y = struct.unpack("<ii", stream.read(8))
                dpi = (x * 0.0254, y * 0.0254) if x > 0 and y > 0 else None
            else:
                return ()
    except (OSError, OverflowError, struct.error):
        return ()
    return (dpi,) * frame_count if dpi else ()
