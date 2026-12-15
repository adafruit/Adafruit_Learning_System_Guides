# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-locals,import-outside-toplevel,dangerous-default-value
"""Calendar Maker layout: one month per landscape page, drawn on a "canvas".

Pure Python that runs unchanged on CircuitPython and CPython. The layout only calls

* ``canvas.width``, ``canvas.height`` (logical px) and ``canvas.inch(v)``;
* ``canvas.rect(x, y, w, h, value)``, ``canvas.hline(x, y, w)``, ``canvas.vline(x, y, h)``;
* ``canvas.text(x, y, s, font, scale=1, value=...)`` (top of the line at ``y``);
* ``canvas.image(x, y, w, h, row_fn)`` (grey rows; only when there is header art),

so a ``adafruit_paperprint.page.Page`` prints it, and a smaller canvas can show it on screen
or record it. Fonts are anything with ``text_width(s)``, ``ascent`` and
``line_height`` (``adafruit_paperprint.font.BdfFont``), one per role in ``ROLES``; every size
is taken from the canvas and the fonts, never from constants, so A4 and other dpi values work too.

Page: a title band with the month and year between small calendars of the
previous and next months (and the month's notes, e.g. "Black History Month", under the title),
a dark weekday bar, then a grid of weeks that fills the rest of the
page. Each cell has the day number at the top left and the day's labels below it, wrapped to
the cell; labels that don't fit end in "+N more". Days of the neighboring months are gray.
With ``weekend_shading`` the Saturday and Sunday columns get a light gray fill. Optional
header art (``cal_art.Art``, e.g. Blinka) goes beside the title (``canvas.image``).

Colour: the layout draws in grey levels (``STYLE``). :class:`InkCanvas` turns each level
into a shade of one "ink" colour (:func:`tint`: 0 is the ink, 255 white), so the grid and
text print in that color with the same light/dark balance as in black; the header art keeps
its own grays.
"""

import cal_model

ROLES = ("title", "day", "label", "head", "mini", "minihead")

DIGITS = "0123456789"
_MONTHS = (
    "January February March April May June July August September October "
    "November December"
)
_WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday"

# The characters each role needs, so a font file loads only those glyphs (see load_fonts).
# Labels are printable ASCII; anything else prints as "?". "head" also draws the month notes
# under the title, so it needs every label character too.
_ASCII = "".join(chr(c) for c in range(32, 127))
ROLE_CHARS = {
    "title": _MONTHS + " " + DIGITS,
    "day": DIGITS,
    "label": _ASCII,
    "head": _ASCII,
    "mini": DIGITS + "MTWFS",
    "minihead": _MONTHS + " " + DIGITS,
}

# Gray values (0 = black, 255 = white). The label kinds are cal_model.year_entries() kinds.
STYLE = {
    "special": 0,
    "federal": 0,
    "observance": 0,
    "fun": 0,
    "more": 0,  # the "+N more" line
    "note": 0,  # month notes under the title
    "other_month": 170,  # day numbers of the neighboring months
    "bar": 60,  # weekday bar (names in white)
    "mini_head": 90,  # weekday initials of the small calendars
    "grid": 0,
    "weekend": 235,  # weekend column fill when weekend_shading is on (light enough that
    # it prints as an even fine dot and text on it stays clear)
}

WEEKEND = (5, 6)  # Saturday, Sunday (cal_model numbering: Monday = 0 .. Sunday = 6)

# Sizes, in inches.
MARGIN = 0.4  # page edge to content (printers can't print right up to the edge)
MINI_W = 1.5  # small calendar width
BAR_GAP = 0.08  # title band to weekday bar
CELL_PAD = 0.06  # cell edge to text
LABEL_GAP = 0.04  # day number to first label
NOTE_GAP = 0.04  # title to month notes
MINI_GAP = 0.15  # small calendars to month notes (each side)
ELLIPSIS = "..."
NOTE_SEP = " / "  # between month notes on one line
ART_GAP = 0.2  # header art to the title
ART_MAX_W = 2.0  # widest header art (it is fitted to the title band's height)
ART_SIDE = "right"  # which side of the title the art goes ("left" or "right")


def tint(ink, value):
    """The ``(r, g, b)`` that grey level ``value`` (0 .. 255) becomes for ``ink`` (an
    ``(r, g, b)``): ``value`` / 255 of the way from the ink to white. Black ink gives the grey
    itself."""
    return tuple(c + (255 - c) * value // 255 for c in ink)


class InkCanvas:
    """Draws on ``canvas`` (a colour ``Page``) with every grey level turned into a shade of
    ``ink`` (:func:`tint`). Images go through unchanged (grey)."""

    def __init__(self, canvas, ink):
        self.canvas = canvas
        self.ink = tuple(ink)
        self.width, self.height = canvas.width, canvas.height
        self.inch = canvas.inch
        self._shades = {}

    def shade(self, value):
        c = self._shades.get(value)
        if c is None:
            c = self._shades[value] = tint(self.ink, value)
        return c

    def rect(self, x, y, w, h, value=0):
        self.canvas.rect(x, y, w, h, self.shade(value))

    def hline(self, x, y, w, thickness=1, value=0):
        self.canvas.hline(x, y, w, thickness, self.shade(value))

    def vline(self, x, y, h, thickness=1, value=0):
        self.canvas.vline(x, y, h, thickness, self.shade(value))

    def text(self, x, y, s, font, scale=1, value=0, max_width=None):
        return self.canvas.text(x, y, s, font, scale, self.shade(value), max_width)

    def image(self, x, y, w, h, row_fn):
        self.canvas.image(x, y, w, h, row_fn)


def wrap(text, font, width):
    """Split ``text`` into lines no wider than ``width``. Breaks at spaces; a word wider than
    the line is broken between characters."""
    lines = []
    line = ""
    for word in text.split(" "):
        trial = word if not line else line + " " + word
        if font.text_width(trial) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
            line = ""
        while font.text_width(word) > width and len(word) > 1:
            k = 1
            while k < len(word) and font.text_width(word[: k + 1]) <= width:
                k += 1
            lines.append(word[:k])
            word = word[k:]
        line = word
    lines.append(line)
    return lines


def ellipsize(text, font, width):
    """``text`` cut so that it plus "..." fits ``width``."""
    while text and font.text_width(text + ELLIPSIS) > width:
        text = text[:-1]
    return text.rstrip() + ELLIPSIS


def fit_labels(entries, font, width, room):
    """Lines for one day cell: ``[(line, kind), ...]``, at most ``room`` of them.

    ``entries`` are ``(label, kind)`` in print order. When they don't all fit, whole labels
    are kept in that order, skipping any that would not fit so a shorter later one still can;
    the ones left out are counted in a last line "+N more" (kind ``"more"``). A first label too
    long for the cell on its own is cut and ends in "...". Each label starts on a new line.
    """
    if room <= 0 or not entries:
        return []
    blocks = [(wrap(text, font, width), kind) for text, kind in entries]
    if sum(len(b[0]) for b in blocks) <= room:
        return [(line, kind) for lines, kind in blocks for line in lines]
    out = []
    shown = 0
    n = len(blocks)
    for i, (lines, kind) in enumerate(blocks):
        # keep a line for "+N more" unless this is the last label and none was left out
        left = room - len(out) - (0 if i == n - 1 and shown == i else 1)
        if len(lines) <= left:
            out.extend((line, kind) for line in lines)
            shown += 1
        elif len(lines) > room - 1 and left > 0:  # too long for any cell: cut it
            out.extend((line, kind) for line in lines[: left - 1])
            out.append((ellipsize(lines[left - 1], font, width), kind))
            shown += 1
    if shown < n:
        out.append(("+%d more" % (len(blocks) - shown), "more"))
    return out


class Scaled:
    """``font`` drawn at the integer ``scale``: to the layout it is simply a bigger font
    (ascent, descent, line_height and text_width all scaled). Used for the board's built-in
    font (one 6x12 bitmap font for every role, see :func:`scaled_fonts`)."""

    def __init__(self, font, scale):
        self.font = font
        self.scale = scale
        self.ascent = font.ascent * scale
        self.descent = font.descent * scale
        self.line_height = font.line_height * scale

    def text_width(self, text):
        return self.font.text_width(text) * self.scale


def _text(canvas, x, y, s, font, value=0):
    """Draw one line of text, unwrapping a :class:`Scaled` font into the canvas's ``scale``."""
    if isinstance(font, Scaled):
        canvas.text(x, y, s, font.font, scale=font.scale, value=value)
    else:
        canvas.text(x, y, s, font, value=value)


def _ink_bottom(font, chars):
    """Lowest ink row of ``chars`` below the line top (glyph boxes, else the ascent)."""
    if isinstance(font, Scaled):
        return _ink_bottom(font.font, chars) * font.scale
    glyphs = getattr(font, "glyphs", None)
    if not glyphs:
        return font.ascent
    low = 0
    for ch in chars:
        g = glyphs.get(ord(ch))
        if g is not None:
            low = max(low, font.ascent - g.dy)
    return low or font.ascent


class Geometry:
    """Where everything goes on one month page (logical px). Built by :func:`geometry`."""

    def __init__(self, **kw):
        self.art = None  # set by draw_month: the art's (x, y, w, h)
        for k, v in kw.items():
            setattr(self, k, v)

    def cell(self, row, col):
        """``(x, y, w, h)`` of a grid cell, lines excluded on the left/top."""
        return (
            self.grid_x + col * self.cell_w,
            self.grid_y + row * self.row_h,
            self.cell_w,
            self.row_h,
        )


def unit(canvas):
    """Line width and small gaps: 0.01 in (1 px at 100 dpi, 2 at 150, 3 at 300)."""
    return max(1, canvas.inch(0.01))


def mini_height(fonts, u=1):
    """Height of a small month calendar: name, weekday initials, six weeks."""
    return fonts["minihead"].line_height + 2 * u + 7 * (fonts["mini"].line_height + u)


def geometry(canvas, fonts, nrows):
    """Layout of a month with ``nrows`` weeks on ``canvas``."""
    W, H = canvas.width, canvas.height
    u = unit(canvas)
    margin = canvas.inch(MARGIN)
    cell_w = (W - 2 * margin) // 7
    grid_w = cell_w * 7
    grid_x = (W - grid_w) // 2
    band_h = mini_height(fonts, u)
    bar_y = margin + band_h + canvas.inch(BAR_GAP)
    bar_h = fonts["head"].line_height + 6 * u
    grid_y = bar_y + bar_h
    row_h = (H - margin - grid_y) // nrows
    pad = canvas.inch(CELL_PAD)
    label_y = pad + _ink_bottom(fonts["day"], DIGITS) + canvas.inch(LABEL_GAP)
    room = (row_h - pad - label_y) // fonts["label"].line_height
    return Geometry(
        width=W,
        height=H,
        margin=margin,
        cell_w=cell_w,
        grid_w=grid_w,
        grid_x=grid_x,
        band_y=margin,
        band_h=band_h,
        mini_w=canvas.inch(MINI_W),
        bar_y=bar_y,
        bar_h=bar_h,
        grid_y=grid_y,
        row_h=row_h,
        rows=nrows,
        grid_h=row_h * nrows,
        pad=pad,
        label_y=label_y,
        label_room=room,
        label_w=cell_w - 2 * pad,
        unit=u,
    )


def draw_mini(canvas, x, y, w, year, month, fonts, week_start, style=STYLE):
    """A small month calendar ``w`` wide with its top-left corner at ``(x, y)``."""
    head, mini = fonts["minihead"], fonts["mini"]
    u = unit(canvas)
    name = "%s %d" % (cal_model.month_name(month), year)
    _text(canvas, x + (w - head.text_width(name)) // 2, y, name, head)
    cw = w // 7
    ty = y + head.line_height + 2 * u
    for i, s in enumerate(cal_model.weekday_names(week_start)):
        s = s[0]
        _text(
            canvas,
            x + i * cw + (cw - mini.text_width(s)) // 2,
            ty,
            s,
            mini,
            value=style["mini_head"],
        )
    ty += mini.line_height + u
    for r, week in enumerate(cal_model.month_cells(year, month, week_start)):
        for c, (cy, cm, d) in enumerate(week):
            if (cy, cm) == (year, month):
                s = str(d)
                _text(
                    canvas,
                    x + c * cw + (cw - mini.text_width(s)) // 2,
                    ty + r * (mini.line_height + u),
                    s,
                    mini,
                )


def weekday_header(fonts, week_start, width):
    """Full day names, or the three-letter ones if any full name is wider than ``width``."""
    names = cal_model.weekday_names(week_start)
    if max(fonts["head"].text_width(n) for n in names) > width:
        names = [n[:3] for n in names]
    return names


def weekend_columns(week_start):
    """Grid columns (0..6) that hold Saturday and Sunday."""
    return [c for c in range(7) if (week_start + c) % 7 in WEEKEND]


def note_lines(notes, fonts, width, height):
    """How a month's ``notes`` fit a ``width`` x ``height`` box under the title:
    ``(font, [(line, kind), ...])``. All on one line in the ``head`` font (joined by
    ``NOTE_SEP``) when that fits; else one note per line in the ``label`` font, wrapped, with
    "+N more" when they don't all fit (``fit_labels``). No notes or no room: ``[]``."""
    head = fonts["head"]
    one = NOTE_SEP.join(notes)
    if notes and head.text_width(one) <= width and head.line_height <= height:
        return head, [(one, "note")]
    label = fonts["label"]
    room = height // label.line_height if height > 0 else 0
    return label, fit_labels([(n, "note") for n in notes], label, width, room)


def art_box(canvas, g, art, title_w):
    """Where header ``art`` goes beside a title ``title_w`` wide: ``(w, h)`` it is drawn at
    (fitted to the band's height and at most ``ART_MAX_W`` wide), or ``None`` when there is no
    art or the title would no longer fit between the small calendars."""
    if art is None:
        return None
    room_w = g.grid_w - 2 * (g.mini_w + canvas.inch(MINI_GAP))
    w, h = art.size_for(canvas.inch(ART_MAX_W), g.band_h)
    if w <= 0 or h <= 0 or title_w + canvas.inch(ART_GAP) + w > room_w:
        return None
    return w, h


def draw_title(
    canvas, g, year, month, notes, fonts, style=STYLE, art=None, art_side=None
):
    """The month and year, centred in the title band between the small calendars, with the
    month ``notes`` (strings) centred under it; title and notes are centred together.

    ``art`` (a :class:`cal_art.Art`, or anything with ``size_for(max_w, max_h)`` and
    ``pixels(w, h)``) is drawn beside them on ``art_side`` (``"left"`` or ``"right"``,
    default ``ART_SIDE``), fitted to the band's height; then the title and notes are centred
    in what is left, and art plus text are centred together. Art that would crowd the title
    is left out (:func:`art_box`). Returns the art's ``(x, y, w, h)``, or ``None``."""
    title = fonts["title"]
    t = "%s %d" % (cal_model.month_name(month), year)
    tw = title.text_width(t)
    gap = canvas.inch(NOTE_GAP)
    room_w = g.grid_w - 2 * (g.mini_w + canvas.inch(MINI_GAP))
    box = art_box(canvas, g, art, tw)
    if box is not None:
        room_w -= box[0] + canvas.inch(ART_GAP)
    font, lines = note_lines(
        list(notes), fonts, room_w, g.band_h - title.line_height - gap
    )
    block = title.line_height + (gap + len(lines) * font.line_height if lines else 0)
    y = g.band_y + (g.band_h - block) // 2
    cx = g.width // 2  # the centre of the text block
    placed = None
    if box is not None:
        aw, ah = box
        text_w = max([tw] + [font.text_width(line) for line, _k in lines])
        group = text_w + canvas.inch(ART_GAP) + aw
        left = (g.width - group) // 2
        if (art_side or ART_SIDE) == "left":
            ax = left
            cx = left + aw + canvas.inch(ART_GAP) + text_w // 2
        else:
            ax = left + text_w + canvas.inch(ART_GAP)
            cx = left + text_w // 2
        ay = g.band_y + (g.band_h - ah) // 2
        data = art.pixels(aw, ah)
        canvas.image(ax, ay, aw, ah, lambda i: data[i * aw : (i + 1) * aw])
        placed = (ax, ay, aw, ah)
    _text(canvas, cx - tw // 2, y, t, title)
    y += title.line_height + gap
    for line, kind in lines:
        _text(
            canvas,
            cx - font.text_width(line) // 2,
            y,
            line,
            font,
            value=style.get(kind, 0),
        )
        y += font.line_height
    return placed


def draw_month(
    canvas,
    year,
    month,
    entries,
    fonts,
    week_start=6,
    style=STYLE,
    weekend_shading=False,
    notes=(),
    art=None,
    art_side=None,
):
    """Draw one month page. ``entries`` is ``{day: [(label, kind), ...]}`` for this month
    (``cal_model.month_labels(cal_model.year_entries(...), month)``). ``notes`` are the
    month's notes (``cal_model.month_notes(...)[month]``), printed under the title.
    ``weekend_shading`` fills the Saturday and Sunday columns with ``style["weekend"]``.
    ``art`` is a picture for the title band, beside the title (:func:`draw_title`).
    Returns the :class:`Geometry` used (``g.art`` is the art's ``(x, y, w, h)`` or ``None``).
    """
    cells = cal_model.month_cells(year, month, week_start)
    g = geometry(canvas, fonts, len(cells))

    # Title band: previous month | month and year | next month
    draw_mini(
        canvas,
        g.grid_x,
        g.band_y,
        g.mini_w,
        *cal_model.prev_month(year, month),
        fonts=fonts,
        week_start=week_start,
        style=style
    )
    draw_mini(
        canvas,
        g.grid_x + g.grid_w - g.mini_w,
        g.band_y,
        g.mini_w,
        *cal_model.next_month(year, month),
        fonts=fonts,
        week_start=week_start,
        style=style
    )
    g.art = draw_title(canvas, g, year, month, notes, fonts, style, art, art_side)

    # Weekday bar
    names = weekday_header(fonts, week_start, g.cell_w - 4 * g.unit)
    draw_bar(canvas, g, g.grid_x, g.bar_y, names, fonts, style)

    # Weekend shading, under the lines and text (a Page paints items in the order drawn)
    u = g.unit
    if weekend_shading:
        for c in weekend_columns(week_start):
            canvas.rect(
                g.grid_x + c * g.cell_w, g.grid_y, g.cell_w, g.grid_h, style["weekend"]
            )

    # Grid lines
    for r in range(1, g.rows + 1):
        canvas.hline(g.grid_x, g.grid_y + r * g.row_h, g.grid_w + u, u)
    for c in range(8):
        canvas.vline(g.grid_x + c * g.cell_w, g.grid_y, g.grid_h + u, u)

    # Cells
    for r, week in enumerate(cells):
        for c, (_cy, cm, d) in enumerate(week):
            x, y, _w, _h = g.cell(r, c)
            draw_cell(
                canvas,
                g,
                x,
                y,
                d,
                () if cm != month else entries.get(d, ()),
                fonts,
                style,
                other_month=cm != month,
            )
    return g


def draw_bar(canvas, g, x, y, names, fonts, style=STYLE):
    """The dark weekday bar: ``names`` centred in columns ``g.cell_w`` wide from ``x``."""
    head = fonts["head"]
    canvas.rect(x, y, g.cell_w * len(names), g.bar_h, style["bar"])
    for i, name in enumerate(names):
        _text(
            canvas,
            x + i * g.cell_w + (g.cell_w - head.text_width(name)) // 2,
            y + (g.bar_h - head.line_height) // 2,
            name,
            head,
            value=255,
        )


def draw_cell(canvas, g, x, y, day, entries, fonts, style=STYLE, other_month=False):
    """One day cell's text (no lines) with its top-left corner at ``(x, y)``: the day number
    and the labels that fit (``fit_labels``); a neighbouring month's day is grey, no labels.
    """
    if other_month:
        _text(
            canvas,
            x + g.pad,
            y + g.pad,
            str(day),
            fonts["day"],
            value=style["other_month"],
        )
        return
    _text(canvas, x + g.pad, y + g.pad, str(day), fonts["day"])
    label = fonts["label"]
    ly = y + g.label_y
    for line, kind in fit_labels(entries, label, g.label_w, g.label_room):
        _text(canvas, x + g.pad, ly, line, label, value=style.get(kind, 0))
        ly += label.line_height


# ---------------------------------------------------------------------------------------
# Fonts and pages (adafruit_paperprint)


# Scales for the board's built-in font (terminalio.FONT = Terminus 6x12 on the Fruit Jam) at
# 100 dpi: title 60 px tall, day numbers 24, weekday names 24, labels and small months 12.
BUILTIN_SCALES = {"title": 5, "day": 2, "label": 1, "head": 2, "mini": 1, "minihead": 1}


def scaled_fonts(font, scales=BUILTIN_SCALES):
    """``{role: font}`` using one bitmap ``font`` for every role, each at its integer scale:
    the app's default (the firmware font, no font files to ship). On the board ``font`` is
    ``adafruit_paperprint.font.BuiltinFont(terminalio.FONT)``; on CPython the same glyphs come from
    ``ter-u12n-ascii.bdf`` (``BdfFont``)."""
    return {r: font if scales[r] == 1 else Scaled(font, scales[r]) for r in ROLES}


def builtin_fonts(scales=BUILTIN_SCALES):
    """:func:`scaled_fonts` of the board's ``terminalio.FONT`` (CircuitPython only)."""
    import terminalio
    from adafruit_paperprint.font import BuiltinFont

    return scaled_fonts(BuiltinFont(terminalio.FONT), scales)


def load_fonts(fontdir, roles=ROLES):
    """``{role: BdfFont}`` from ``fontdir/<role>.bdf``, each with only its ``ROLE_CHARS``."""
    from adafruit_paperprint.font import BdfFont

    return {r: BdfFont("%s/%s.bdf" % (fontdir, r), ROLE_CHARS[r] + "?") for r in roles}


def month_pages(
    year,
    months,
    entries,
    fonts,
    week_start=6,
    media="na_letter_8.5x11in",
    style=STYLE,
    on_page=None,
    dpi=100,
    scale=3,
    weekend_shading=False,
    notes=None,
    art=None,
    art_side=None,
    ink=None,
):
    """Generator of ``adafruit_paperprint`` pages, one per month in ``months``, each built only when
    asked for (so ``urf_document(month_pages(...))`` holds one page at a time).

    ``entries`` is a ``cal_model.year_entries()`` result for ``year``, ``notes`` a
    ``cal_model.month_notes()`` one (``{month: [label, ...]}``, or ``None``).
    ``on_page(i, n, month)`` is called before each page is built (progress).
    ``weekend_shading``: see :func:`draw_month`; ``art``, ``art_side``: header art
    (:func:`draw_title`). ``dpi`` x ``scale`` is the printer resolution (300); the fonts must
    be made for ``dpi``. ``ink``: an ``(r, g, b)`` to print the grid and text in (a colour
    page, SRGB24, through :class:`InkCanvas`); ``None`` or black: a grey page (W8)."""
    from adafruit_paperprint.page import Page

    color = ink is not None and tuple(ink) != (0, 0, 0)
    months = list(months)
    for i, m in enumerate(months):
        if on_page is not None:
            on_page(i, len(months), m)
        page = Page(media, dpi=dpi, scale=scale, landscape=True, color=color)
        draw_month(
            InkCanvas(page, ink) if color else page,
            year,
            m,
            cal_model.month_labels(entries, m),
            fonts,
            week_start,
            style,
            weekend_shading,
            notes.get(m, ()) if notes else (),
            art,
            art_side,
        )
        yield page


def settings_months(settings):
    """The months chosen in ``settings["pages"]``, as a range."""
    p = settings.get("pages", {})
    a = max(1, min(12, int(p.get("from", 1))))
    b = max(a, min(12, int(p.get("to", 12))))
    return range(a, b + 1)
