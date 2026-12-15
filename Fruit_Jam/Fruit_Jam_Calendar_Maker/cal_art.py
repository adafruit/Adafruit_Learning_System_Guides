# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-locals
"""Header art for the calendar pages: small BMP pictures printed in the title band.

Pure Python that runs unchanged on CircuitPython and CPython (no displayio): the page is
printed by ``adafruit_paperprint``.

* :class:`Art` reads a BMP's header when made, and its pixels only when :meth:`Art.pixels` is
  called, scaled down (never up) to fit a box, reading only the rows it keeps. Results are
  cached per size, so the 12 pages of a job decode the file once.
* Uncompressed BMPs only: 1, 4 and 8 bits with a palette, 24 or 32 bits. 1-bit art 105 px
  tall fills the title band exactly with the built-in font.

The app prints one picture, ``art/blinka.bmp``, when its Art checkbox is on.
"""


def _u16(b, i):
    return b[i] | b[i + 1] << 8


def _u32(b, i):
    return b[i] | b[i + 1] << 8 | b[i + 2] << 16 | b[i + 3] << 24


def _s32(b, i):
    v = _u32(b, i)
    return v - (1 << 32) if v & 0x80000000 else v


def _grey(b, g, r):
    return (r * 77 + g * 150 + b * 29) >> 8


class Art:
    """One BMP file. ``width`` and ``height`` are its own size, in pixels (100 dpi on the
    page). Raises ``ValueError`` for a file it can't read."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(54)
            if len(head) < 54 or head[:2] != b"BM":
                raise ValueError("not a BMP file")
            self.offset = _u32(head, 10)
            hsize = _u32(head, 14)
            if hsize < 40:
                raise ValueError("old BMP header (OS/2) not supported")
            self.width = _s32(head, 18)
            h = _s32(head, 22)
            self.bottom_up = h > 0
            self.height = abs(h)
            self.bits = _u16(head, 28)
            compression = _u32(head, 30)
            colors = _u32(head, 46)
            # 3 (bitfields) is how 32-bit BMPs often say "BGRA": fine for 32 bits
            if compression not in (0, 3) or (compression == 3 and self.bits != 32):
                raise ValueError("compressed BMP not supported")
            if self.bits not in (1, 4, 8, 24, 32):
                raise ValueError("%d-bit BMP not supported" % self.bits)
            if self.width <= 0 or self.height <= 0:
                raise ValueError("empty BMP")
            self.palette = None
            if self.bits <= 8:
                n = colors or 1 << self.bits
                f.seek(14 + hsize)
                pal = f.read(4 * n)
                self.palette = bytes(
                    [
                        _grey(pal[4 * i], pal[4 * i + 1], pal[4 * i + 2])
                        for i in range(len(pal) // 4)
                    ]
                )
        self.stride = (self.width * self.bits + 31) // 32 * 4
        self._cache = {}

    def size_for(self, max_w, max_h):
        """``(w, h)`` the art is drawn at in a ``max_w`` x ``max_h`` box: its own size, or
        smaller with the same shape when it doesn't fit (never bigger)."""
        w, h = self.width, self.height
        if w > max_w:
            w, h = max_w, max(1, h * max_w // w)
        if h > max_h:
            w, h = max(1, w * max_h // h), max_h
        return max(0, w), max(0, h)

    def pixels(self, w, h):
        """The art as ``w * h`` grey bytes, rows top to bottom (nearest-pixel scaling)."""
        key = (w, h)
        data = self._cache.get(key)
        if data is not None:
            return data
        out = bytearray(w * h)
        cols = [x * self.width // w for x in range(w)]
        bits = self.bits
        pal = self.palette
        with open(self.path, "rb") as f:
            for y in range(h):
                sy = y * self.height // h
                if self.bottom_up:
                    sy = self.height - 1 - sy
                f.seek(self.offset + sy * self.stride)
                row = f.read(self.stride)
                o = y * w
                if bits == 1:
                    for x, sx in enumerate(cols):
                        out[o + x] = pal[row[sx >> 3] >> (7 - (sx & 7)) & 1]
                elif bits == 4:
                    for x, sx in enumerate(cols):
                        out[o + x] = pal[row[sx >> 1] >> (0 if sx & 1 else 4) & 15]
                elif bits == 8:
                    for x, sx in enumerate(cols):
                        out[o + x] = pal[row[sx]]
                else:
                    n = bits // 8
                    for x, sx in enumerate(cols):
                        i = sx * n
                        out[o + x] = _grey(row[i], row[i + 1], row[i + 2])
        data = bytes(out)
        self._cache = {key: data}  # only the latest size: pages all use the same one
        return data
