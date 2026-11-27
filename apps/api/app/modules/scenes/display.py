"""WEB-R2 display layers of a V2.1 scene: the OPERATIONAL map (trinary palette) and the RAW
raster, each FULLY decoded and checked pixel-for-pixel against the scene's own navigation image.

A display layer is presentation only: it never replaces the navigation PGM/YAML, never enters the
scene digest and never decides traversability. The check guarantees the browser shows exactly the
grid the vehicle navigates on (same size, same origin, same cell classes) — no edited or foreign
picture can be attached to a scene.

Classification is the ROS map_server trinary rule (negate / occupied_thresh / free_thresh) on the
8-bit grey value, done with a 256-entry lookup table (bytes.translate, no numpy dependency).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

from PIL import Image

from app.modules.scenes.navmap import PGM_HEADER, NavMapError

FREE, OCCUPIED, UNKNOWN = 0, 1, 2
CLASS_NAMES = {FREE: "free", OCCUPIED: "occupied", UNKNOWN: "unknown"}
KINDS = ("OPERATIONAL", "RAW")
DISPLAY_MAX_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True)
class Grey:
    width: int
    height: int
    maxval: int
    data: bytes  # row-major, top row first, one byte per cell


def nav_grey(image: bytes, fmt: str) -> Grey:
    """Decode the stored navigation image (already validated at import) to 8-bit grey."""
    if fmt == "pgm":
        m = PGM_HEADER.match(image)
        if not m:
            raise NavMapError("PGM_MAGIC_UNSUPPORTED")
        width, height, maxval = (int(m.group(i)) for i in (2, 3, 4))
        body = image[m.end() :]
        if m.group(1) == b"P5":
            return Grey(width, height, maxval, bytes(body[: width * height]))
        tokens = re.sub(rb"#[^\n]*", b" ", body).split()
        return Grey(width, height, maxval, bytes(int(t) for t in tokens[: width * height]))
    with Image.open(io.BytesIO(image)) as im:
        im.load()
        grey = im.convert("L")
        return Grey(grey.width, grey.height, 255, grey.tobytes())


def class_table(maxval: int, negate: int, occupied: float, free: float) -> bytes:
    table = bytearray(256)
    for value in range(256):
        v = min(value, maxval)
        p = v / maxval if negate else (maxval - v) / maxval
        table[value] = OCCUPIED if p > occupied else FREE if p < free else UNKNOWN
    return bytes(table)


def classify(grey: Grey, negate: int, occupied: float, free: float) -> bytes:
    return grey.data.translate(class_table(grey.maxval, negate, occupied, free))


def class_counts(classes: bytes) -> dict[str, int]:
    return {name: classes.count(bytes([code])) for code, name in CLASS_NAMES.items()}


def _decode_png(data: bytes) -> Image.Image:
    if len(data) > DISPLAY_MAX_BYTES:
        raise NavMapError("DISPLAY_LAYER_TOO_LARGE", str(len(data)))
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise NavMapError("DISPLAY_LAYER_NOT_PNG")
    try:
        im = Image.open(io.BytesIO(data))
        if im.format != "PNG":
            raise NavMapError("DISPLAY_LAYER_NOT_PNG")
        im.load()
    except NavMapError:
        raise
    except Exception as exc:  # truncated / corrupt / decompression bomb
        raise NavMapError("DISPLAY_LAYER_DECODE_FAILED", type(exc).__name__) from exc
    return im


def verify_operational(data: bytes, grey: Grey, classes: bytes) -> dict[str, list[int]]:
    """OPERATIONAL = exactly one colour per trinary class, three distinct colours, same grid.
    Returns the palette {free|occupied|unknown: [r,g,b]} actually used."""
    im = _decode_png(data)
    if (im.width, im.height) != (grey.width, grey.height):
        raise NavMapError(
            "DISPLAY_LAYER_SIZE_MISMATCH", f"{im.width}x{im.height} != {grey.width}x{grey.height}"
        )
    if im.mode not in ("RGB", "RGBA", "P", "L"):
        raise NavMapError("DISPLAY_LAYER_MODE_UNSUPPORTED", im.mode)
    rgb = im.convert("RGB")
    channels = [band.tobytes() for band in rgb.split()]
    palette: dict[str, list[int]] = {}
    for code, name in CLASS_NAMES.items():
        index = classes.find(bytes([code]))
        if index >= 0:
            palette[name] = [channels[0][index], channels[1][index], channels[2][index]]
    colours = [tuple(c) for c in palette.values()]
    if len(set(colours)) != len(colours):
        raise NavMapError("DISPLAY_LAYER_CLASSES_NOT_DISTINCT")
    for band, channel in enumerate(channels):
        table = bytearray(256)
        for code, name in CLASS_NAMES.items():
            if name in palette:
                table[code] = palette[name][band]
        if classes.translate(bytes(table)) != channel:
            raise NavMapError("DISPLAY_LAYER_PIXELS_MISMATCH", f"channel {band}")
    return palette


def verify_raw(data: bytes, grey: Grey) -> None:
    """RAW = the navigation grey values themselves (8-bit, lossless), same grid."""
    im = _decode_png(data)
    if (im.width, im.height) != (grey.width, grey.height):
        raise NavMapError(
            "DISPLAY_LAYER_SIZE_MISMATCH", f"{im.width}x{im.height} != {grey.width}x{grey.height}"
        )
    if im.mode != "L":
        raise NavMapError("DISPLAY_LAYER_MODE_UNSUPPORTED", im.mode)
    if im.tobytes() != grey.data:
        raise NavMapError("DISPLAY_LAYER_PIXELS_MISMATCH", "raw grey")
