# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel
"""Calendar Maker model: month grids, holidays, special dates and settings.

Pure Python that runs unchanged on CircuitPython and CPython. The date math comes from
two libraries:

* ``adafruit_calendar`` (a port of CPython's ``calendar``) for grids, names and month lengths;
* ``adafruit_dateutil`` (``relativedelta``, ``easter``) for holiday rules.

Weekdays use CPython's numbering, **Monday = 0 .. Sunday = 6** (``adafruit_calendar.SUNDAY``).

Holiday rules are data (``holidays_us.json``). Each rule is one of:

* ``"rule": {...}``: ``relativedelta`` keywords applied to January 1st of the year, e.g.
  ``{"month": 11, "day": 1, "weekday": "TH(+4)"}`` is Thanksgiving. ``weekday`` is written
  as in dateutil: ``"TU"``, ``"MO(-1)"``;
* ``"easter": n``: ``n`` days after Western Easter (negative is before).

Optional keys: ``"category"`` (``federal``, ``observance``, ``fun``...), ``"observed": true``
(a federal day on a Saturday is observed on the Friday before, on a Sunday the Monday after),
``"since": year`` (first year the rule applies) and ``"years": "even"`` / ``"odd"``.

Results are plain ``(month, day)`` keys, so they don't depend on which ``date`` class built
them. Relativedeltas are always applied as ``rd + date``, which works on every build.
"""

import json
import sys

import adafruit_calendar as calendar
from adafruit_dateutil.easter import easter
from adafruit_dateutil.relativedelta import FR, MO, SA, SU, TH, TU, WE, relativedelta

SETTINGS_VERSION = 1
SETTINGS_PATH = "/saves/calendar_data.json"
RULES_PATH = "holidays_us.json"

# The order labels are listed in a day cell: special dates first, then these categories.
CATEGORY_ORDER = ("federal", "observance", "fun")

DEFAULT_SETTINGS = {
    "version": SETTINGS_VERSION,
    "year": None,  # None: default_year() at start-up
    "week_start": calendar.SUNDAY,  # Monday = 0 .. Sunday = 6
    "media": "na_letter_8.5x11in",
    "font": "builtin",  # the firmware's built-in font
    "weekend_shading": False,  # light grey Saturday/Sunday columns (a checkbox in the UI)
    "header_art": True,  # Blinka (art/blinka.bmp) beside each month's title (a checkbox in the UI)
    "ink": "#000000",  # the colour the grid and text print in ("#RRGGBB"; black on mono printers)
    "holidays": {
        "federal": True,
        "observance": True,
        "fun": False,
        "show_observed": False,
    },
    "pages": {"cover": False, "from": 1, "to": 12},
    "special_dates": [],
    "printer": {
        "transport": "wifi",
        "host": "192.168.1.100",
        "port": 631,
        "path": "/ipp/print",  # the IPP resource (mDNS TXT "rp"); almost always this
        "usb_vid": None,
        "usb_pid": None,
        "usb_serial": None,
        "usb_name": None,  # what the printer calls itself (manufacturer, product), to show
    },
}

_WEEKDAYS = {"MO": MO, "TU": TU, "WE": WE, "TH": TH, "FR": FR, "SA": SA, "SU": SU}

# The date class handed to relativedelta: adafruit_datetime's on CircuitPython, datetime's on
# CPython. Chosen on first use.
_date_class = None


def _date():
    global _date_class  # pylint: disable=global-statement
    if _date_class is None:
        if sys.implementation.name == "circuitpython":
            from adafruit_datetime import date
        else:
            from datetime import date
        _date_class = date
    return _date_class


# ---------------------------------------------------------------------------------------
# Grids and names


def month_grid(year, month, week_start=calendar.SUNDAY):
    """Weeks of day numbers; 0 for days outside the month (``Calendar.monthdayscalendar``)."""
    return calendar.Calendar(week_start).monthdayscalendar(year, month)


def month_cells(year, month, week_start=calendar.SUNDAY):
    """Weeks of ``(year, month, day)``, including the neighbouring months' days that fill the
    first and last week (``Calendar.itermonthdays3``)."""
    weeks = []
    week = []
    for ymd in calendar.Calendar(week_start).itermonthdays3(year, month):
        week.append(ymd)
        if len(week) == 7:
            weeks.append(week)
            week = []
    return weeks


def weekday_names(week_start=calendar.SUNDAY, names=None):
    """The seven day names in column order, starting with ``week_start``."""
    if names is None:
        names = calendar.day_name
    return [names[(week_start + i) % 7] for i in range(7)]


def month_name(month):
    return calendar.month_name[month]


def prev_month(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def next_month(year, month):
    return (year + 1, 1) if month == 12 else (year, month + 1)


def default_year(now):
    """The year to start on: ``now``'s year, or the next one from October on.
    ``now`` is anything with ``year`` and ``month`` (a date, or ``time.localtime()``'s
    ``tm_year``/``tm_mon`` wrapped by the caller)."""
    return now.year + 1 if now.month >= 10 else now.year


# ---------------------------------------------------------------------------------------
# Holiday rules


def parse_weekday(text):
    """``"TH"``, ``"TH(+4)"``, ``"MO(-1)"`` -> the dateutil weekday object."""
    s = text.strip().upper()
    name = s[:2]
    if name not in _WEEKDAYS:
        raise ValueError("bad weekday: %r" % text)
    wd = _WEEKDAYS[name]
    rest = s[2:].strip()
    if not rest:
        return wd
    if not (rest.startswith("(") and rest.endswith(")")):
        raise ValueError("bad weekday: %r" % text)
    try:
        n = int(rest[1:-1])
    except ValueError:
        raise ValueError("bad weekday: %r" % text) from None
    if n == 0:
        raise ValueError("bad weekday: %r" % text)
    return wd(n)


def _relativedelta(rule):
    kw = {}
    for key, value in rule.items():
        kw[key] = parse_weekday(value) if key == "weekday" else value
    return relativedelta(**kw)


def load_rules(path=RULES_PATH):
    """Holiday rules from a JSON file: a list of dicts, with the ``relativedelta`` already
    built (key ``"rd"``)."""
    with open(path) as f:
        data = json.load(f)
    return prepare_rules(data["holidays"])


def prepare_rules(rules):
    """Check rules and build each one's ``relativedelta`` once. Raises ``ValueError``."""
    out = []
    for r in rules:
        if "name" not in r:
            raise ValueError("rule without a name: %r" % (r,))
        r = dict(r)
        if "rule" not in r and "easter" not in r:
            raise ValueError("rule needs 'rule' or 'easter': %r" % r["name"])
        try:
            if "rule" in r:
                r["rd"] = _relativedelta(r["rule"])
            else:
                r["rd"] = relativedelta(days=r["easter"])
            # relativedelta checks some fields only when applied (month=13, unknown keys)
            _ = r["rd"] + _date()(2000, 1, 1)
        except (TypeError, ValueError, OverflowError) as ex:
            raise ValueError("bad rule %r: %s" % (r["name"], ex)) from None
        years = r.get("years")
        if years not in {None, "even", "odd"}:
            raise ValueError("bad 'years' in %r" % r["name"])
        out.append(r)
    return out


def _applies(rule, year):
    if year < rule.get("since", 1):
        return False
    years = rule.get("years")
    if years == "even":
        return year % 2 == 0
    if years == "odd":
        return year % 2 == 1
    return True


def rule_date(rule, year):
    """The rule's ``(year, month, day)`` in ``year``, or ``None`` if it doesn't apply then."""
    if not _applies(rule, year):
        return None
    if "easter" in rule:
        base = easter(year)
    else:
        base = _date()(year, 1, 1)
    d = rule["rd"] + base
    return d.year, d.month, d.day


def _observed(ymd):
    """The weekday a holiday on ``ymd`` is observed: Saturday -> Friday, Sunday -> Monday,
    else ``None``."""
    wd = calendar.weekday(*ymd)
    if wd == calendar.SATURDAY:
        shift = -1
    elif wd == calendar.SUNDAY:
        shift = 1
    else:
        return None
    d = relativedelta(days=shift) + _date()(*ymd)
    return d.year, d.month, d.day


def holidays(year, rules, categories=("federal", "observance"), show_observed=False):
    """``[(month, day, name, category), ...]`` for ``year``, in rule order (not sorted).

    Observed days are named ``"<name> (observed)"``. They can fall in another year: New
    Year's Day on a Saturday is observed on December 31st of the year before, so that day is
    listed in the earlier year's calendar."""
    out = []
    for r in rules:
        cat = r.get("category", "")
        if cat not in categories:
            continue
        ymd = rule_date(r, year)
        if ymd is not None and ymd[0] == year:
            out.append((ymd[1], ymd[2], r["name"], cat))
        if not (show_observed and r.get("observed")):
            continue
        for y in (year, year + 1):  # Jan 1 of next year can be observed on Dec 31
            ymd = rule_date(r, y)
            obs = ymd and _observed(ymd)
            if obs and obs[0] == year:
                out.append((obs[1], obs[2], r["name"] + " (observed)", cat))
    return out


# ---------------------------------------------------------------------------------------
# Special dates


def special_date_day(entry, year):
    """The ``(month, day)`` an entry falls on in ``year``, or ``None``.

    ``entry`` is ``{"month", "day", "label", "year"}``; ``year`` ``None`` repeats every year.
    ``day`` ``None`` is a month note (:func:`month_notes`), not on any day. A repeating
    February 29th appears only in leap years."""
    if entry.get("year") not in {None, year} or entry.get("day") is None:
        return None
    m, d = entry["month"], entry["day"]
    if m == 2 and d == 29 and not calendar.isleap(year):
        return None
    return m, d


def check_special_date(month, day, year=None):
    """Raise ``ValueError`` unless ``month``/``day`` (in ``year``, or any leap year) exist.
    ``day`` ``None`` (a month note) checks only the month."""
    if not 1 <= month <= 12:
        raise ValueError("month must be 1..12")
    if day is None:
        return
    ndays = calendar.monthrange(2000 if year is None else year, month)[1]
    if not 1 <= day <= ndays:
        raise ValueError("day must be 1..%d" % ndays)


def parse_dates_line(line):
    """One import-file line -> an entry dict, or ``None`` for a blank line or ``#`` comment.

    Forms: ``MM-DD label`` (every year) and ``YYYY-MM-DD label`` (that year only); a month
    note (``day`` ``None``, printed under the month's title) is ``MM label`` or
    ``YYYY-MM label``. Raises ``ValueError`` for anything else."""
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    parts = s.split(None, 1)
    if len(parts) < 2:
        raise ValueError("needs a date and a label")
    date_s, label = parts[0], parts[1].strip()
    fields = date_s.split("-")
    if not all(f.isdigit() for f in fields) or len(fields) not in {1, 2, 3}:
        raise ValueError("date must be MM-DD, YYYY-MM-DD, MM or YYYY-MM")
    if len(fields) == 1 and len(fields[0]) > 2:
        raise ValueError("a month note's month must be MM")
    nums = [int(f) for f in fields]
    year = None
    if len(nums) == 3 or (
        len(nums) == 2 and len(fields[0]) == 4
    ):  # YYYY-MM-DD, YYYY-MM
        if len(fields[0]) != 4:
            raise ValueError("year must have 4 digits")
        year = nums.pop(0)
        if not 1 <= year <= 9999:
            raise ValueError("year must be 1..9999")
    month, day = nums if len(nums) == 2 else (nums[0], None)
    check_special_date(month, day, year)
    return {"month": month, "day": day, "label": label, "year": year}


def parse_dates_lines(lines):
    """Entries and errors from import-file lines: ``(entries, [(line_number, message), ...])``."""
    entries = []
    errors = []
    for n, line in enumerate(lines, 1):
        try:
            e = parse_dates_line(line)
        except ValueError as ex:
            errors.append((n, str(ex)))
            continue
        if e is not None:
            entries.append(e)
    return entries, errors


def load_dates_file(path):
    """Parse an import file (``/sd/calendar_dates.txt``...) line by line."""
    with open(path) as f:
        return parse_dates_lines(f)


# ---------------------------------------------------------------------------------------
# Labels for a year


SPECIAL = "special"  # the kind of a user's special date in year_entries()


def year_entries(year, settings, rules):
    """``{(month, day): [(label, kind), ...]}`` for ``year``. ``kind`` is ``SPECIAL`` for the
    user's special dates, else the holiday's category. Special dates come first, then holidays
    in ``CATEGORY_ORDER``, each group in the order given."""
    hs = settings.get("holidays", {})
    cats = [c for c in CATEGORY_ORDER if hs.get(c)]
    out = {}
    for e in settings.get("special_dates", ()):
        md = special_date_day(e, year)
        if md is not None:
            out.setdefault(md, []).append((e["label"], SPECIAL))
    found = holidays(year, rules, cats, hs.get("show_observed", False))
    for cat in cats:
        for m, d, name, c in found:
            if c == cat:
                out.setdefault((m, d), []).append((name, cat))
    return out


def month_notes(year, settings):
    """``{month: [label, ...]}``: the month notes (special dates with ``day`` ``None``, e.g.
    "Black History Month") that apply in ``year``, in list order. They print under the month's
    title, not in a day cell."""
    out = {}
    for e in settings.get("special_dates", ()):
        if e.get("day") is None and e.get("year") in {None, year}:
            out.setdefault(e["month"], []).append(e["label"])
    return out


def year_labels(year, settings, rules):
    """``{(month, day): [label, ...]}``: :func:`year_entries` without the kinds."""
    return {
        md: [e[0] for e in v] for md, v in year_entries(year, settings, rules).items()
    }


def month_labels(labels, month):
    """``{day: [...]}`` for one month of a :func:`year_labels` or :func:`year_entries` result."""
    return {d: v for (m, d), v in labels.items() if m == month}


# ---------------------------------------------------------------------------------------
# Settings


def _merge(defaults, saved):
    out = {}
    for key, value in defaults.items():
        if key in saved and isinstance(value, dict) and isinstance(saved[key], dict):
            out[key] = _merge(value, saved[key])
        elif key in saved:
            out[key] = saved[key]
        elif isinstance(value, (dict, list)):
            out[key] = json.loads(json.dumps(value))  # a fresh copy
        else:
            out[key] = value
    return out


def new_settings():
    return _merge(DEFAULT_SETTINGS, {})


def load_settings(path=SETTINGS_PATH):
    """Saved settings merged over the defaults. A missing or unreadable file gives the
    defaults. Returns ``(settings, error_message_or_None)``."""
    try:
        with open(path) as f:
            saved = json.load(f)
    except OSError:
        return new_settings(), None
    except ValueError as ex:
        return new_settings(), "bad settings file: %s" % ex
    if not isinstance(saved, dict):
        return new_settings(), "bad settings file: not an object"
    return _merge(DEFAULT_SETTINGS, saved), None


def save_settings(settings, path=SETTINGS_PATH):
    with open(path, "w") as f:
        json.dump(settings, f)


# ---------------------------------------------------------------------------------------
# Command line / REPL check


def main(year, settings=None, rules=None):
    """Print the year's labels, one per line (for checking; not used while printing)."""
    if settings is None:
        settings = new_settings()
    if rules is None:
        rules = load_rules()
    for m, notes in sorted(month_notes(year, settings).items()):
        print("%04d-%02d     (month)  %s" % (year, m, "; ".join(notes)))
    labels = year_labels(year, settings, rules)
    for md in sorted(labels):
        wd = calendar.day_abbr[calendar.weekday(year, md[0], md[1])]
        print("%04d-%02d-%02d %s  %s" % (year, md[0], md[1], wd, "; ".join(labels[md])))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 2027)
