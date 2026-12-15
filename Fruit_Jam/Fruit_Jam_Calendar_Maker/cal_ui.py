# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-lines,too-many-locals,import-outside-toplevel,broad-except
"""Calendar Maker screens for the Fruit Jam: 320x240, USB mouse and keyboard.

Screens: Main (settings), Special dates, Printer, Color (the grid and text colour), Preview,
Print (pick the months, send them).
Widgets are small and drawn with ``vectorio`` rectangles and ``bitmap_label`` text in the
built-in font, in the style of the Card Maker. All logic is in ``cal_app.App``; a screen
calls its methods and redraws.

Input:
* mouse: click a widget; the wheel scrolls the special-dates list, and on the Color screen
  changes the focused Red/Green/Blue box;
* keyboard: Tab and Down/Right move the focus forward, Up/Left back (Shift-Tab arrives as a
  plain Tab from a USB keyboard on the Fruit Jam), Enter or Space presses, typing goes into the
  focused text box (Enter or leaving the box applies it and shows any error, Esc undoes),
  Home/End jump in the special-dates list, Esc goes back one screen. So the app also works with
  no mouse.
"""

import gc
import sys
import time

import displayio
import supervisor
import terminalio
import vectorio
from adafruit_display_text.bitmap_label import Label

import cal_app
import cal_layout
from cal_display import H, W, setup_display
import cal_model
import cal_preview
import cal_print

FONT = terminalio.FONT
CW, CH = 6, 12  # built-in font cell
# True: print the full error behind a failure on the serial console (printing slows the display)
DEBUG = False

# Palette indices for the shapes
WHITE, BLACK, FIELD, FOCUS, BTN, EDGE, SEL, GREY, BAR, MARK, FOCUS_EDGE, PROGRESS = (
    range(12)
)
COLORS = (
    0xFFFFFF,
    0x000000,
    0xDDDDDD,
    0xFFDDFF,
    0xDCE8F5,
    0x4A6A8A,
    0xFFE38A,
    0x8A8A8A,
    0x2F3E4E,
    0x1B7A33,
    0xC0307A,
    0x3A8FD0,
)
PAL = displayio.Palette(len(COLORS))
for _i, _c in enumerate(COLORS):
    PAL[_i] = _c

# Keys (from sys.stdin: a USB keyboard on the Fruit Jam, or the serial console)
UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
TAB, BACKTAB, ENTER, ESC, BKSP, DEL = "tab", "backtab", "enter", "esc", "bksp", "del"
PGUP, PGDN, HOME, END = "pgup", "pgdn", "home", "end"
# After ESC. A USB keyboard on the Fruit Jam gives [H / [F for Home / End; terminals may send
# [1~ [4~ or OH OF instead. (Shift-Tab arrives as a plain Tab from a USB keyboard; [Z comes
# only from a serial terminal.)
_ESCAPES = {
    "[A": UP,
    "[B": DOWN,
    "[C": RIGHT,
    "[D": LEFT,
    "[Z": BACKTAB,
    "[3~": DEL,
    "[5~": PGUP,
    "[6~": PGDN,
    "[H": HOME,
    "[F": END,
    "[1~": HOME,
    "[4~": END,
    "OH": HOME,
    "OF": END,
}


def _escape_end(data, i):
    """``data[i]`` is ESC. The index after the escape sequence it starts, or None if it is a
    lone Esc: ``ESC [`` + parameters (digits, ``;``) + a final byte, or ``ESC O`` + a byte.
    """
    n = len(data)
    if i + 1 < n and data[i + 1] == "O":
        return i + 3 if i + 2 < n else None
    if i + 1 >= n or data[i + 1] != "[":
        return None
    j = i + 2
    while j < n and data[j] in "0123456789;":
        j += 1
    if j < n and "@" <= data[j] <= "~":
        return j + 1
    return None


def parse_keys(data):
    """Split a chunk read from stdin into keys: names above, or single printable chars.
    Escape sequences that aren't listed (Insert, F-keys ...) are dropped, not read as Esc.
    """
    keys = []
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        if c == "\x1b":
            end = _escape_end(data, i)
            if end is None:
                keys.append(ESC)
                i += 1
            else:
                name = _ESCAPES.get(data[i + 1 : end])
                if name is not None:
                    keys.append(name)
                i = end
            continue
        if c in "\r\n":
            keys.append(ENTER)
            if c == "\r" and i + 1 < n and data[i + 1] == "\n":
                i += 1
        elif c == "\t":
            keys.append(TAB)
        elif c in "\x08\x7f":
            keys.append(BKSP)
        elif " " <= c <= "~":
            keys.append(c)
        i += 1
    return keys


def rect(x, y, w, h, color):
    return vectorio.Rectangle(
        pixel_shader=PAL, width=max(1, w), height=max(1, h), x=x, y=y, color_index=color
    )


def solid(x, y, w, h, color):
    """A rectangle of any ``color`` (0xRRGGBB) with its own palette; change it with
    ``r.pixel_shader[0] = color``."""
    pal = displayio.Palette(1)
    pal[0] = color
    return vectorio.Rectangle(
        pixel_shader=pal, width=max(1, w), height=max(1, h), x=x, y=y
    )


def rgb_int(rgb):
    return rgb[0] << 16 | rgb[1] << 8 | rgb[2]


def label(text, x, y, color=0x000000, bg=None):
    lb = Label(FONT, text=text, color=color, background_color=bg)
    lb.anchor_point = (0, 0)
    lb.anchored_position = (x, y)
    return lb


def fit(text, chars):
    """``text`` cut to ``chars`` characters, ending in "~" when cut."""
    return text if len(text) <= chars else text[: max(0, chars - 1)] + "~"


def split2(text, chars):
    """``text`` as ``(first, rest)``: ``first`` up to ``chars`` characters, broken at the last
    space that fits (or hard at ``chars`` if none); ``rest`` is "" when it all fits."""
    if len(text) <= chars:
        return text, ""
    cut = text.rfind(" ", 0, chars + 1)
    if cut <= 0:
        cut = chars
    return text[:cut].rstrip(), text[cut:].lstrip()


# ---------------------------------------------------------------------------------------
# Widgets


class Widget:
    """A rectangle on a screen. Subclasses draw into ``self.group`` (local coordinates)."""

    focusable = True  # Tab stops here
    clickable = True

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.group = displayio.Group(x=x, y=y)
        self.focused = False
        self.enabled = True
        self.hidden = False  # skipped by Tab and clicks when True

    def contains(self, px, py):
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def set_focus(self, on):
        self.focused = on
        self.draw()

    def draw(self):
        pass

    def activate(self):
        """Enter/Space or a click. May return an error message for the status line."""

    # pylint: disable=unused-argument,no-self-use
    def click(self, px, py):  # screen coordinates, for widgets that care
        return self.activate()

    def key(self, k):
        """A key while focused; return True if used."""
        return False

    def blur(self):
        """Focus is leaving (commit typed text). May return an error message."""


class Text(Widget):
    focusable = False
    clickable = False

    def __init__(self, x, y, text="", color=0x000000, chars=None):
        super().__init__(x, y, (chars or len(text) or 1) * CW, CH)
        self.chars = chars
        self.lb = label(text, 0, 0, color)
        self.group.append(self.lb)

    @property
    def text(self):
        return self.lb.text

    @text.setter
    def text(self, value):
        value = fit(value, self.chars) if self.chars else value
        if value != self.lb.text:
            self.lb.text = value

    def set_color(self, color):
        self.lb.color = color


class Button(Widget):
    def __init__(self, x, y, w, text, action, h=16):
        super().__init__(x, y, w, h)
        self.action = action
        self.selected = False
        self.edge = rect(0, 0, w, h, EDGE)
        self.face = rect(1, 1, w - 2, h - 2, BTN)
        self.lb = label(text, (w - len(text) * CW) // 2, (h - CH) // 2)
        for item in (self.edge, self.face, self.lb):
            self.group.append(item)

    def set_text(self, text):
        if text != self.lb.text:
            self.lb.text = text
            self.lb.anchored_position = (
                (self.w - len(text) * CW) // 2,
                (self.h - CH) // 2,
            )

    def draw(self):
        self.edge.color_index = FOCUS_EDGE if self.focused else EDGE
        self.face.color_index = (
            SEL if self.selected else (FOCUS if self.focused else BTN)
        )
        self.lb.color = 0x000000 if self.enabled else COLORS[GREY]

    def set_selected(self, on):
        if on != self.selected:
            self.selected = on
            self.draw()

    def set_enabled(self, on):
        if on != self.enabled:
            self.enabled = on
            self.draw()

    def activate(self):
        if self.enabled:
            self.action()


class RowButton(Button):
    """A full-width list row: left-aligned text, clicked or Entered like a button."""

    def __init__(self, x, y, w, action, h=14):
        super().__init__(x, y, w, "", action, h)
        self.chars = (w - 8) // CW

    def set_text(self, text):
        text = fit(text, self.chars)
        if text != self.lb.text:
            self.lb.text = text
            self.lb.anchored_position = (4, (self.h - CH) // 2)


class Check(Widget):
    """A checkbox with a text label; ``getter()`` gives the state, ``action()`` flips it."""

    def __init__(self, x, y, text, getter, action):
        super().__init__(x, y, 14 + len(text) * CW + 2, 14)
        self.getter, self.action = getter, action
        self.bg = rect(0, 0, self.w, self.h, WHITE)
        self.box = rect(1, 1, 12, 12, EDGE)
        self.inner = rect(2, 2, 10, 10, WHITE)
        self.mark = rect(4, 4, 6, 6, MARK)
        self.lb = label(text, 16, 1)
        for item in (self.bg, self.box, self.inner, self.mark, self.lb):
            self.group.append(item)

    def draw(self):
        self.bg.color_index = FOCUS if self.focused else WHITE
        self.box.color_index = FOCUS_EDGE if self.focused else EDGE
        self.mark.hidden = not self.getter()

    def activate(self):
        self.action()
        self.draw()


class Swatch(Widget):
    """A colour to pick: a box of ``color`` (0xRRGGBB); Enter or a click calls ``action``.
    The chosen one has a yellow ring."""

    def __init__(self, x, y, w, h, color, action):
        super().__init__(x, y, w, h)
        self.color, self.action = color, action
        self.selected = False
        self.edge = rect(0, 0, w, h, EDGE)
        self.ring = rect(1, 1, w - 2, h - 2, WHITE)
        for item in (self.edge, self.ring, solid(3, 3, w - 6, h - 6, color)):
            self.group.append(item)

    def draw(self):
        self.edge.color_index = FOCUS_EDGE if self.focused else EDGE
        self.ring.color_index = (
            SEL if self.selected else (FOCUS if self.focused else WHITE)
        )

    def set_selected(self, on):
        if on != self.selected:
            self.selected = on
            self.draw()

    def activate(self):
        self.action()


class ColorSample(Widget):
    """A corner of a month page drawn in the print colour, as it prints: the title, the
    weekday bar, grid lines and day numbers (the neighbouring month's days lighter). Shades
    come from ``cal_layout.tint`` and ``cal_layout.STYLE``, as on paper."""

    focusable = False
    clickable = False
    COL = 50  # column width
    ROW = 26  # row height

    def __init__(self, x, y, w, h):
        super().__init__(x, y, w, h)
        self.pal = displayio.Palette(3)  # 0 paper, 1 ink, 2 the weekday bar
        self.pal[0] = 0xFFFFFF
        g = self.group
        g.append(rect(0, 0, w, h, EDGE))
        g.append(self._rect(1, 1, w - 2, h - 2, 0))
        self.title = Label(FONT, text="January 2027", scale=2)
        self.title.anchor_point = (0, 0)
        self.title.anchored_position = (6, 4)
        g.append(self.title)
        c, r = self.COL, self.ROW
        top = 30
        g.append(self._rect(4, top, 4 * c, 14, 2))
        for i, name in enumerate(("Sun", "Mon", "Tue", "Wed")):
            g.append(label(name, 4 + i * c + (c - 3 * CW) // 2, top + 1, 0xFFFFFF))
        top += 14
        for k in range(1, 3):
            g.append(self._rect(4, top + k * r, 4 * c + 1, 1, 1))
        for i in range(5):
            g.append(self._rect(4 + i * c, top, 1, 2 * r + 1, 1))
        self.days = []  # (label, shade)
        for k, (day, other) in enumerate(
            (("29", True), ("30", True), ("31", True), ("1", False))
            + tuple((str(d), False) for d in range(2, 6))
        ):
            lb = label(day, 4 + (k % 4) * c + 3, top + (k // 4) * r + 2)
            self.days.append((lb, cal_layout.STYLE["other_month"] if other else 0))
            g.append(lb)
        holiday = label("Holiday", 4 + 3 * c + 3, top + 13)
        self.days.append((holiday, 0))
        g.append(holiday)

    def _rect(self, x, y, w, h, i):
        return vectorio.Rectangle(
            pixel_shader=self.pal, width=w, height=h, x=x, y=y, color_index=i
        )

    def show(self, ink):
        """Draw in ``ink`` (r, g, b)."""
        self.pal[1] = rgb_int(ink)
        self.pal[2] = rgb_int(cal_layout.tint(ink, cal_layout.STYLE["bar"]))
        self.title.color = rgb_int(ink)
        for lb, shade in self.days:
            lb.color = rgb_int(cal_layout.tint(ink, shade))


class Field(Widget):
    """A one-line text box. Typing edits it while focused; Enter or leaving applies it with
    ``commit(text)`` (returns an error message or None; on error the old text comes back).
    With ``getter`` and ``commit`` None it just holds text (a form field, read ``value``).
    """

    def __init__(self, x, y, w, getter=None, commit=None, allowed=None, max_len=None):
        super().__init__(x, y, w, 14)
        self.getter, self.commit = getter, commit
        self.allowed = allowed
        self.max_len = max_len
        self.chars = (w - 4) // CW
        self.value = "" if getter is None else str(getter())
        self.edited = False
        self.bg = rect(0, 0, w, 14, FIELD)
        self.lb = label("", 2, 1)
        self.group.append(self.bg)
        self.group.append(self.lb)
        self.draw()

    def reload(self):
        self.value = "" if self.getter is None else str(self.getter())
        self.edited = False
        self.draw()

    def draw(self):
        self.bg.color_index = FOCUS if self.focused else FIELD
        shown = self.value + ("_" if self.focused else "")
        if len(shown) > self.chars:
            shown = shown[-self.chars :]
        if shown != self.lb.text:
            self.lb.text = shown

    def key(self, k):
        if k == BKSP:
            self.value = self.value[:-1]
        elif k == ESC and self.edited and self.commit is not None:
            self.reload()
            return True
        elif len(k) == 1:
            if self.allowed is not None and k not in self.allowed:
                return True
            if self.max_len is not None and len(self.value) >= self.max_len:
                return True
            self.value += k
        else:
            return False
        self.edited = True
        self.draw()
        return True

    def activate(self):
        return self.apply()  # the screen shows the error

    def blur(self):
        return self.apply()

    def apply(self):
        if not self.edited or self.commit is None:
            self.edited = False
            return None
        err = self.commit(self.value)
        if err:
            self.reload()
        else:
            self.edited = False
            self.value = str(self.getter())
            self.draw()
        return err

    def set_value(self, text):
        self.value = str(text)
        self.edited = True
        self.draw()


class Bar(Widget):
    """The dark title bar at the top of every screen."""

    focusable = False
    clickable = False

    def __init__(self, title):
        super().__init__(0, 0, W, 16)
        self.group.append(rect(0, 0, W, 16, BAR))
        self.title = label(title, 4, 2, 0xFFFFFF)
        self.note = label("", W - 4, 2, 0xFFE38A)
        self.note.anchor_point = (1, 0)
        self.note.anchored_position = (W - 4, 2)
        self.group.append(self.title)
        self.group.append(self.note)


# ---------------------------------------------------------------------------------------
# Screens


class Screen:
    name = ""

    def __init__(self, ui):
        self.ui = ui
        self.app = ui.app
        self.group = displayio.Group()
        self.group.append(rect(0, 0, W, H, WHITE))
        self.widgets = []
        self.focus = None
        self.title_bar = self.add(Bar(self.title()))
        self.status = self.add(Text(4, H - 15, "", 0x000000, chars=52))
        self.status2 = (
            None  # a screen with room above the status line may add a 2nd line
        )

    def two_line_status(self):
        """Let ``say`` wrap long text onto a 2nd line just above the status line (the screen
        must keep y from H - 29 clear)."""
        self.status2 = self.add(Text(4, H - 29, "", 0x000000, chars=52))

    def title(self):
        return self.name

    def add(self, w):
        self.widgets.append(w)
        self.group.append(w.group)
        return w

    def say(self, text, error=False):
        text = text or ""
        color = 0xB00020 if error else 0x000000
        if self.status2 is not None:
            first, rest = split2(text, self.status.chars)
            if rest:  # two lines: the upper one first
                self.status2.text, text = first, rest
            else:
                self.status2.text = ""
            self.status2.set_color(color)
        self.status.text = text
        self.status.set_color(color)

    def set_focus(self, w):
        if w is self.focus:
            return
        if self.focus is not None:
            err = self.focus.blur()
            self.focus.set_focus(False)
            if err:
                self.say(err, True)
            self.refresh()
        self.focus = w
        if w is not None:
            w.set_focus(True)

    def move_focus(self, step):
        items = [
            w for w in self.widgets if w.focusable and not getattr(w, "hidden", False)
        ]
        if not items:
            return
        i = items.index(self.focus) if self.focus in items else (-1 if step > 0 else 0)
        self.set_focus(items[(i + step) % len(items)])

    def click(self, px, py):
        for w in reversed(self.widgets):
            if w.clickable and w.contains(px, py) and not getattr(w, "hidden", False):
                self.say("")
                self.set_focus(w if w.focusable else None)
                err = w.click(px, py)
                if err:
                    self.say(err, True)
                self.refresh()
                return
        self.say("")
        self.set_focus(None)

    def key(self, k):
        if self.focus is not None and self.focus.key(k):
            return
        if k in (TAB, DOWN, RIGHT):
            self.move_focus(1)
        elif k in (BACKTAB, UP, LEFT):
            self.move_focus(-1)
        elif k in (ENTER, " ") and self.focus is not None:
            self.say("")
            err = self.focus.activate()
            if err:
                self.say(err, True)
            self.refresh()
        elif k == ESC:
            self.back()

    def wheel(self, delta):
        pass

    def back(self):
        self.ui.show("main")

    def enter(self):
        """Called when the screen is shown."""
        self.refresh()

    def refresh(self):
        """Sync every widget with the app state."""
        self.title_bar.note.text = "unsaved" if self.app.dirty else ""
        for w in self.widgets:
            if isinstance(w, Check):
                w.draw()


class MonthRow:
    """``Months [<] Jan [>] to [<] Dec [>]`` at ``y`` on ``screen`` (x 4..184): the months to
    print (the settings' ``pages.from/to``, shared by Main and Print). Adds 4 Tab stops.
    """

    def __init__(self, screen, y):
        a = screen.app
        self.app = a
        screen.add(Text(4, y + 1, "Months"))
        screen.add(Button(52, y, 16, "<", lambda: a.step_month("from", -1)))
        self.m_from = screen.add(Text(72, y + 1, "Jan"))
        screen.add(Button(92, y, 16, ">", lambda: a.step_month("from", 1)))
        screen.add(Text(112, y + 1, "to"))
        screen.add(Button(128, y, 16, "<", lambda: a.step_month("to", -1)))
        self.m_to = screen.add(Text(148, y + 1, "Dec"))
        screen.add(Button(168, y, 16, ">", lambda: a.step_month("to", 1)))

    def refresh(self):
        m = self.app.months
        self.m_from.text = cal_app.MONTH_ABBR[m[0] - 1]
        self.m_to.text = cal_app.MONTH_ABBR[m[-1] - 1]


class MainScreen(Screen):
    name = "main"

    def title(self):
        return "Calendar Maker"

    def __init__(self, ui):
        super().__init__(ui)
        a = self.app
        y = 22
        self.add(Text(4, y + 1, "Year"))
        self.add(Button(52, y, 16, "-", lambda: self.err(a.step_year(-1))))
        # 34 px: 4 digits and the "_" cursor (5 characters)
        self.year = self.add(
            Field(70, y + 1, 34, lambda: a.year, self.set_year, "0123456789", 4)
        )
        self.add(Button(106, y, 16, "+", lambda: self.err(a.step_year(1))))
        self.add(Text(160, y + 1, "Week"))
        self.sun = self.add(
            Button(194, y, 36, "Sun", lambda: a.set_monday_first(False))
        )
        self.mon = self.add(Button(232, y, 36, "Mon", lambda: a.set_monday_first(True)))
        y += 22
        self.add(Text(4, y + 1, "Paper"))
        self.letter = self.add(
            Button(52, y, 48, "Letter", lambda: a.set_media(cal_app.MEDIA[0]))
        )
        self.a4 = self.add(
            Button(102, y, 30, "A4", lambda: a.set_media(cal_app.MEDIA[1]))
        )
        # header art: Blinka (art/blinka.bmp) beside each month's title, on or off
        self.add(
            Check(
                160,
                y,
                "Art",
                lambda: a.header_art,
                lambda: self.err(a.toggle_header_art()),
            )
        )
        y += 22
        self.month_row = MonthRow(self, y)
        self.pages = self.add(Text(192, y + 1, "", chars=20))
        y += 24
        self.add(Text(4, y + 1, "Holidays"))
        x = 58
        for key, text in (
            ("federal", "Federal"),
            ("observance", "Observances"),
            ("fun", "Fun"),
        ):
            c = self.add(
                Check(
                    x,
                    y,
                    text,
                    lambda k=key: a.holiday(k),
                    lambda k=key: a.toggle_holiday(k),
                )
            )
            x += c.w + 6
        y += 18
        c = self.add(
            Check(
                58,
                y,
                "Observed days",
                lambda: a.holiday("show_observed"),
                lambda: a.toggle_holiday("show_observed"),
            )
        )
        self.add(
            Check(
                58 + c.w + 6,
                y,
                "Shade weekends",
                lambda: a.weekend_shading,
                a.toggle_weekend_shading,
            )
        )
        y += 24
        self.add(Text(4, y + 1, "Dates"))
        self.ndates = self.add(
            Text(58, y + 1, "", chars=23)
        )  # up to the button at x=200
        self.add(Button(200, y, 90, "Edit dates", lambda: ui.show("dates")))
        y += 22
        self.add(Text(4, y + 1, "Printer"))
        self.host = self.add(Text(58, y + 1, "", chars=23))  # up to the button at x=200
        self.add(Button(200, y, 90, "Printer setup", lambda: ui.show("printer")))
        y += 22
        # the colour the grid and text print in
        self.add(Text(4, y + 1, "Color"))
        self.group.append(rect(58, y + 1, 22, 13, EDGE))
        self.ink_box = solid(59, y + 2, 20, 11, 0)
        self.group.append(self.ink_box)
        self.ink_name = self.add(
            Text(86, y + 1, "", chars=18)
        )  # up to the button at x=200
        self.add(Button(200, y, 90, "Choose color", lambda: ui.show("color")))
        y = 196
        self.add(Button(4, y, 74, "Preview", lambda: ui.show("preview")))
        self.add(Button(82, y, 74, "Print", lambda: ui.show("print")))
        self.add(Button(160, y, 74, "Save", self.save))
        self.add(Button(238, y, 78, "Remount", self.remount))

    def err(self, msg):
        if msg:
            self.say(msg, True)

    def set_year(self, text):
        return self.app.set_year(text)

    def save(self):
        err = self.app.save()
        self.say(err or "Saved to " + self.app.path, bool(err))

    def remount(self):
        try:
            import storage

            storage.remount("/saves", readonly=False)
            self.say("CPSAVES remounted: the app can save now")
        except Exception as ex:
            self.say("Remount failed: %s" % ex, True)

    def back(self):
        pass  # the main screen has nowhere to go back to

    def refresh(self):
        super().refresh()
        a = self.app
        if not self.year.focused:
            self.year.reload()
        self.sun.set_selected(not a.monday_first)
        self.mon.set_selected(a.monday_first)
        self.letter.set_selected(a.settings["media"] == cal_app.MEDIA[0])
        self.a4.set_selected(a.settings["media"] == cal_app.MEDIA[1])
        m = a.months
        self.month_row.refresh()
        self.pages.text = "(%d page%s)" % (len(m), "" if len(m) == 1 else "s")
        n, notes = a.count_dates()
        if notes:
            self.ndates.text = "%d date%s, %d month note%s" % (
                n,
                "" if n == 1 else "s",
                notes,
                "" if notes == 1 else "s",
            )
        else:
            self.ndates.text = "%d special date%s" % (n, "" if n == 1 else "s")
        self.host.text = a.printer_text()
        self.ink_box.pixel_shader[0] = a.ink
        self.ink_name.text = a.ink_name()


class DatesScreen(Screen):
    name = "dates"
    ROWS = 8
    ROW_H = 13
    LIST_Y = 19

    def title(self):
        return "Special dates"

    def __init__(self, ui):
        super().__init__(ui)
        a = self.app
        self.top = 0  # first row shown
        self.sel = None  # index into app.dates
        self.confirm = 0  # time.monotonic() of the first Delete click
        self.order = []
        self.sel_bg = rect(2, 0, 296, self.ROW_H, SEL)
        self.sel_bg.hidden = True
        self.group.append(self.sel_bg)
        self.rows = []
        for r in range(self.ROWS):
            t = Text(4, self.LIST_Y + r * self.ROW_H + 1, "", chars=49)
            self.rows.append(t)
            self.add(t)
        self.list = self.add(
            ListArea(2, self.LIST_Y, 296, self.ROWS * self.ROW_H, self)
        )
        self.add(Button(301, self.LIST_Y, 17, "^", lambda: self.scroll(-self.ROWS + 1)))
        self.add(
            Button(
                301,
                self.LIST_Y + self.ROWS * self.ROW_H - 16,
                17,
                "v",
                lambda: self.scroll(self.ROWS - 1),
            )
        )
        y = self.LIST_Y + self.ROWS * self.ROW_H + 6
        self.group.append(rect(0, y - 4, W, 1, GREY))
        digits = "0123456789"
        self.add(Text(4, y + 1, "Month"))
        self.f_month = self.add(Field(40, y, 22, allowed=digits, max_len=2))
        self.add(Text(68, y + 1, "Day"))
        self.f_day = self.add(Field(90, y, 22, allowed=digits, max_len=2))
        self.every = True
        self.c_every = self.add(
            Check(120, y, "Every year", lambda: self.every, self.toggle_every)
        )
        self.t_year = self.add(Text(212, y + 1, "Year"))
        self.f_year = self.add(Field(242, y, 34, allowed=digits, max_len=4))
        y += 20
        self.add(Text(4, y + 1, "Label"))
        self.f_label = self.add(Field(40, y, 276, max_len=cal_app.LABEL_MAX))
        y += 22
        self.add(Button(4, y, 48, "Add", self.do_add))
        self.add(Button(56, y, 54, "Update", self.do_update))
        self.add(Button(114, y, 54, "Delete", self.do_delete))
        self.add(Button(172, y, 48, "Clear", self.do_clear))
        self.add(Button(224, y, 92, "Import file", self.do_import))
        self.add(Button(4, 202, 60, "Back", self.back))
        self.add(Text(70, 205, "Day empty: a note for the whole month", COLORS[GREY]))
        self.default_year = a.year

    def toggle_every(self):
        self.every = not self.every
        if not self.every and not self.f_year.value:
            self.f_year.set_value(self.app.year)
        self.refresh()

    def form(self):
        return (
            self.f_month.value,
            self.f_day.value,
            self.f_label.value,
            None if self.every else self.f_year.value,
        )

    def do_add(self):
        i, err = self.app.add_date(*self.form())
        if err:
            self.say(err, True)
            return
        self.select(i)
        self.say("Added. Save on the main screen to keep it.")

    def do_update(self):
        if self.sel is None:
            self.say("Pick a date in the list first", True)
            return
        err = self.app.update_date(self.sel, *self.form())
        self.say(err or "Updated", bool(err))
        if not err:
            self.select(self.sel)

    def do_delete(self):
        if self.sel is None:
            self.say("Pick a date in the list first", True)
            return
        now = time.monotonic()
        if now - self.confirm > 4:
            self.confirm = now
            self.say("Click Delete again to remove it")
            return
        self.confirm = 0
        self.app.delete_date(self.sel)
        self.sel = None
        self.do_clear()
        self.say("Deleted")

    def do_clear(self):
        self.sel = None
        for f in (self.f_month, self.f_day, self.f_year, self.f_label):
            f.value = ""
            f.edited = False
            f.draw()
        self.every = True
        self.refresh()

    def do_import(self):
        msg, errors = self.app.import_dates()
        if errors:
            n, text = errors[0]
            msg += " (line %d: %s)" % (n, text)
        self.say(msg, bool(errors))
        self.refresh()

    def select(self, index):
        self.sel = index
        self.confirm = (
            0  # a Delete asked for another date (or before Add) must be asked again
        )
        e = self.app.dates[index]
        self.f_month.value = str(e["month"])
        self.f_day.value = "" if e.get("day") is None else str(e["day"])
        self.f_label.value = e["label"]
        self.every = e.get("year") is None
        self.f_year.value = "" if self.every else str(e["year"])
        for f in (self.f_month, self.f_day, self.f_year, self.f_label):
            f.edited = False
            f.draw()
        pos = [i for i, _e in self.app.sorted_dates()].index(index)
        if not self.top <= pos < self.top + self.ROWS:
            self.top = max(0, pos - self.ROWS // 2)
        self.refresh()

    def choose(self, index):
        """The user picked a date (click or keys): select it and say so, replacing an old
        message (do_add / do_update call ``select`` and say their own)."""
        self.select(index)
        self.say(
            "%s picked: edit, then Update or Delete"
            % cal_app.date_text(self.app.dates[index])
        )

    def pick_row(self, r):
        if 0 <= self.top + r < len(self.order):
            self.choose(self.order[self.top + r])

    def step_sel(self, d):
        """Move the selection by ``d`` rows. With none, start from the rows on screen: Down
        picks the top one shown, Up the bottom one."""
        if not self.order:
            return
        if self.sel in self.order:
            pos = self.order.index(self.sel)
        else:
            pos = self.top - 1 if d > 0 else min(len(self.order), self.top + self.ROWS)
        pos = max(0, min(len(self.order) - 1, pos + d))
        self.choose(self.order[pos])

    def scroll(self, d):
        n = len(self.app.dates)
        self.top = max(0, min(max(0, n - self.ROWS), self.top + d))
        self.refresh()

    def wheel(self, delta):
        self.scroll(-delta)

    def enter(self):
        self.say(
            "%d entries. Click one to edit it." % len(self.app.dates)
            if self.app.dates
            else "No special dates yet: type one below and click Add, or Import file"
        )
        self.refresh()

    def refresh(self):
        super().refresh()
        self.order = [i for i, _e in self.app.sorted_dates()]
        self.top = max(0, min(self.top, max(0, len(self.order) - self.ROWS)))
        self.sel_bg.hidden = True
        for r, t in enumerate(self.rows):
            k = self.top + r
            if k < len(self.order):
                e = self.app.dates[self.order[k]]
                t.text = "%-10s %s" % (cal_app.date_text(e), e["label"])
                if self.order[k] == self.sel:
                    self.sel_bg.y = self.LIST_Y + r * self.ROW_H
                    self.sel_bg.hidden = False
            else:
                t.text = ""
        self.title_bar.title.text = "Special dates (%d)" % len(self.order)
        self.t_year.set_color(COLORS[GREY] if self.every else 0x000000)
        self.f_year.group.hidden = self.every
        self.f_year.hidden = self.every


class ListArea(Widget):
    """The clickable rows of the special-dates list (Up/Down move the selection)."""

    def __init__(self, x, y, w, h, screen):
        super().__init__(x, y, w, h)
        self.screen = screen
        self.outline = rect(0, 0, 2, h, FOCUS_EDGE)
        self.outline.hidden = True
        self.group.append(self.outline)

    def draw(self):
        # focus shows as a thin bar at the left of the list
        self.outline.hidden = not self.focused

    def click(self, px, py):
        self.screen.pick_row((py - self.y) // self.screen.ROW_H)

    def key(self, k):
        if k in (UP, DOWN):
            self.screen.step_sel(-1 if k == UP else 1)
            return True
        if k in (PGUP, PGDN):
            self.screen.scroll(-7 if k == PGUP else 7)
            return True
        if k in (HOME, END) and self.screen.order:
            self.screen.step_sel(
                -len(self.screen.order) if k == HOME else len(self.screen.order)
            )
            return True
        return False

    def activate(self):
        if self.screen.sel is None:
            self.screen.step_sel(1)


class PrinterScreen(Screen):
    """Wi-Fi (IP address and port) or USB (IPP over USB). The row under Connect shows the
    chosen transport's settings: Address/Port and [Find], or [Find printer] and the USB
    printer's name. Wi-Fi Find asks the network (mDNS) and lists what answered; USB Find
    printer scans the USB host and takes the printer if there is only one. A listed printer is
    used only when the user picks its row: nothing is chosen for them."""

    name = "printer"
    ROWS = 5
    WIFI_HINT = "Type the printer's IP address, or Find printers on this network"
    USB_HINT = (
        "Plug the printer into a free USB port (unplug the mouse or keyboard if"
        " needed), then Find printer"
    )

    def title(self):
        return "Printer"

    def __init__(self, ui):
        super().__init__(ui)
        a = self.app
        y = 24
        self.add(Text(4, y + 1, "Connect"))
        self.b_wifi = self.add(
            Button(52, y, 48, "Wi-Fi", lambda: self.set_transport("wifi"))
        )
        self.b_usb = self.add(
            Button(102, y, 36, "USB", lambda: self.set_transport("usb"))
        )
        y += 22
        # Wi-Fi and USB rows share this place; only the chosen transport's is shown
        self.wifi_row = [
            self.add(Text(4, y + 1, "Address")),
            self.add(
                Field(
                    52,
                    y,
                    100,
                    lambda: a.printer_host,
                    lambda t: a.set_printer(t, a.printer_port),
                    "0123456789.",
                    15,
                )
            ),
            self.add(Text(162, y + 1, "Port")),
            self.add(
                Field(
                    190,
                    y,
                    40,
                    lambda: a.printer_port,
                    lambda t: a.set_printer(a.printer_host, t),
                    "0123456789",
                    5,
                )
            ),
            self.add(Button(240, y, 76, "Find", self.find_wifi)),
        ]
        self.f_host, self.f_port, self.b_find_wifi = (
            self.wifi_row[1],
            self.wifi_row[3],
            self.wifi_row[4],
        )
        self.b_find = self.add(Button(4, y, 84, "Find printer", self.find))
        self.t_usb = self.add(Text(94, y + 1, "", chars=37))
        self.usb_row = [self.b_find, self.t_usb]
        y += 20
        self.note = self.add(Text(4, y + 1, "", 0x404040, chars=52))
        y += 20
        self.add(Button(4, y, 100, "Test printer", self.test))
        y += 24
        # test results, or (in the same place) the printers a Find listed, one per row
        self.lines = [self.add(Text(4, y + i * 14, "", chars=52)) for i in range(5)]
        self.rows = [
            self.add(RowButton(4, y + i * 15, W - 8, lambda i=i: self.pick(i)))
            for i in range(self.ROWS)
        ]
        self.found = []  # what the last Find listed (rows)
        self.found_kind = None  # "wifi" or "usb"
        # Back sits higher than on other screens, so long messages get two status lines
        self.add(Button(4, 186, 60, "Back", self.back))
        self.two_line_status()

    def enter(self):
        self.f_host.reload()
        self.f_port.reload()
        self.clear()
        self.hint()
        self.refresh()

    def clear(self):
        """Empty the result area: no test lines, no listed printers."""
        for t in self.lines:
            t.text = ""
        self.found = []
        self.found_kind = None

    def hint(self):
        if self.app.transport == "usb" and self.app.usb_printer is not None:
            self.say("Test printer asks it; Find printer looks again")
        else:
            self.say(self.USB_HINT if self.app.transport == "usb" else self.WIFI_HINT)

    def refresh(self):
        super().refresh()
        a = self.app
        usb = a.transport == "usb"
        self.b_wifi.set_selected(not usb)
        self.b_usb.set_selected(usb)
        for w in self.wifi_row:
            w.group.hidden = w.hidden = usb
        for w in self.usb_row:
            w.group.hidden = w.hidden = not usb
        u = a.usb_printer
        self.t_usb.text = u["name"] if u else "none chosen"
        if not usb:
            self.note.text = "Wi-Fi, through this Fruit Jam's AirLift"
        elif u:
            self.note.text = "IPP over USB, serial %s" % (u["serial"] or "(none)")
        else:
            self.note.text = "IPP over USB, in a Fruit Jam USB port"
        for i, row in enumerate(self.rows):
            f = self.found[i] if i < len(self.found) else None
            row.group.hidden = row.hidden = f is None
            if f is not None:
                row.set_text(self.row_text(f))
                row.set_selected(self.is_current(f))

    def row_text(self, f):
        if self.found_kind == "usb":
            return "%s  serial %s" % (f["name"], f["serial"] or "(none)")
        where = f["ip"] if f["port"] == 631 else "%s:%d" % (f["ip"], f["port"])
        return "%-15s %s%s" % (
            where,
            f["name"],
            "" if f["urf"] else " (no URF: can't print)",
        )

    def is_current(self, f):
        a = self.app
        if self.found_kind == "usb":
            u = a.usb_printer
            return u is not None and (u["vid"], u["pid"], u["serial"]) == (
                f["vid"],
                f["pid"],
                f["serial"],
            )
        return (a.printer_host, a.printer_port, a.printer_path) == (
            f["ip"],
            f["port"],
            f["path"],
        )

    def show_found(self, found, kind):
        self.clear()
        self.found, self.found_kind = found[: self.ROWS], kind
        self.refresh()

    def set_transport(self, transport):
        if transport != self.app.transport:
            self.app.set_transport(transport)
            self.clear()
            self.refresh()
            self.hint()

    def find_wifi(self):
        self.clear()
        self.refresh()
        self.say("Asking the network for printers (3 s)...")
        self.ui.refresh_now()
        try:
            found = cal_print.find_network_printers()
        except Exception as ex:  # shown to the user
            self.ui.debug(ex)
            self.say("Search failed: %s" % ex, True)
            return
        if not found:
            self.say(
                "No printer answered. Type its IP address (from its network settings"
                " page)",
                True,
            )
            return
        self.show_found(found, "wifi")
        more = ", first %d shown" % self.ROWS if len(found) > self.ROWS else ""
        self.say(
            "%d found%s: click the printer to use (or Tab to it, Enter)"
            % (len(found), more)
        )

    def find(self):
        self.clear()
        self.refresh()
        self.say("Looking for USB printers...")
        self.ui.refresh_now()
        try:
            found = cal_print.find_usb_printers()
        except Exception as ex:  # shown to the user
            self.ui.debug(ex)
            self.say("USB scan failed: %s" % ex, True)
            return
        if not found:
            self.say(
                "No USB printer found: plug it in, turn it on, then Find printer", True
            )
            return
        if len(found) == 1:  # the one printer plugged in: no choice to make
            self.app.set_usb_printer(found[0])
            self.refresh()
            self.say("Found %s. Test printer asks it." % found[0]["name"])
            return
        self.show_found(found, "usb")
        self.say(
            "%d USB printers: click the printer to use (or Tab to it, Enter)"
            % len(found)
        )

    def pick(self, i):
        if i >= len(self.found):
            return
        f = self.found[i]
        if self.found_kind == "usb":
            self.app.set_usb_printer(f)
            self.say("Using %s. Test printer asks it." % f["name"])
        else:
            err = self.app.use_network_printer(f)
            if err:
                self.say(err, True)
                return
            self.f_host.reload()
            self.f_port.reload()
            if f["urf"]:
                self.say("Using %s at %s. Test printer asks it." % (f["name"], f["ip"]))
            else:
                self.say(
                    "%s doesn't take AirPrint raster (URF), so it can't print"
                    " calendars" % f["name"],
                    True,
                )
        self.refresh()

    def test(self):
        if self.app.transport == "wifi":
            for f in (self.f_host, self.f_port):
                err = f.apply()
                if err:
                    self.say(err, True)
                    return
        problem = self.app.printer_problem()
        if problem:
            self.say(problem, True)
            return
        self.clear()
        self.refresh()
        self.say("Asking %s ..." % self.app.printer_text())
        self.ui.refresh_now()
        lines, problem = self.ui.check_printer()
        for t, s in zip(self.lines, lines + [""] * 5):
            t.text = s
        self.say(problem or "The printer can take this job", bool(problem))


class ColorScreen(Screen):
    """The colour the grid and text print in: a preset, or Red/Green/Blue values, or hex.
    The header art keeps its own greys; a printer without colour prints black."""

    name = "color"
    STEP = 16  # the - and + buttons
    WHEEL_STEP = 4  # each mouse wheel click on a focused Red/Green/Blue box

    def title(self):
        return "Print color: grid and text"

    def __init__(self, ui):
        super().__init__(ui)
        a = self.app
        self.swatches = []
        for i, (name, color) in enumerate(cal_app.INK_PRESETS):
            self.swatches.append(
                self.add(
                    Swatch(
                        4 + (i % 8) * 39,
                        20 + (i // 8) * 20,
                        36,
                        18,
                        color,
                        lambda n=name, c=color: self.pick(n, c),
                    )
                )
            )
        y = 86
        self.channels = []
        for i, name in enumerate(cal_app.INK_CHANNELS):
            self.add(Text(4, y + 1, name))
            self.add(
                Button(36, y, 16, "-", lambda i=i: a.step_ink_channel(i, -self.STEP))
            )
            self.channels.append(
                self.add(
                    Field(
                        54,
                        y + 1,
                        28,
                        lambda i=i: a.ink_channel(i),
                        lambda text, i=i: a.set_ink_channel(i, text),
                        "0123456789",
                        3,
                    )
                )
            )
            self.add(
                Button(84, y, 16, "+", lambda i=i: a.step_ink_channel(i, self.STEP))
            )
            y += 20
        self.add(Text(4, y + 1, "Hex"))
        self.hex = self.add(
            Field(36, y + 1, 64, a.ink_text, a.set_ink, "#0123456789abcdefABCDEF", 7)
        )
        self.sample = self.add(ColorSample(108, 84, 208, 100))
        self.add(Button(4, 196, 74, "Black", lambda: self.pick("Black", 0)))
        self.add(Button(238, 196, 78, "Done", self.back))

    def pick(self, name, color):
        self.app.set_ink(color)
        self.say("%s (%s)" % (name, self.app.ink_text()))

    def enter(self):
        self.say("Pick a color. Printers without color print black.")
        self.refresh()

    def wheel(self, delta):
        if delta > 127:  # the report byte is signed
            delta -= 256
        if self.focus in self.channels:
            i = self.channels.index(self.focus)
            self.app.step_ink_channel(i, delta * self.WHEEL_STEP)
            self.focus.reload()
            self.refresh()

    def refresh(self):
        super().refresh()
        a = self.app
        for sw in self.swatches:
            sw.set_selected(sw.color == a.ink)
        for f in self.channels + [self.hex]:
            if not f.focused:
                f.reload()
        self.sample.show(a.ink_rgb())


class PreviewScreen(Screen):
    """The chosen month as a small page. The page takes the focus first: the arrow keys move a
    day cursor (Left/Right a day, Up/Down a week, past the month's ends into the next or
    previous month), PgUp/PgDn change the month, and the cursor day's labels show at the
    bottom. A click on a day does the same. Tab reaches [<] [>] Back; Esc goes back."""

    name = "preview"

    def title(self):
        return "Preview"

    def __init__(self, ui):
        super().__init__(ui)
        self.month = 1
        self.day = None  # the cursor's day of the month; None: pick one when drawing
        self.cells = []
        self.geometry = None
        bw, bh = 0, 0
        for media in cal_app.MEDIA:
            w, h = cal_preview.bitmap_size(media)
            bw, bh = max(bw, w), max(bh, h)
        # indices 0..LEVELS-1: shades of the print colour; LEVELS..: grey (the header art)
        n = cal_preview.LEVELS
        self.bitmap = displayio.Bitmap(bw, bh, 2 * n)
        self.pal = displayio.Palette(2 * n)
        for i in range(n):
            self.pal[n + i] = (i * 17) * 0x010101
        self.ink = None  # the colour the shades are made for
        self.tg = displayio.TileGrid(self.bitmap, pixel_shader=self.pal, x=0, y=0)
        self.group.remove(
            self.title_bar.group
        )  # the page uses the whole top of the screen
        self.widgets.remove(self.title_bar)
        self.group.insert(1, self.tg)
        # the day cursor: a 2 px outline from four rectangles, above the page
        self.cursor = displayio.Group()
        self.cursor.hidden = True
        self.edges = [rect(0, 0, 2, 2, FOCUS_EDGE) for _ in range(4)]
        for e in self.edges:
            self.cursor.append(e)
        self.page_area = self.add(PageArea(0, 0, bw, bh, self))
        y = H - 18
        self.status.group.hidden = True
        self.add(Button(2, y, 16, "<", lambda: self.step(-1)))
        self.t_month = self.add(Text(22, y + 2, "", chars=8))
        self.add(Button(72, y, 16, ">", lambda: self.step(1)))
        # 31 characters: ends at x=278, clear of Back (x=280), so a cut text's "~" shows
        self.info = self.add(Text(92, y + 2, "", 0x203040, chars=31))
        self.add(Button(W - 40, y, 38, "Back", self.back))
        self.group.append(self.cursor)

    def refresh(self):  # nothing to sync but the bar, which this screen hides
        pass

    def say(self, text, error=False):
        self.info.text = text or ""
        self.info.set_color(0xB00020 if error else 0x203040)

    def enter(self):
        if self.month not in self.app.months:
            self.month = self.app.months[0]
        self.day = None
        self.draw()
        self.set_focus(self.page_area)

    def step(self, d, day=None):
        """Change the month by ``d``. ``day``: the cursor's day there (0 or less counts back
        from the month's last day); None: the first day with labels."""
        self.month = (self.month - 1 + d) % 12 + 1
        self.day = day
        self.draw()

    def days(self):
        """The number of days in the month shown."""
        return sum(1 for row in self.cells for (_y, m, _d) in row if m == self.month)

    def draw(self):
        a = self.app
        self.t_month.text = "%s %d" % (cal_app.MONTH_ABBR[self.month - 1], a.year)
        self.cursor.hidden = True
        self.say("Drawing...")
        self.ui.refresh_now()
        media = a.settings["media"]
        w, _ = cal_preview.bitmap_size(media)
        self.tg.x = (W - w) // 2
        self.page_area.x = self.tg.x
        ink = a.ink_rgb()
        if ink != self.ink:
            for i in range(cal_preview.LEVELS):
                self.pal[i] = rgb_int(cal_layout.tint(ink, i * 17))
            self.ink = ink
        self.bitmap.fill(cal_preview.LEVELS - 1)
        canvas = cal_preview.PreviewCanvas(
            self.bitmap,
            media,
            self.ui.fonts["label"],
            image_base=cal_preview.LEVELS,
        )
        entries = a.month_entries(self.month)
        self.geometry = cal_layout.draw_month(
            canvas,
            a.year,
            self.month,
            entries,
            self.ui.fonts,
            a.settings["week_start"],
            weekend_shading=a.weekend_shading,
            notes=a.month_notes(self.month),
            art=a.art(),
        )
        self.cells = cal_model.month_cells(a.year, self.month, a.settings["week_start"])
        n = self.days()
        if self.day is None:
            self.day = min(entries) if entries else 1
        elif self.day < 1:
            self.day += n
        self.day = max(1, min(n, self.day))
        self.show_selected()

    def move_day(self, delta):
        if self.day is None:
            return
        d = self.day + delta
        n = self.days()
        if d < 1:
            self.step(-1, d)  # e.g. 0: the previous month's last day
        elif d > n:
            self.step(1, d - n)
        else:
            self.day = d
            self.show_selected()

    def show_selected(self):
        """Put the cursor on ``self.day`` (shown while the page has the focus); say its labels,
        or for a day without any the month's notes (if it has some)."""
        self.place_cursor()
        labels = [t for t, _k in self.app.month_entries(self.month).get(self.day, ())]
        if labels:
            self.say("%d: %s" % (self.day, "; ".join(labels)))
        elif not self.say_notes():
            self.say("%d: no labels" % self.day)

    def say_notes(self):
        """Show the month's notes ("Feb: Black History Month"); False if it has none."""
        notes = self.app.month_notes(self.month)
        if notes:
            self.say("%s: %s" % (cal_app.MONTH_ABBR[self.month - 1], "; ".join(notes)))
        return bool(notes)

    def place_cursor(self):
        show = (
            self.page_area.focused
            and self.geometry is not None
            and self.day is not None
        )
        self.cursor.hidden = not show
        if not show:
            return
        for r, row in enumerate(self.cells):
            for c, (_y, m, d) in enumerate(row):
                if m == self.month and d == self.day:
                    x, y, w, h = cal_preview.cell_rect(self.geometry, 4, r, c)
                    x += self.tg.x
                    y += self.tg.y
                    for e, (ex, ey, ew, eh) in zip(
                        self.edges,
                        (
                            (x, y, w, 2),
                            (x, y + h - 2, w, 2),
                            (x, y, 2, h),
                            (x + w - 2, y, 2, h),
                        ),
                    ):
                        e.x, e.y, e.width, e.height = ex, ey, ew, eh
                    return

    def show_day(self, px, py):
        """A click on the page: move the cursor there (a grey day opens its month). A click
        on the title band shows the month's notes."""
        if self.geometry is None:
            return
        if (py - self.tg.y) * 4 < self.geometry.bar_y:
            if not self.say_notes():
                self.say("%s: no month notes" % cal_app.MONTH_ABBR[self.month - 1])
            return
        cell = cal_preview.cell_at(self.geometry, 4, px - self.tg.x, py - self.tg.y)
        if cell is None or cell[0] >= len(self.cells):
            return
        _y, m, d = self.cells[cell[0]][cell[1]]
        if m != self.month:
            self.step(-1 if d > 15 else 1, d)
            return
        self.day = d
        self.show_selected()


class PageArea(Widget):
    """The page on the Preview screen; focused, it takes the arrow keys (PreviewScreen)."""

    MOVES = {LEFT: -1, RIGHT: 1, UP: -7, DOWN: 7}

    def __init__(self, x, y, w, h, screen):
        super().__init__(x, y, w, h)
        self.screen = screen

    def click(self, px, py):
        self.screen.show_day(px, py)

    def key(self, k):
        if k in self.MOVES:
            self.screen.move_day(self.MOVES[k])
            return True
        if k in (PGUP, PGDN):
            self.screen.step(-1 if k == PGUP else 1)
            return True
        if k in (HOME, END) and self.screen.day is not None:
            self.screen.day = 1 if k == HOME else self.screen.days()
            self.screen.show_selected()
            return True
        return False

    def draw(self):
        self.screen.place_cursor()


class PrintScreen(Screen):
    name = "print"

    def title(self):
        return "Print"

    def __init__(self, ui):
        super().__init__(ui)
        a = self.app
        y = 22
        # which months this job prints: the same range as Main's, with two shortcuts
        self.month_row = MonthRow(self, y)
        self.b_one = self.add(
            Button(
                192, y, 50, "1 month", lambda: a.set_months(a.months[0], a.months[0])
            )
        )
        self.b_all = self.add(Button(246, y, 30, "All", lambda: a.set_months(1, 12)))
        y += 22
        self.t_what = self.add(Text(4, y, "", chars=52))
        self.t_where = self.add(Text(4, y + 14, "", chars=52))
        self.t_time = self.add(Text(4, y + 28, "", 0x404040, chars=52))
        y += 46
        self.b_check = self.add(Button(4, y, 100, "Check printer", self.check))
        self.b_print = self.add(Button(108, y, 90, "Print now", self.start))
        self.b_cancel = self.add(Button(202, y, 60, "Cancel", self.cancel))
        y += 22
        self.lines = [self.add(Text(4, y + i * 14, "", chars=52)) for i in range(4)]
        y += 4 * 14 + 2
        self.group.append(rect(4, y, W - 8, 10, FIELD))
        self.progress = rect(4, y, 1, 10, PROGRESS)
        self.progress.hidden = True
        self.group.append(self.progress)
        # Back as on the Printer screen (clear of a two-line status), the progress text beside it
        self.b_back = self.add(Button(4, 186, 60, "Back", self.back))
        self.t_progress = self.add(Text(70, 188, "", chars=41))
        self.two_line_status()
        self.cancel_asked = False
        self.busy = False
        self.job_range = (
            None  # (first, last) month of the job shown in the progress line
        )
        self.job_line = (
            False  # lines[3] shows that job's state (not the printer's paper)
        )

    def refresh(self):
        super().refresh()
        a = self.app
        n = len(a.months)
        self.month_row.refresh()
        self.b_one.set_selected(n == 1)
        self.b_all.set_selected(n == 12)
        self.t_what.text = "%s: %d page%s, %s%s%s%s" % (
            a.months_text(),
            n,
            "" if n == 1 else "s",
            a.media_name,
            ", shaded weekends" if a.weekend_shading else "",
            ", art" if a.art() else "",
            "" if a.ink_is_black else ", " + a.ink_name(),
        )
        if self.job_range not in (None, (a.months[0], a.months[-1])) and not self.busy:
            self.clear_job()  # the last job's progress belongs to other months

    def clear_job(self):
        """Forget the last job on screen: its progress bar and line, and its state line."""
        self.progress.hidden = True
        self.t_progress.text = ""
        if self.job_line:
            self.lines[3].text = ""
        self.job_line = False
        self.job_range = None

    def show_job(self, text):
        self.lines[3].text = text
        self.job_line = True

    def enter(self):
        a = self.app
        if a.transport == "usb":
            u = a.usb_printer
            self.t_where.text = "To %s over USB" % (
                u["name"] if u else "(no printer chosen)"
            )
        else:
            self.t_where.text = "To %s:%d over Wi-Fi" % (a.printer_host, a.printer_port)
        self.t_time.text = "About %d s a page to draw and send; uses real paper" % 6
        for t in self.lines:
            t.text = ""
        self.clear_job()
        self.b_cancel.set_enabled(False)
        self.say("Pick the months, then Print now (it checks first)")
        self.refresh()

    def check(self):
        self.say("Asking the printer...")
        self.ui.refresh_now()
        lines, problem = self.ui.check_printer()
        for t, s in zip(self.lines, lines + [""] * 4):
            t.text = s
        self.job_line = False
        ready = "Ready to print"
        if not self.app.ink_is_black:
            ready += (
                " in %s" % self.app.ink_name()
                if self.ui.printer_color
                else " in black (no color on this printer)"
            )
        self.say(problem or ready, bool(problem))
        return problem

    def cancel(self):
        self.cancel_asked = True

    def set_progress(self, done, total, text):
        self.progress.hidden = False
        self.progress.width = max(1, (W - 8) * done // max(1, total))
        self.t_progress.text = text

    def start(self):
        if self.busy:
            return
        problem = self.check()
        if problem:
            return
        self.busy = True
        self.cancel_asked = False
        m = self.app.months
        self.job_range = (m[0], m[-1])
        self.b_cancel.set_enabled(True)
        try:
            self.ui.run_print(self)
        finally:
            self.busy = False
            self.b_cancel.set_enabled(False)

    def back(self):
        if not self.busy:
            self.ui.show("main")


# ---------------------------------------------------------------------------------------
# The app


class UI:
    def __init__(self, app, display, fonts, mouse=None):
        self.app = app
        self.display = display
        self.fonts = fonts
        self.mouse = mouse
        self.root = displayio.Group()
        self.screens = {}
        self.printer_color = False  # the last printer checked takes colour pages
        for cls in (
            MainScreen,
            DatesScreen,
            PrinterScreen,
            ColorScreen,
            PreviewScreen,
            PrintScreen,
        ):
            s = cls(self)
            self.screens[s.name] = s
        self.current = None
        self.holder = displayio.Group()
        self.root.append(self.holder)
        if mouse is not None and mouse.tilegrid is not None:
            self.root.append(mouse.tilegrid)
        self.left_down = False
        self.running = True
        display.root_group = self.root
        self.show("main")

    def show(self, name):
        if self.current is not None:
            self.current.set_focus(None)
            self.holder.remove(self.current.group)
        self.current = self.screens[name]
        self.holder.append(self.current.group)
        self.current.enter()

    def refresh_now(self):
        """Show what was just drawn before a slow step (network, drawing a preview)."""
        auto = self.display.auto_refresh
        self.display.refresh()
        self.display.auto_refresh = auto

    # -- printer -------------------------------------------------------------------------

    def check_printer(self):
        """``(lines, problem)`` from the printer, or an error line if it can't be reached."""
        a = self.app
        problem = a.printer_problem()
        if problem:
            return [], problem
        printer = None
        self.printer_color = False
        try:
            printer = cal_print.open_for(a.settings["printer"])
            attrs = cal_print.query(printer)
            self.printer_color = cal_print.supports_color(attrs)
            return cal_print.summarize(attrs, a.settings["media"])
        except Exception as ex:  # shown to the user
            self.debug(ex)
            if a.transport == "usb":
                hint = "No answer from the USB printer: is it plugged in and on?"
            else:
                hint = "No answer from the printer: check the address and that it is on"
            return ["Can't reach %s" % a.printer_text(), str(ex)[:52]], hint
        finally:
            if printer is not None:
                cal_print.close(printer)

    def run_print(self, screen):
        """Send the chosen months as one job, with progress; then follow the job."""
        a = self.app
        months = list(a.months)
        n = len(months)
        color = (
            self.printer_color and not a.ink_is_black
        )  # else the grid and text print black
        if a.dirty:
            a.save()  # best effort: a read-only CPSAVES must not block printing
        t0 = time.monotonic()

        def on_page(i, total, month):
            screen.set_progress(
                i,
                total,
                "Page %d of %d: %s" % (i + 1, total, cal_app.MONTH_ABBR[month - 1]),
            )
            self.poll_cancel(screen)
            self.display.refresh()
            if screen.cancel_asked:
                raise cal_print.Cancelled()

        printer = None
        self.display.auto_refresh = False
        try:
            screen.say("Sending...")
            self.display.refresh()
            printer = cal_print.open_for(a.settings["printer"])
            gc.collect()
            job_id = cal_print.send(
                printer,
                a.pages(self.fonts, months, on_page, color),
                a.settings["media"],
                "Calendar %s" % a.months_text(),
                color,
            )
            screen.set_progress(
                n,
                n,
                "Sent %d page%s in %d s, job %s"
                % (n, "" if n == 1 else "s", time.monotonic() - t0, job_id),
            )
            screen.say("Waiting for the printer (Cancel stops the job)")
            self.display.refresh()
            self.follow_job(screen, printer, job_id)
        except cal_print.Cancelled:
            screen.say(
                "Cancelled before all pages were sent; sent pages may still print", True
            )
        except Exception as ex:  # shown to the user; never retried
            self.debug(ex)
            screen.say("Print failed: %s" % ex, True)
        finally:
            if printer is not None:
                cal_print.close(printer)
            self.display.auto_refresh = True

    def follow_job(self, screen, printer, job_id, timeout=300):
        t_end = time.monotonic() + timeout
        last = None
        failures = 0
        while time.monotonic() < t_end:
            try:
                state, reasons, done = cal_print.job_state(printer, job_id)
                failures = 0
            except Exception as ex:  # a status poll is safe to repeat
                self.debug(ex)
                failures += 1
                if failures > 2:
                    screen.say("Sent, but lost touch with the printer: %s" % ex, True)
                    return
                cal_print.close(printer)  # the next request opens a fresh connection
                time.sleep(1)
                continue
            text = "Job %s: %s%s" % (
                job_id,
                state,
                (" (%s)" % ", ".join(reasons)) if reasons else "",
            )
            if text != last:
                screen.show_job(text)
                last = text
            if done:
                screen.say("Done: job %s" % state, state != "completed")
                self.display.refresh()
                return
            self.display.refresh()
            for _ in range(20):  # ~2 s between polls, watching for Cancel
                self.poll_cancel(screen)
                if screen.cancel_asked:
                    screen.cancel_asked = False
                    try:
                        cal_print.cancel(printer, job_id)
                        screen.say("Cancel sent to the printer")
                    except Exception as ex:
                        self.debug(ex)
                        screen.say(
                            "Cancel failed: %s; cancel on the printer" % ex, True
                        )
                    self.display.refresh()
                    break
                time.sleep(0.1)
        screen.say("Stopped watching the job; check the printer")

    @staticmethod
    def debug(ex):
        """The full error on the serial console, when ``DEBUG`` is set."""
        if DEBUG:
            import traceback

            traceback.print_exception(ex)

    def poll_cancel(self, screen):
        """During a job: Esc, or a click on Cancel, sets ``screen.cancel_asked``."""
        n = supervisor.runtime.serial_bytes_available
        if n:
            data = sys.stdin.read(n)
            if "\x1b" in data:
                screen.cancel_asked = True
        if self.mouse is not None:
            btns = self.mouse.update()
            if btns is not None:
                down = "left" in btns
                if (
                    down
                    and not self.left_down
                    and screen.b_cancel.contains(self.mouse.x, self.mouse.y)
                ):
                    screen.cancel_asked = True
                self.left_down = down

    # -- input ---------------------------------------------------------------------------

    def handle_text(self, data):
        for k in parse_keys(data):
            self.current.key(k)

    def run(self):
        mouse_scan = time.monotonic()
        while self.running:
            n = supervisor.runtime.serial_bytes_available
            if n:
                self.handle_text(sys.stdin.read(n))
            m = self.mouse
            if m is not None:
                btns = m.update()
                if btns is not None:
                    down = "left" in btns
                    if down and not self.left_down:
                        self.current.click(m.x, m.y)
                    self.left_down = down
                    wheel = m.buffer[3] if len(m.buffer) > 3 else 0
                    if wheel:
                        self.current.wheel(wheel)
            else:
                time.sleep(0.02)
                if time.monotonic() - mouse_scan > 5:  # a mouse plugged in later
                    mouse_scan = time.monotonic()
                    self.find_mouse()

    def find_mouse(self):
        self.mouse = find_mouse()
        if self.mouse is not None and self.mouse.tilegrid is not None:
            self.root.append(self.mouse.tilegrid)


def find_mouse():
    try:
        from adafruit_usb_host_mouse import find_and_init_boot_mouse

        return find_and_init_boot_mouse()
    except Exception:  # no USB host, no library: keyboard only
        return None


def clock_today():
    """``cal_app.YearMonth`` from the AirLift's NTP time, else the board clock, else None."""
    try:
        from adafruit_esp32spi import adafruit_esp32spi

        t = adafruit_esp32spi.ESP_SPIcontrol().get_time()[0]
        found = cal_app.today_from_clock(t)
        if found is not None:
            return found
    except Exception:  # no network yet: fall back
        pass
    return cal_app.today_from_clock()


def main(app_dir=".", settings_path=cal_model.SETTINGS_PATH):
    display = setup_display()
    settings, err = cal_model.load_settings(settings_path)
    app_dir = app_dir.rstrip("/")  # "/" when the app is at the top of CIRCUITPY
    rules = cal_model.load_rules(app_dir + "/holidays_us.json")
    today = clock_today() if settings.get("year") is None else None
    app = cal_app.App(
        settings, rules, settings_path, today, app_dir + "/" + cal_app.ART_PATH
    )
    fonts = cal_layout.builtin_fonts()
    ui = UI(app, display, fonts, find_mouse())
    if err:
        ui.current.say(err, True)
    elif ui.mouse is None:
        ui.current.say("No mouse found: use Tab, Enter and the keyboard")
    gc.collect()
    ui.run()
    return ui
