# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-locals,import-outside-toplevel
"""A small on-screen preview of a month page.

``cal_layout.draw_month`` draws onto :class:`PreviewCanvas` exactly as it does onto a
``adafruit_paperprint`` page; the canvas shrinks everything by ``div`` (4: a Letter page is 275x212)
into an indexed bitmap whose index is the grey value // 16. Text is too small to read at
that size, so it is drawn approximately:

* big text (the title): real glyphs of a small bitmap font (``glyph_font``, the 6x12
  built-in font), centred on where the real text goes;
* day numbers: a 3x5 digit font;
* everything else (labels, weekday names, small months): a bar as long as the text.

Header art (``image``) is shrunk keeping the darkest pixel of each block. With ``image_base``
(e.g. ``LEVELS``) its indices are offset by that, so the screen can give the drawing levels
shades of the print colour (``cal_layout.tint``) and keep the art grey.

Pure Python. On the board the bitmap is a ``displayio.Bitmap`` and rectangles are filled with
``bitmaptools.fill_region``; on CPython any object with ``bitmap[x, y] = i``, ``width`` and
``height`` works.
"""

try:
    from bitmaptools import fill_region as _fill_region
except ImportError:  # CPython
    _fill_region = None

# 3x5 digits, rows top to bottom, 3 bits each (MSB = left)
_DIGITS = (
    (7, 5, 5, 5, 7),
    (2, 6, 2, 2, 7),
    (7, 1, 7, 4, 7),
    (7, 1, 7, 1, 7),
    (5, 5, 7, 1, 1),
    (7, 4, 7, 1, 7),
    (7, 4, 7, 5, 7),
    (7, 1, 1, 2, 2),
    (7, 5, 7, 5, 7),
    (7, 5, 7, 1, 7),
)
LEVELS = 16  # palette entries: index i is grey i * 17 (0 black .. 15 white)


def grey_index(value):
    return max(0, min(LEVELS - 1, value // 16))


def bitmap_size(media, div=4):
    """``(w, h)`` of the preview bitmap for ``media`` (landscape), as :class:`PreviewCanvas`."""
    from adafruit_paperprint.page import Page

    p = Page(media, landscape=True)
    return p.width // div, p.height // div


class PreviewCanvas:
    """The canvas API of a landscape ``adafruit_paperprint`` Page (logical px), drawn ``div`` times
    smaller into ``bitmap``. ``glyph_font`` is a ``adafruit_paperprint`` font (``BuiltinFont`` or
    ``BdfFont``) used for the title. ``image_base`` is added to the indices of images.
    """

    def __init__(self, bitmap, media, glyph_font, div=4, image_base=0):
        from adafruit_paperprint.page import Page

        p = Page(media, landscape=True)
        self.width, self.height, self.dpi = p.width, p.height, p.dpi
        self.inch = p.inch
        self.bitmap = bitmap
        self.div = div
        self.font = glyph_font
        self.image_base = image_base
        self.bw = min(bitmap.width, self.width // div)
        self.bh = min(bitmap.height, self.height // div)

    def clear(self):
        self._fill(0, 0, self.bw, self.bh, LEVELS - 1)

    def _fill(self, x0, y0, x1, y1, index):
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.bw, x1), min(self.bh, y1)
        if x1 <= x0 or y1 <= y0:
            return
        if _fill_region is not None:
            _fill_region(self.bitmap, x0, y0, x1, y1, index)
            return
        b = self.bitmap
        for y in range(y0, y1):
            for x in range(x0, x1):
                b[x, y] = index

    def _box(self, x, y, w, h):
        d = self.div
        x0, y0 = x // d, y // d
        return x0, y0, max(x0 + 1, (x + w) // d), max(y0 + 1, (y + h) // d)

    def rect(self, x, y, w, h, value=0):
        x0, y0, x1, y1 = self._box(x, y, w, h)
        self._fill(x0, y0, x1, y1, grey_index(value))

    def hline(self, x, y, w, thickness=1, value=0):
        x0, y0, x1, _ = self._box(x, y, w, thickness)
        self._fill(x0, y0, x1, y0 + 1, grey_index(value))

    def vline(self, x, y, h, thickness=1, value=0):
        x0, y0, _, y1 = self._box(x, y, thickness, h)
        self._fill(x0, y0, x0 + 1, y1, grey_index(value))

    def frame(self, x, y, w, h, thickness=1, value=0):
        self.hline(x, y, w, thickness, value)
        self.hline(x, y + h - thickness, w, thickness, value)
        self.vline(x, y, h, thickness, value)
        self.vline(x + w - thickness, y, h, thickness, value)

    def image(self, x, y, w, h, row_fn):
        """A grey image, shrunk: each preview pixel takes the darkest pixel of its ``div`` x
        ``div`` block, so thin lines still show."""
        d = self.div
        x0, y0 = x // d, y // d
        pw, ph = w // d, h // d
        b = self.bitmap
        for py in range(ph):
            ty = y0 + py
            if not 0 <= ty < self.bh:
                continue
            dark = bytearray(b"\xff" * pw)
            for sy in range(py * d, py * d + d):
                row = row_fn(sy)
                for px in range(pw):
                    v = min(row[px * d : px * d + d])
                    if v < dark[px]:
                        dark[px] = v
            base = self.image_base
            for px in range(pw):
                if 0 <= x0 + px < self.bw:
                    b[x0 + px, ty] = base + grey_index(dark[px])

    def text(
        self, x, y, s, font, scale=1, value=0, max_width=None
    ):  # pylint: disable=unused-argument
        """Draw ``s`` approximately (see the module docstring). Returns the real advance
        width and line height, as ``Page.text`` does."""
        d = self.div
        w = font.text_width(s) * scale
        h = font.line_height * scale
        index = grey_index(value)
        if h >= 12 * d and self.font is not None:  # title-sized: real glyphs, centred
            gw = self.font.text_width(s)
            self._glyphs(
                (x + w // 2) // d - gw // 2,
                (y + h // 2) // d - self.font.line_height // 2,
                s,
                index,
            )
        elif s.isdigit() and h >= 5 * d:  # day numbers
            self._digits(x // d + 1, y // d + 1, s, index)
        else:  # a bar where the text is
            x0, y0, x1, _ = self._box(x, y, w, h)
            ty = y0 + max(1, h // d // 3)
            self._fill(x0, ty, x1, ty + max(1, h // d // 3), index)
        return w, h

    def _digits(self, x, y, s, index):
        b = self.bitmap
        for ch in s:
            rows = _DIGITS[ord(ch) - 48]
            for r, bits in enumerate(rows):
                for c in range(3):
                    if (
                        bits >> (2 - c) & 1
                        and 0 <= x + c < self.bw
                        and 0 <= y + r < self.bh
                    ):
                        b[x + c, y + r] = index
            x += 4

    def _glyphs(self, x, y, s, index):
        f = self.font
        b = self.bitmap
        for ch in s:
            g = f.glyphs.get(ord(ch)) or f.glyphs.get(63)
            if g is None:
                continue
            top = y + f.ascent - g.dy - g.height
            for r, bits in enumerate(g.rows):
                py = top + r
                if not bits or not 0 <= py < self.bh:
                    continue
                for c in range(g.width):
                    px = x + g.dx + c
                    if bits >> (g.width - 1 - c) & 1 and 0 <= px < self.bw:
                        b[px, py] = index
            x += g.advance


def cell_at(geometry, div, px, py):
    """The ``(row, col)`` of the grid cell under preview pixel ``(px, py)``, or ``None``."""
    x, y = px * div, py * div
    g = geometry
    if not (
        g.grid_x <= x < g.grid_x + g.grid_w and g.grid_y <= y < g.grid_y + g.grid_h
    ):
        return None
    return (y - g.grid_y) // g.row_h, (x - g.grid_x) // g.cell_w


def cell_rect(geometry, div, row, col):
    """The preview pixel box ``(x, y, w, h)`` of grid cell ``(row, col)``, including its grid
    lines: the inverse of :func:`cell_at` (a day cursor is drawn on it)."""
    x, y, w, h = geometry.cell(row, col)
    x0, y0 = x // div, y // div
    return x0, y0, (x + w) // div - x0 + 1, (y + h) // div - y0 + 1
