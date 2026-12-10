"""
What the ST7789 needs from an image, without any hardware: the orientation and the pixels in RGB565.

The canvas is drawn in the LOGICAL orientation of the screen (for example 240x280 when it is used in portrait, or 280x240
when the case puts it in landscape). The panel itself has one NATIVE orientation (240 wide, 280 tall), so the image is
turned by `rotation` degrees (counterclockwise, as PIL does: 0, 90, 180 or 270) on its way to it.

Only a rectangle may change from one frame to the next, so everything here works on a region: the crop is turned and
converted, never the whole image.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

ROTATIONS = (0, 90, 180, 270)

_TRANSPOSE = {
    90: Image.Transpose.ROTATE_90,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_270,
}


def validate_rotation(rotation: int) -> int:
    rotation = int(rotation)
    if rotation not in ROTATIONS:
        raise ValueError(f"The rotation of the LCD must be one of {ROTATIONS}, got {rotation}.")
    return rotation


def native_size(logical_size: tuple[int, int], rotation: int) -> tuple[int, int]:
    """ The size of the image once it is turned. """
    width, height = logical_size
    return (height, width) if validate_rotation(rotation) in (90, 270) else (width, height)


def rotate_box(box: tuple[int, int, int, int], logical_size: tuple[int, int], rotation: int) -> tuple[int, int, int, int]:
    """
    Where a rectangle (left, top, right, bottom) of the logical image ends up in the native one.
    The right and bottom edges are excluded, as in PIL.
    """
    left, top, right, bottom = box
    width, height = logical_size
    rotation = validate_rotation(rotation)
    if rotation == 0:
        return left, top, right, bottom
    if rotation == 90:
        return top, width - right, bottom, width - left
    if rotation == 180:
        return width - right, height - bottom, width - left, height - top
    return height - bottom, left, height - top, right


def to_native(image: Image.Image, rotation: int, region: tuple[int, int, int, int] | None = None) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """
    The part of the image that has to be written, already in the orientation of the panel, and where it goes there.

    Args:
        image: The whole logical image.
        rotation: 0, 90, 180 or 270 degrees, counterclockwise.
        region: (left, top, right, bottom) of the logical image that changed. None: all of it.

    Returns:
        (the image to write, its box in the native screen).
    """
    logical_size = image.size
    if region is None:
        region = (0, 0, logical_size[0], logical_size[1])
    left, top, right, bottom = region
    # A region outside the image is cut to it, and an empty one is nothing to write.
    left, top = max(0, left), max(0, top)
    right, bottom = min(logical_size[0], right), min(logical_size[1], bottom)
    if right <= left or bottom <= top:
        raise ValueError(f"The region {region} has nothing inside an image of {logical_size}.")

    piece = image if (left, top, right, bottom) == (0, 0, logical_size[0], logical_size[1]) else image.crop((left, top, right, bottom))
    rotation = validate_rotation(rotation)
    if rotation != 0:
        piece = piece.transpose(_TRANSPOSE[rotation])
    return piece, rotate_box((left, top, right, bottom), logical_size, rotation)


def rgb565_bytes(image: Image.Image) -> bytes:
    """ The pixels as the panel takes them: 16 bits per pixel, red first (5 bits), then green (6) and blue (5), big endian. """
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")
    pixels = np.asarray(image)
    red = pixels[..., 0].astype(np.uint16)
    green = pixels[..., 1].astype(np.uint16)
    blue = pixels[..., 2].astype(np.uint16)
    value = ((red & 0xF8) << 8) | ((green & 0xFC) << 3) | (blue >> 3)
    return value.astype(">u2").tobytes()
