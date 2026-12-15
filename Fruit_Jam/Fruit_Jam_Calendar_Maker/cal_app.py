# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-public-methods,too-many-return-statements,import-outside-toplevel
"""Calendar Maker app state and actions, with no display code.

Pure Python that runs unchanged on CircuitPython and CPython. Every action the UI offers is a
method here, so the logic can also run on a computer with CPython, or be driven from a
script on the board without a mouse. The UI (cal_ui.py) only calls these and redraws.

Methods that can fail return an error message (a short string for the status line), or
``None`` when they worked.
"""

import cal_art
import cal_layout
import cal_model

YEAR_MIN = 1900
YEAR_MAX = 2199
LABEL_MAX = 60  # characters in a special date's label
HOLIDAY_KEYS = ("federal", "observance", "fun", "show_observed")
MEDIA = ("na_letter_8.5x11in", "iso_a4_210x297mm")
MEDIA_NAMES = {"na_letter_8.5x11in": "Letter", "iso_a4_210x297mm": "A4"}
IMPORT_FILES = ("/sd/calendar_dates.txt", "/saves/calendar_dates.txt")
FALLBACK_YEAR = 2027  # when there is no saved year and no clock
ART_PATH = "art/blinka.bmp"  # the header art, relative to the app's folder
# The colours offered for the grid and text (the Color screen), 3 rows of 8: (name, 0xRRGGBB)
INK_PRESETS = (
    ("Black", 0x000000),
    ("Charcoal", 0x37474F),
    ("Slate", 0x546E7A),
    ("Navy", 0x1A237E),
    ("Blue", 0x1565C0),
    ("Sky", 0x0288D1),
    ("Teal", 0x00796B),
    ("Green", 0x2E7D32),
    ("Leaf", 0x558B2F),
    ("Olive", 0x827717),
    ("Gold", 0xC49000),
    ("Orange", 0xEF6C00),
    ("Rust", 0xBF360C),
    ("Red", 0xC62828),
    ("Maroon", 0x880E1F),
    ("Brown", 0x5D4037),
    ("Pink", 0xD81B60),
    ("Magenta", 0xAD1457),
    ("Plum", 0x7B1FA2),
    ("Purple", 0x6A1B9A),
    ("Indigo", 0x4527A0),
    ("Violet", 0x7E57C2),
    ("Mocha", 0x8D6E63),
    ("Grey", 0x757575),
)
INK_CHANNELS = ("Red", "Green", "Blue")
TRANSPORTS = ("wifi", "usb")
MONTH_ABBR = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


class YearMonth:
    def __init__(self, year, month):
        self.year, self.month = year, month


def today_from_clock(seconds=None):
    """``YearMonth`` from ``time.localtime(seconds)``, or ``None`` if the clock was never set
    (a board starts at 2000). On the Fruit Jam pass the AirLift's ``esp.get_time()[0]``.
    """
    import time

    t = time.localtime(seconds) if seconds is not None else time.localtime()
    return YearMonth(t.tm_year, t.tm_mon) if t.tm_year >= 2024 else None


def parse_color(value):
    """``value`` as a ``0xRRGGBB`` int: an int, or text ``#RRGGBB`` / ``RRGGBB`` (any case);
    ``None`` if it isn't one."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 <= value <= 0xFFFFFF else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("#"):
        text = text[1:]
    if len(text) != 6:
        return None
    try:
        return int(text, 16)
    except ValueError:
        return None


def parse_ip(text):
    """``text`` as a dotted IPv4 address string, or ``None`` if it isn't one."""
    parts = text.strip().split(".")
    if len(parts) != 4:
        return None
    for p in parts:
        if not p.isdigit() or len(p) > 3 or int(p) > 255:
            return None
    return ".".join(str(int(p)) for p in parts)


def date_text(entry):
    """``MM-DD`` for a repeating special date, ``YYYY-MM-DD`` for a one-off; a month note
    (``day`` ``None``) is ``Feb`` or ``2027 Feb``."""
    if entry.get("day") is None:
        s = MONTH_ABBR[entry["month"] - 1]
        return s if entry.get("year") is None else "%04d %s" % (entry["year"], s)
    s = "%02d-%02d" % (entry["month"], entry["day"])
    return s if entry.get("year") is None else "%04d-%s" % (entry["year"], s)


class App:
    """The settings being edited, plus everything derived from them.

    ``settings`` is a ``cal_model`` settings dict (``load_settings``), ``rules`` the loaded
    holiday rules. ``path`` is where :meth:`save` writes. ``today`` (anything with ``year`` and
    ``month``, see :func:`today_from_clock`) picks the year when the settings have none
    (``cal_model.default_year``); without it, ``FALLBACK_YEAR``. ``art_path`` is the
    header art's BMP file (Blinka), printed when :attr:`header_art` is on.
    """

    def __init__(
        self,
        settings,
        rules,
        path=cal_model.SETTINGS_PATH,
        today=None,
        art_path=ART_PATH,
    ):
        self.settings = settings
        self.rules = rules
        self.path = path
        self.art_path = art_path
        self._art = None  # (cal_art.Art or None, error or None), loaded on first use
        if settings.get("year") is None:
            settings["year"] = cal_model.default_year(today) if today else FALLBACK_YEAR
        self.dirty = False
        self._entries_key = None
        self._entries = None
        self._notes = None

    def _changed(self):
        self.dirty = True
        self._entries_key = None

    # -- year, layout, holidays ----------------------------------------------------------

    @property
    def year(self):
        return self.settings["year"]

    def set_year(self, year):
        """Set the year from an int or typed text. Returns an error message or ``None``."""
        try:
            year = int(year)
        except ValueError:
            return "Year must be a number"
        if not YEAR_MIN <= year <= YEAR_MAX:
            return "Year must be %d..%d" % (YEAR_MIN, YEAR_MAX)
        if year != self.settings["year"]:
            self.settings["year"] = year
            self._changed()
        return None

    def step_year(self, delta):
        return self.set_year(max(YEAR_MIN, min(YEAR_MAX, self.year + delta)))

    def holiday(self, key):
        return bool(self.settings["holidays"].get(key))

    def toggle_holiday(self, key):
        """Flip one of ``HOLIDAY_KEYS`` (a category, or ``show_observed``); returns the new
        value."""
        if key not in HOLIDAY_KEYS:
            raise ValueError(key)
        h = self.settings["holidays"]
        h[key] = not h.get(key)
        self._changed()
        return h[key]

    @property
    def weekend_shading(self):
        return bool(self.settings.get("weekend_shading"))

    def toggle_weekend_shading(self):
        self.settings["weekend_shading"] = not self.weekend_shading
        self._changed()
        return self.settings["weekend_shading"]

    # -- header art ----------------------------------------------------------------------

    @property
    def header_art(self):
        """``True`` when the header art (Blinka) is printed beside each month's title."""
        return bool(self.settings.get("header_art"))

    def toggle_header_art(self):
        """Turn the header art on or off. Returns why it can't be printed when it was just
        turned on and the file is missing or unreadable (see :meth:`art_problem`), else
        ``None``."""
        self.settings["header_art"] = not self.header_art
        self._changed()
        return self.art_problem()

    def art(self):
        """The header art as a ``cal_art.Art`` (loaded once), or ``None`` (turned off, or the
        file is missing or unreadable: see :meth:`art_problem`)."""
        if not self.header_art:
            return None
        if self._art is None:
            try:
                self._art = (cal_art.Art(self.art_path), None)
            except (OSError, ValueError) as ex:
                self._art = (None, "Art %s: %s" % (self.art_path, ex))
        return self._art[0]

    def art_problem(self):
        """Why the header art can't be printed (it is left out), or ``None``."""
        if not self.header_art:
            return None
        self.art()
        return self._art[1]

    # -- print colour ("ink": the grid and text) ------------------------------------------

    @property
    def ink(self):
        """The grid and text colour as ``0xRRGGBB`` (black if the setting is unreadable)."""
        v = parse_color(self.settings.get("ink"))
        return 0 if v is None else v

    def ink_rgb(self):
        v = self.ink
        return (v >> 16, v >> 8 & 0xFF, v & 0xFF)

    @property
    def ink_is_black(self):
        return self.ink == 0

    def ink_text(self):
        """``#RRGGBB``."""
        return "#%06X" % self.ink

    def ink_name(self):
        """The preset's name (``INK_PRESETS``), or ``#RRGGBB`` for any other colour."""
        for name, v in INK_PRESETS:
            if v == self.ink:
                return name
        return self.ink_text()

    def set_ink(self, value):
        """Set the colour from a ``0xRRGGBB`` int or ``#RRGGBB`` text. Returns an error
        message or ``None``."""
        v = parse_color(value)
        if v is None:
            return "Color must be 6 hex digits, like #1565C0"
        if v != self.ink or self.settings.get("ink") != "#%06X" % v:
            self.settings["ink"] = "#%06X" % v
            self._changed()
        return None

    def ink_channel(self, i):
        """Red (0), green (1) or blue (2) of the colour, 0 .. 255."""
        return self.ink_rgb()[i]

    def set_ink_channel(self, i, value):
        """Set one of red/green/blue (``i`` 0..2) from an int or typed text. Returns an error
        message or ``None``."""
        try:
            value = int(value)
        except ValueError:
            return "%s must be a number" % INK_CHANNELS[i]
        if not 0 <= value <= 255:
            return "%s must be 0..255" % INK_CHANNELS[i]
        rgb = list(self.ink_rgb())
        rgb[i] = value
        return self.set_ink(rgb[0] << 16 | rgb[1] << 8 | rgb[2])

    def step_ink_channel(self, i, delta):
        return self.set_ink_channel(i, max(0, min(255, self.ink_channel(i) + delta)))

    @property
    def monday_first(self):
        return self.settings["week_start"] == 0

    def set_monday_first(self, monday):
        ws = 0 if monday else 6
        if ws != self.settings["week_start"]:
            self.settings["week_start"] = ws
            self._changed()

    @property
    def media_name(self):
        return MEDIA_NAMES.get(self.settings["media"], self.settings["media"])

    def set_media(self, media):
        if media not in MEDIA:
            raise ValueError(media)
        if media != self.settings["media"]:
            self.settings["media"] = media
            self._changed()

    @property
    def months(self):
        """The months to print, as a range (``pages.from`` .. ``pages.to``)."""
        return cal_layout.settings_months(self.settings)

    def step_month(self, which, delta):
        """Move ``"from"`` or ``"to"`` by ``delta`` months (1..12), keeping from <= to."""
        a, b = self.months[0], self.months[-1]
        if which == "from":
            a = max(1, min(12, a + delta))
            b = max(a, b)
        else:
            b = max(1, min(12, b + delta))
            a = min(a, b)
        self.set_months(a, b)

    def set_months(self, first, last):
        """Print months ``first`` .. ``last`` (each kept in 1..12, and ``first <= last``)."""
        p = self.settings["pages"]
        a = max(1, min(12, first))
        b = max(a, min(12, last))
        if (a, b) != (p.get("from"), p.get("to")):
            p["from"], p["to"] = a, b
            self._changed()

    def months_text(self):
        m = self.months
        if len(m) == 1:
            return "%s %d" % (MONTH_ABBR[m[0] - 1], self.year)
        return "%s-%s %d" % (MONTH_ABBR[m[0] - 1], MONTH_ABBR[m[-1] - 1], self.year)

    # -- special dates -------------------------------------------------------------------

    @property
    def dates(self):
        """The special dates, month notes included (entries with ``day`` ``None``)."""
        return self.settings["special_dates"]

    def count_dates(self):
        """``(special dates, month notes)`` in the list."""
        notes = sum(1 for e in self.dates if e.get("day") is None)
        return len(self.dates) - notes, notes

    def sorted_dates(self):
        """``[(index, entry), ...]`` in calendar order (month, its notes before its days,
        day, one-offs by year)."""
        order = sorted(
            range(len(self.dates)),
            key=lambda i: (
                self.dates[i]["month"],
                self.dates[i].get("day") or 0,
                self.dates[i].get("year") or 0,
                self.dates[i]["label"],
            ),
        )
        return [(i, self.dates[i]) for i in order]

    @staticmethod
    def make_date(month, day, label, year=None):
        """A special-date entry from typed values (strings or ints), checked. ``day`` empty
        (``""`` or ``None``) makes a month note, printed under the month's title.
        Returns ``(entry, None)`` or ``(None, error message)``."""
        try:
            month = int(month)
            day = None if day is None or str(day).strip() == "" else int(day)
        except ValueError:
            return None, "Month and day must be numbers"
        if year is not None and year != "":
            try:
                year = int(year)
            except ValueError:
                return None, "Year must be a number"
            if not YEAR_MIN <= year <= YEAR_MAX:
                return None, "Year must be %d..%d" % (YEAR_MIN, YEAR_MAX)
        else:
            year = None
        label = " ".join(str(label).split())
        if not label:
            return None, "Type a label"
        if len(label) > LABEL_MAX:
            return None, "Label is longer than %d characters" % LABEL_MAX
        try:
            cal_model.check_special_date(month, day, year)
        except ValueError as ex:
            msg = str(ex)  # no str.capitalize() in CircuitPython
            return None, msg[:1].upper() + msg[1:]
        return {"month": month, "day": day, "label": label, "year": year}, None

    def add_date(self, month, day, label, year=None):
        """Add a special date. Returns ``(index, None)`` or ``(None, error message)``."""
        entry, err = self.make_date(month, day, label, year)
        if err:
            return None, err
        if entry in self.dates:
            return None, "That date is already in the list"
        self.dates.append(entry)
        self._changed()
        return len(self.dates) - 1, None

    def update_date(self, index, month, day, label, year=None):
        """Replace entry ``index``. Returns an error message or ``None``."""
        if not 0 <= index < len(self.dates):
            return "Pick a date in the list first"
        entry, err = self.make_date(month, day, label, year)
        if err:
            return err
        if entry != self.dates[index] and entry in self.dates:
            return "That date is already in the list"
        self.dates[index] = entry
        self._changed()
        return None

    def delete_date(self, index):
        if not 0 <= index < len(self.dates):
            return "Pick a date in the list first"
        del self.dates[index]
        self._changed()
        return None

    def import_dates(self, paths=IMPORT_FILES):
        """Add the dates from the first import file found in ``paths`` (``MM-DD label`` /
        ``YYYY-MM-DD label`` lines, ``MM label`` / ``YYYY-MM label`` for month notes,
        ``cal_model.parse_dates_lines``), skipping ones already
        listed. Returns ``(message, errors)``: a status line, and ``[(line, text), ...]``.
        """
        for path in paths:
            try:
                entries, errors = cal_model.load_dates_file(path)
            except OSError:
                continue
            added = 0
            for e in entries:
                if e not in self.dates:
                    self.dates.append(e)
                    added += 1
            if added:
                self._changed()
            msg = "%s: %d added, %d already listed" % (
                path,
                added,
                len(entries) - added,
            )
            if errors:
                msg += ", %d bad lines" % len(errors)
            return msg, errors
        return "No file: " + " or ".join(paths), []

    # -- printer -------------------------------------------------------------------------
    # Wi-Fi: an IP address and port. USB: IPP over USB to one printer on the Fruit Jam's USB
    # host, picked by VID/PID + serial number (``cal_print.find_usb_printers``).

    @property
    def transport(self):
        t = self.settings["printer"].get("transport")
        return t if t in TRANSPORTS else "wifi"

    def set_transport(self, transport):
        if transport not in TRANSPORTS:
            raise ValueError(transport)
        if self.settings["printer"].get("transport") != transport:
            self.settings["printer"]["transport"] = transport
            self._changed()

    @property
    def usb_printer(self):
        """The chosen USB printer as ``{"vid", "pid", "serial", "name"}``, or ``None``."""
        p = self.settings["printer"]
        if p.get("usb_vid") is None or p.get("usb_pid") is None:
            return None
        return {
            "vid": p["usb_vid"],
            "pid": p["usb_pid"],
            "serial": p.get("usb_serial"),
            "name": p.get("usb_name") or "%04x:%04x" % (p["usb_vid"], p["usb_pid"]),
        }

    def set_usb_printer(self, found):
        """Remember one of ``cal_print.find_usb_printers()``'s dicts as the USB printer."""
        p = self.settings["printer"]
        new = (found["vid"], found["pid"], found.get("serial"), found.get("name"))
        if (
            p.get("usb_vid"),
            p.get("usb_pid"),
            p.get("usb_serial"),
            p.get("usb_name"),
        ) != new:
            p["usb_vid"], p["usb_pid"], p["usb_serial"], p["usb_name"] = new
            self._changed()

    def printer_text(self):
        """Where printing goes, short: ``192.168.1.100:631`` or ``USB <printer name>``."""
        if self.transport == "usb":
            u = self.usb_printer
            return "USB " + (u["name"] if u else "(none chosen)")
        return "%s:%d" % (self.printer_host, self.printer_port)

    def printer_problem(self):
        """Why printing can't start with these settings, or ``None``."""
        if self.transport == "usb" and self.usb_printer is None:
            return "No USB printer chosen: Printer setup, Find printer"
        return None

    @property
    def printer_host(self):
        return self.settings["printer"]["host"]

    @property
    def printer_port(self):
        return int(self.settings["printer"]["port"])

    @property
    def printer_path(self):
        return self.settings["printer"].get("path") or "/ipp/print"

    def set_printer(self, host, port=631, path=None):
        """Set the printer's IP address and port (typed text) and, from a network search, its
        IPP path. Without ``path`` a new address goes back to the usual ``/ipp/print``.
        Returns an error message or ``None``."""
        ip = parse_ip(str(host))
        if ip is None:
            return "Printer address must be an IP like 192.168.1.100"
        try:
            port = int(port)
        except ValueError:
            return "Port must be a number"
        if not 1 <= port <= 65535:
            return "Port must be 1..65535"
        p = self.settings["printer"]
        if path is None:
            path = self.printer_path if ip == p["host"] else "/ipp/print"
        path = "/" + str(path).lstrip("/")
        if (p["host"], p["port"], p.get("path")) != (ip, port, path):
            p["host"], p["port"], p["path"] = ip, port, path
            self._changed()
        return None

    def use_network_printer(self, found):
        """Use one of ``cal_print.find_network_printers()``'s printers (the user's pick)."""
        return self.set_printer(found["ip"], found["port"], found.get("path"))

    # -- derived -------------------------------------------------------------------------

    def entries(self):
        """``cal_model.year_entries`` for the current settings (cached until a change)."""
        key = self.year
        if self._entries_key != key or self._entries is None:
            self._entries = cal_model.year_entries(self.year, self.settings, self.rules)
            self._entries_key = key
            self._notes = None
        return self._entries

    def month_entries(self, month):
        return cal_model.month_labels(self.entries(), month)

    def notes(self):
        """``cal_model.month_notes`` for the current settings (cached with :meth:`entries`)."""
        self.entries()
        if self._notes is None:
            self._notes = cal_model.month_notes(self.year, self.settings)
        return self._notes

    def month_notes(self, month):
        """The notes printed under ``month``'s title: ``[label, ...]``."""
        return self.notes().get(month, [])

    def pages(self, fonts, months=None, on_page=None, color=False):
        """The lazy page generator for printing ``months`` (default: the chosen range).
        ``color``: the printer prints colour, so the grid and text use :attr:`ink`; without
        it they print black."""
        return cal_layout.month_pages(
            self.year,
            self.months if months is None else months,
            self.entries(),
            fonts,
            self.settings["week_start"],
            self.settings["media"],
            on_page=on_page,
            weekend_shading=self.weekend_shading,
            notes=self.notes(),
            art=self.art(),
            ink=self.ink_rgb() if color else None,
        )

    # -- saving --------------------------------------------------------------------------

    def save(self):
        """Write the settings to ``path``. Returns an error message or ``None``."""
        try:
            cal_model.save_settings(self.settings, self.path)
        except OSError as ex:
            if getattr(ex, "errno", None) == 30 or "30" in str(ex):  # EROFS
                return "Can't save: CPSAVES is read-only (Remount)"
            return "Can't save: %s" % ex
        self.dirty = False
        return None
