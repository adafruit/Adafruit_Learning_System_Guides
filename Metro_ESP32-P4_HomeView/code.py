# SPDX-FileCopyrightText: Copyright (c) 2026 Liz Clark for Adafruit Industries
# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
# SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-branches,too-many-locals,too-many-statements,too-many-lines

"""
Home dashboard code for the Metro ESP32-P4: Liz's config-driven dashboard, plus
sheets (charts, overview, moon calendar, system, settings), the Rooms sub-menu,
the music player, the NeoPixel ring, a USB keyboard and the SD slideshow.
"""

import gc
import json
import math
import os
import time
import board
import displayio
import framebufferio
import mipidsi
import rtc
import supervisor
import vectorio
import wifi
import adafruit_connection_manager
import adafruit_requests
import adafruit_minimqtt.adafruit_minimqtt as MQTT
from adafruit_io.adafruit_io import IO_HTTP, IO_MQTT
from adafruit_io.adafruit_io_errors import AdafruitIO_MQTTError, AdafruitIO_RequestError
import adafruit_ili9881
import adafruit_gt911
import digitalio
import neopixel
import usb_host
from adafruit_display_shapes.roundrect import RoundRect
from adafruit_display_shapes.multisparkline import MultiSparkline
from adafruit_displayio_layout.widgets.switch_round import SwitchRound
from adafruit_displayio_layout.layouts.grid_layout import GridLayout
from adafruit_displayio_layout.layouts.page_layout import PageLayout
from tiles import (WHITE, GREY, GREEN, YELLOW, ORANGE, RED, BLUE, TILE_COLOR, SMALL, MEDIUM,
                   LARGE, text, circle, mix, format_time, Gauge, TempTile, LightTile,
                   PhotoTile, WeatherTile, ForecastTile, ConditionTile, HistoryTile,
                   GraphTile, ClockTile, LiveTile, MoonTile, TimerTile, timer_text, make_ring,
                   moon_phase, moon_palette, draw_moon, QUARTER_NAMES, band, TRACK)
from hub_keyboard import Keyboard
from hub_gamepad import Gamepad
from hub_ring import Ring, RingPanel, COLOR_NAMES
from hub_sound import Microphone
import hub_sd
from hub_sd import mount_sd, find_images, find_mp3s, Slideshow
from hub_music import Player, MusicPage, EqSheet

# ---------- Settings ----------
# Tabs, tiles, feeds, colors and sample values all come from this file:
CONFIG_FILE = "/config.json"
TAB_BG, TAB_ACTIVE = TILE_COLOR, 0x636366
MARGIN = 30        # outer edge spacing
PAD = 10           # half the gap between tiles
HEADER_H = 120     # space above the page content
TAB_W, TAB_H = 104, 60  # 8 tabs x 104 fits between the header boxes
MAX_TABS = 8       # the bar holds this many; the Rooms sub-menu pushes the rest off
ROOMS = "Rooms"    # the tab that stands for every tab with "group": "Rooms" in config.json
HEADER_BOX_W = 190  # width of the title and clock boxes (fits "Grow Room")
REFRESH_FPS = 15   # screen redraws per second (the main loop calls display.refresh())
METER_FPS = 20     # meter updates per second, on the Music tab
PRELOAD_RESERVE = 2500 * 1024       # RAM kept free when preloading slideshow pictures
MUSIC_FPS = 4      # screen redraws per second while music plays and nothing animates:
                   # on this firmware a redraw blocks the audio refill (see Mikey's
                   # circuitpython PR 11923), so redraw as rarely as the screen allows
NEOPIXEL_PIN = board.D13   # the ring's data-in pin (D13 is also the red LED's pin)
I2S_PINS = (board.A0, board.A1, board.A2)   # amp: BCLK, LRC, DIN (same as Winamp)
TAP_PX = 18        # finger travel (px) before a touch stops counting as a tap
SWIPE_PX = 120     # horizontal travel (px) that counts as a swipe...
FLICK = 600        # ...or a release velocity (px/s) that does, however short
PULL_PX = 140      # downward travel that closes a sheet (or a fast flick down)
NET_TIMEOUT = 0.1  # max time each MQTT check may block, in seconds
HISTORY_HOURS = 24 # span of the chart sheet opened by tapping a gauge
CLOCK_EVERY = 60 * 60    # seconds between clock syncs (the board keeps time in between)
WEATHER_EVERY = 15 * 60  # seconds between weather updates
HISTORY_EVERY = 15 * 60  # seconds between updates of the 24-hour graphs
TIME_URL = ("https://io.adafruit.com/api/v2/{}/integrations/time/strftime"
            "?fmt=%25s+%25z")  # asks for "Unix time, UTC offset", e.g. "1762367412 -0500"
# The parts of Adafruit IO's weather that get used -> hours from now
WEATHER_HOURS = {"current": 0, "forecast_hours_6": 6, "forecast_hours_12": 12}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December")

BUILD = "2026-12-10c"   # printed at boot so you can tell which code.py is running
print("Home Hub", BUILD)
with open(CONFIG_FILE) as config_file:
    config = json.load(config_file)
TABS = [tab["name"] for tab in config["tabs"]]     # every page, in swipe order
WEATHER_ID = os.getenv("ADAFRUIT_AIO_WEATHER_ID")   # in settings.toml, like the AIO key
if WEATHER_ID is None:
    print("Add ADAFRUIT_AIO_WEATHER_ID to settings.toml for the weather tiles")
ROOM_TABS = [tab["name"] for tab in config["tabs"] if tab.get("group") == ROOMS]
BACKLIGHT = config.get("backlight", {})   # day/night brightness + sleep, see set_backlight
SLEEP_DEFAULT = BACKLIGHT.get("sleep_after_minutes", 20)   # restored when the toggle goes back on
RING = config.get("neopixels", {})        # pixel count, brightness, gauge sources
MUSIC = config.get("music", {})           # folder, volume, click sounds
SLIDES = config.get("slideshow", {})      # folder, seconds per picture, idle minutes


def tab_spec(name):
    return next(t for t in config["tabs"] if t["name"] == name)


def config_feeds():
    """Every feed named anywhere in config.json (tiles, weather readings, graphs,
    overviews). Subscribed to at boot, whichever pages are built."""
    feeds = set()
    for the_tab in config["tabs"]:
        for spec in the_tab.get("tiles", []):
            if "feed" in spec:
                feeds.add(spec["feed"])
            for reading in spec.get("readings", []):
                feeds.add(reading["feed"])
            for line in spec.get("series", []):
                feeds.add(line["feed"])
        for line in the_tab.get("overview", {}).get("series", []):
            feeds.add(line["feed"])
    return feeds


ALL_FEEDS = config_feeds()


def parse_color(color):
    """A color from config.json: a palette name like "color1", or hex like "#30D158"
    or "0x30D158"."""
    color = config.get("colors", {}).get(color, color)  # look up palette names
    return int(color.lstrip("#"), 16)


def parse_bands(bands):
    """Gauge bands from config.json: the name of an entry in its "bands" section, or
    a list of [upper limit, status, color], where a null limit means "anything higher".
    No bands at all gives a plain blue gauge."""
    if isinstance(bands, str):
        bands = config["bands"][bands]
    return [(float("inf") if limit is None else limit, status, parse_color(color))
            for limit, status, color in bands] or [(float("inf"), "", BLUE)]


# ---------- Display and touch ----------
# Release any display and its resources kept from an earlier run.
if supervisor.runtime.display:
    supervisor.runtime.display.deinit()
i2c = board.I2C()
bus = mipidsi.Bus(
    minimum_frequency=adafruit_ili9881.RaspberryPiTouchDisplay2.MINIMUM_BUS_FREQUENCY,
    num_lanes=2,
)
# 16-bit: videocore live video needs an RGB565 framebuffer (per the ILI9881
# driver docs), and it's 900 KB less RAM than 24-bit.
panel = adafruit_ili9881.RaspberryPiTouchDisplay2(bus, i2c, color_depth=16)
display = framebufferio.FramebufferDisplay(panel, rotation=90)
# Show the REPL and errors on this display.
supervisor.runtime.display = display
# Manual refresh, as Winamp does: the main loop calls display.refresh() REFRESH_FPS
# times a second, so drawing never competes with touch and audio in between.
display.auto_refresh = False
ts = adafruit_gt911.GT911(i2c, rotation=90)
W, H = display.width, display.height


# ---------- Header: title + date box (left), clock box (right) ----------
class GradientBands(displayio.Group):
    """A top-to-bottom gradient as a stack of flat vectorio bands: no bitmap, so
    nothing for the LVGL display engine to keep a copy of. set_colors() recolors
    the bands in place."""

    def __init__(self, width, height, the_start, end, bands=90, x=0, y=0):
        super().__init__(x=x, y=y)
        self.palettes = []
        band_h = -(-height // bands)
        for i in range(bands):
            palette = displayio.Palette(1)
            self.palettes.append(palette)
            self.append(vectorio.Rectangle(pixel_shader=palette, width=width, height=band_h,
                                           x=0, y=i * band_h))
        self.set_colors(the_start, end)

    def set_colors(self, the_start, end):
        self.start, self.end = the_start, end
        the_last = len(self.palettes) - 1
        for i, palette in enumerate(self.palettes):
            palette[0] = mix(the_start, end, i / the_last)


# Settings changed on the hub (the background colors) are kept on the microSD
# card, since CIRCUITPY is read-only to code while USB is connected. The card
# is mounted first so they can be read.
hub_sd.SD_FREQUENCY = config.get("sd_frequency", 25_000_000)   # lower it if the card drops out
sd_error = mount_sd()
PREFS_FILE = "/sd/hub_settings.json"
prefs = {}
try:
    with open(PREFS_FILE) as prefs_file:
        prefs = json.load(prefs_file)
    print("Settings loaded from", PREFS_FILE)
except (OSError, ValueError):
    pass


prefs_dirty = False


def save_prefs():
    """Write the settings to the card - later, if music is streaming from it."""
    global prefs_dirty  # pylint: disable=global-statement
    if player.state == "play":
        prefs_dirty = True
        return
    prefs_dirty = False
    try:
        with open(PREFS_FILE, "w") as the_prefs_file:
            json.dump(prefs, the_prefs_file)
    except OSError as e:
        print("Couldn't save settings to the card:", e)


DEFAULT_BACKGROUND = [parse_color(color) for color in config["background"]]
ALARM_VOLUME = prefs.get("alarm_volume", 0.7)   # the timer chime's level, set on its sheet
background = GradientBands(W, H, *prefs.get("background", DEFAULT_BACKGROUND))
title_box = RoundRect(MARGIN, 10, HEADER_BOX_W, 100, 28, fill=TILE_COLOR)
clock_box = RoundRect(W - MARGIN - HEADER_BOX_W, 10, HEADER_BOX_W, 100, 28, fill=TILE_COLOR)
title_label = text("Home", MEDIUM, WHITE, (0, 0), (MARGIN + 20, 23))
date_label = text("--", SMALL, GREY, (0, 0), (MARGIN + 20, 75))
status_dot = circle(7, MARGIN + HEADER_BOX_W - 24, 86, RED)  # green when MQTT is connected
clock = text("--:--", MEDIUM, WHITE, (0.5, 0.5), (W - MARGIN - HEADER_BOX_W // 2, 60))

# ---------- Tab bar (centered), with a highlight pill that slides ----------
# The room tabs fold into one "Rooms" entry. Tapping it expands the bar in
# place into the rooms, which pushes the last tabs off the bar (it holds
# MAX_TABS); tapping any tab that isn't a room collapses it again. Swipes and
# the keyboard step through every page in TABS order either way.
def bar_entries(expanded):
    """The names on the bar, left to right, collapsed or expanded."""
    entries = []
    for name in TABS:
        if name not in ROOM_TABS:
            entries.append(name)
        elif expanded:
            entries.append(name)
        elif ROOMS not in entries:
            entries.append(ROOMS)
    return entries[:MAX_TABS]


class TabBar(displayio.Group):
    def __init__(self):
        super().__init__(y=30)
        self.entries = []
        self.bgs = {}
        for expanded in (False, True):   # one background per width the bar can have
            the_count = len(bar_entries(expanded))
            if the_count not in self.bgs:
                self.bgs[the_count] = RoundRect(0, 0, TAB_W * the_count, TAB_H, TAB_H // 2,
                                                fill=TAB_BG)
                self.append(self.bgs[the_count])
        # a slightly lighter band behind the rooms, so the sub-menu reads as one
        self.sub_bg = RoundRect(0, 3, TAB_W * max(1, len(ROOM_TABS)), TAB_H - 6, (TAB_H - 6) // 2,
                                fill=0x2A2A2E)
        self.append(self.sub_bg)
        self.highlight = RoundRect(4, 4, TAB_W - 8, TAB_H - 8, (TAB_H - 8) // 2, fill=TAB_ACTIVE)
        self.append(self.highlight)
        self.labels = {}
        for name in TABS + [ROOMS]:
            self.labels[name] = text(name, SMALL, WHITE, (0.5, 0.5), (0, TAB_H // 2))
            self.append(self.labels[name])
        self.expanded = None
        self.layout(False, TABS[0])

    def layout(self, expanded, active):
        """Arrange the bar for the active page (a room expands it)."""
        self.expanded = expanded
        self.entries = bar_entries(expanded)
        the_count = len(self.entries)
        self.x = (W - TAB_W * the_count) // 2
        for n, bg in self.bgs.items():
            bg.hidden = n != the_count
        for name, label in self.labels.items():
            label.hidden = name not in self.entries
            if not label.hidden:
                label.anchored_position = (self.entries.index(name) * TAB_W + TAB_W // 2,
                                           label.anchored_position[1])
        rooms_on_bar = [name for name in self.entries if name in ROOM_TABS]
        self.sub_bg.hidden = not (expanded and rooms_on_bar)
        if rooms_on_bar:
            self.sub_bg.x = self.entries.index(rooms_on_bar[0]) * TAB_W
        if active in self.entries:
            self.highlight.hidden = False
            self.highlight.x = self.entries.index(active) * TAB_W + 4
        else:
            self.highlight.hidden = True   # a page that's been pushed off the bar

    def entry_at(self, x, y):
        """The name under a screen point, or None."""
        bar_x = x - self.x
        if 0 <= bar_x < TAB_W * len(self.entries) and self.y <= y < self.y + TAB_H:
            return self.entries[bar_x // TAB_W]
        return None


tab_bar = TabBar()
last_room = ROOM_TABS[0] if ROOM_TABS else None   # where a tap on Rooms goes

# ---------- Metro extras: microSD, NeoPixel ring, I2S amp, USB keyboard + microphone ----------
SLIDE_FOLDERS = tuple(SLIDES.get("folders", ("/sd/slideshow",)))
images = [] if sd_error else find_images(SLIDE_FOLDERS)
MUSIC_FOLDER = MUSIC.get("folder", "/sd/music")
mp3s = [] if sd_error else find_mp3s(MUSIC_FOLDER)
print("microSD:", sd_error or f"mounted, {len(images)} pictures, {len(mp3s)} MP3s")
# The slideshow's two canvases (1.8 MB + 0.5 MB) are made now, while the heap is
# still one big empty block: later, after pages have been built and dropped,
# there may be no 1.8 MB hole left even with plenty free in total.
slideshow = None
if not sd_error:
    try:
        slideshow = Slideshow(W, H, images, SLIDES.get("seconds", 6),
                              full_size=SLIDES.get("full_size", False))
        gc.collect()
        # Keep pictures in RAM where they fit (leaving PRELOAD_RESERVE for the rest
        # of the hub): the card is then only ever read by the music player.
        count, used = slideshow.preload(gc.mem_free() - PRELOAD_RESERVE)
        print(f"Slideshow: {count} of {len(images)} pictures preloaded ({used // 1024} KB)")
    except MemoryError as e:
        print("No slideshow:", e)

try:
    ring_pixels = neopixel.NeoPixel(NEOPIXEL_PIN, RING.get("pixels", 12), auto_write=False)
    status_pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.3)
    print("NeoPixels:", RING.get("pixels", 12), "on", NEOPIXEL_PIN)
except Exception as e:  # pylint: disable=broad-except
    ring_pixels = status_pixel = None
    print("No NeoPixels:", repr(e))
ring = Ring(ring_pixels, status_pixel, RING.get("max_brightness", 0.5))
ring.level = RING.get("brightness", 0.4)
ring.set_mode(RING.get("mode", Ring.RAINBOW))
# What feeds the Air Gauge: the hub's own BME680 reading, or a feed, from config.json
GAUGE_SOURCES = RING.get("gauge_sources") or [
    {"label": "Hub air (BME680)", "reading": "gas", "min": 0, "max": 200, "bands": "gas"}]
gauge_source = 0
ring.gauge_source = GAUGE_SOURCES[0]["label"]

player = Player(*I2S_PINS, click_sounds=MUSIC.get("tap_sounds", True))
player.volume = MUSIC.get("volume", 0.6)
player.set_alarm_volume(ALARM_VOLUME)
player.apply_volume()
player.scan(mp3s)

try:  # power up the USB host (USB-A) port, as in the USB host examples - but
    # off first for half a second: a keyboard that stayed powered across a reload
    # (the port was already on) was found but never answered until it was
    # unplugged and plugged back in. A fresh power-up makes it enumerate anew.
    usb_power = digitalio.DigitalInOut(board.USB_HOST_POWER)
    usb_power.switch_to_output(value=False)
    time.sleep(0.5)
    usb_power.value = True
    usb_host.Port(board.USB_HOST_DP, board.USB_HOST_DM)
    print("USB host port on")
except Exception as e:  # pylint: disable=broad-except
    print("USB host port:", repr(e))
keyboard = Keyboard()
gamepad = Gamepad()
microphone = Microphone()

# ---------- Pages, built from config.json ----------
listeners = {}      # feed key -> what shows it (each has receive(value))
latest = {}         # feed key -> last value seen (for the ring's gauge)
all_tiles = []      # every tile on every page


def listen(feed, receiver):
    if feed not in listeners:
        listeners[feed] = []
    listeners[feed].append(receiver)


def light_changed(feed, color):
    """A light tile was used: sync any other tiles for that light, then send it."""
    deliver(feed, color)
    publish(feed, color)


TITLE_ONLY_TILES = {"photo": PhotoTile, "conditions": ConditionTile, "clock": ClockTile,
                    "moon": MoonTile, "timer": TimerTile}


def make_tile(spec, tab_name):
    """Make one tile from its entry in config.json. tab_name is the tab it's on."""
    kind, title = spec["type"], spec.get("title", "")
    if kind in TITLE_ONLY_TILES:
        tile = TITLE_ONLY_TILES[kind](title)
    elif kind == "gauge":
        tile = Gauge(title, spec["min"], spec["max"], spec.get("format", "{:.0f}"),
                     parse_bands(spec.get("bands", [])))
    elif kind == "temperature":
        tile = TempTile(title, parse_bands(spec.get("bands", [])))
    elif kind == "light":
        tile = LightTile(title, spec["feed"], light_changed)
    elif kind == "weather":
        tile = WeatherTile(title, spec.get("readings", []))
    elif kind == "forecast":
        tile = ForecastTile(title, max(WEATHER_HOURS.values()))
    elif kind == "history":
        tile = HistoryTile(title, [(line["label"], line["feed"], parse_color(line["color"]),
                                    line.get("format", "{:.0f}")) for line in spec["series"]])
    elif kind == "live":
        tile = LiveTile(title, i2c)
    else:
        raise ValueError(f"Unknown tile type in {CONFIG_FILE}: {kind}")
    for reading in getattr(tile, "readings", ()):
        listen(reading.feed, reading)
    if "feed" in spec:
        listen(spec["feed"], tile)
    tile.tab = tab_name
    tile.feed_key = spec.get("feed")          # gauges with a feed open a chart when tapped
    # "tab:<name>", "calendar", "system", ...; a timer tile opens the timer by default
    tile.tap = spec.get("tap", "timer" if kind == "timer" else None)
    all_tiles.append(tile)
    return tile


# Pages are built when their tab is shown and taken down when it's left: the
# LVGL display engine keeps every object on the screen tree in its own memory,
# and nine pages of tiles at once overflowed it. Feed values are kept in
# `latest` (and weather / history in their caches) and replayed into a freshly
# built page, so nothing visible is lost.
pages = PageLayout(x=0, y=HEADER_H)
page_slots = {}      # tab name -> the (mostly empty) Group that holds its page
grids = {}           # tab name -> GridLayout, for the pages that are built now
for tab in config["tabs"]:
    page_slots[tab["name"]] = displayio.Group()
    pages.add_content(page_slots[tab["name"]], tab["name"])
music_page = None
built_pages = set()  # tab names whose page is on the screen tree now
weather_tiles, history_tiles, clock_tiles, live_tiles, moon_tiles = [], [], [], [], []
timer_tiles = []
last_weather = None  # the last weather report, replayed into a new page
history_cache = {}   # feed -> 24 h values, replayed into a new page
meter_source = "music"


def build_page(name):
    """Make the tiles of one tab (or the music page) and fill them in."""
    global music_page  # pylint: disable=global-statement
    the_tab = tab_spec(name)
    slot = page_slots[name]
    built_pages.add(name)
    if the_tab.get("page") == "music":   # the music player fills its tab as one tile
        music_page = MusicPage(player, ring, microphone)
        music_page.resize(W - 2 * MARGIN, H - HEADER_H - MARGIN)
        music_page.x, music_page.y = MARGIN, 0
        music_page.tab = name
        music_page.feed_key = music_page.tap = None
        music_page.source = meter_source
        music_page.on_eq = lambda: later(open_eq)
        slot.append(music_page)
        grids[name] = slot
        return
    if not the_tab.get("tiles"):   # a tab with no tiles yet gets a placeholder
        slot.append(text(name + " page", MEDIUM, WHITE, (0.5, 0.5),
                         (W // 2, (H - HEADER_H) // 2)))
        return
    columns, rows = the_tab.get("grid", (4, 2))
    page = GridLayout(x=MARGIN - PAD, y=0, width=W - 2 * (MARGIN - PAD),
                      height=H - HEADER_H - (MARGIN - PAD),
                      grid_size=(columns, rows), cell_padding=PAD)
    for spec in the_tab["tiles"]:
        page.add_content(make_tile(spec, name), grid_position=tuple(spec["at"]),
                         cell_size=tuple(spec.get("size", (1, 1))))
    slot.append(page)
    grids[name] = page
    weather_tiles[:] = [tile for tile in all_tiles if hasattr(tile, "show_weather")]
    history_tiles[:] = [tile for tile in all_tiles if isinstance(tile, HistoryTile)]
    clock_tiles[:] = [tile for tile in all_tiles if isinstance(tile, ClockTile)]
    live_tiles[:] = [tile for tile in all_tiles if isinstance(tile, LiveTile)]
    moon_tiles[:] = [tile for tile in all_tiles if isinstance(tile, MoonTile)]
    timer_tiles[:] = [tile for tile in all_tiles if isinstance(tile, TimerTile)]
    for tile in timer_tiles:
        tile.show(timer_seconds_left(), timer_state)
    for tile in clock_tiles:
        tile.show_timer(timer_seconds_left(), timer_state)
    # Fill the new tiles from what's already known
    for feed, receivers in listeners.items():
        if feed in latest:
            for receiver in receivers:
                receiver.receive(latest[feed])
    if last_weather:
        for tile in weather_tiles:
            tile.show_weather(last_weather)
    for tile in history_tiles:
        for i, feed in enumerate(tile.feeds):
            if feed in history_cache:
                tile.set_series(i, history_cache[feed])
            else:
                for task in SCHEDULE:
                    if task[0] == "History":
                        task[3] = 0          # fetch it on the next network tick
    if time.localtime().tm_year > 2020:
        update_clock(time.localtime())


def collect_garbage():
    """Tidy memory after a page or sheet is dropped. This matters more than it
    looks: the LVGL display engine only gets an object's memory back when the
    Python side of it is collected, and with a 7 MB heap the automatic
    collector may not run for hours - long enough for the engine's own pool
    to fill up. (Collecting used to be skipped while music played, when a
    pause starved the audio; the firmware's audio task no longer minds.)"""
    gc.collect()


def drop_page(name):
    """Take a tab's tiles off the screen tree and forget them."""
    global music_page, meter_source  # pylint: disable=global-statement
    slot = page_slots[name]
    built_pages.discard(name)
    if music_page is not None and music_page.tab == name:
        meter_source = music_page.source
        music_page = None
    for tile in live_tiles:
        tile.stop(root)
    while len(slot):
        slot.pop()
    grids.pop(name, None)
    del all_tiles[:]
    listeners.clear()
    for lst in (weather_tiles, history_tiles, clock_tiles, live_tiles, moon_tiles, timer_tiles):
        del lst[:]
    collect_garbage()


# ---------- Gamepad focus ----------
# The pad's d-pad moves a white frame from tile to tile, A presses the framed
# tile and LT / RT move its dimmer. Touch, a tab change or FOCUS_IDLE seconds
# without a pad key take the frame away.
FOCUS_IDLE = 10
FOCUS_GAP, FOCUS_LINE = 3, 5   # tiles are 2 * PAD apart, so the frame fits between them
LIGHT_STEP = 13                # dimmer step per trigger press, about 5%
LIGHT_SEND_EVERY = 1.0         # while a trigger is held, send the light at most this often
LIGHT_SEND_QUIET = 0.3         # ...and send the final level this long after the last step
focus = None                   # the framed tile, or None
focus_until = 0
focus_palette = displayio.Palette(1)
focus_palette[0] = WHITE
focus_frame = displayio.Group()   # four bars: top, bottom, left, right
for _ in range(4):
    focus_frame.append(vectorio.Rectangle(pixel_shader=focus_palette, width=1, height=1))
focus_frame.hidden = True
pending_light = None           # (feed, color) from the triggers, waiting to be sent
light_quiet_at = last_light_send = 0


def focus_tiles():
    """The tiles on the tab showing (none on the Music tab or a placeholder tab)."""
    grid = grids.get(TABS[pages.showing_page_index])
    return list(grid) if isinstance(grid, GridLayout) else []


def tile_box(tile):
    """A tile's (x, y, width, height) on the screen."""
    grid = grids[tile.tab]
    return (pages.x + grid.x + tile.x, pages.y + grid.y + tile.y, tile.width, tile.height)


def set_focus(tile):
    """Frame a tile, or take the frame away with None. Restarts the idle timer."""
    global focus, focus_until  # pylint: disable=global-statement
    focus = tile
    focus_until = time.monotonic() + FOCUS_IDLE
    if tile is None:
        focus_frame.hidden = True
        return
    x, y, w, h = tile_box(tile)
    x, y, w, h = x - FOCUS_GAP - FOCUS_LINE, y - FOCUS_GAP - FOCUS_LINE, \
        w + 2 * (FOCUS_GAP + FOCUS_LINE), h + 2 * (FOCUS_GAP + FOCUS_LINE)
    for edge, (bx, by, bw, bh) in zip(focus_frame, (
            (x, y, w, FOCUS_LINE), (x, y + h - FOCUS_LINE, w, FOCUS_LINE),
            (x, y, FOCUS_LINE, h), (x + w - FOCUS_LINE, y, FOCUS_LINE, h))):
        edge.x, edge.y, edge.width, edge.height = bx, by, bw, bh
    focus_frame.hidden = False


def move_focus(dx, dy):
    """D-pad: frame the nearest tile in direction (dx, dy). With no frame showing,
    the first press frames the top left tile."""
    tiles = focus_tiles()
    if not tiles:
        return
    if focus not in tiles:
        set_focus(min(tiles, key=lambda t: (tile_box(t)[1], tile_box(t)[0])))
        return
    fx, fy, fw, fh = tile_box(focus)
    best, best_score = focus, None
    for tile in tiles:
        x, y, w, h = tile_box(tile)
        # Edges, not centers: a tile counts only if it lies wholly past the framed
        # one in that direction. along is the gap to it, side how far it sits off
        # the framed tile's row (or column), 0 when they line up.
        if dx:
            along = x - (fx + fw) if dx > 0 else fx - (x + w)
            side = max(0, y - (fy + fh), fy - (y + h))
            offset = abs(y + h / 2 - fy - fh / 2)
        else:
            along = y - (fy + fh) if dy > 0 else fy - (y + h)
            side = max(0, x - (fx + fw), fx - (x + w))
            offset = abs(x + w / 2 - fx - fw / 2)
        if tile is focus or along < 0:
            continue
        score = along + 3 * side + offset / 100   # offset only breaks ties
        if best_score is None or score < best_score:
            best, best_score = tile, score
    set_focus(best)


def pad_press():
    """A: press the framed tile, as a tap would. A light's tap lands on its switch."""
    if focus is None:
        move_focus(0, 0)
        return
    set_focus(focus)
    switch = getattr(focus, "switch", None)
    point = ((switch.x + 20, switch.y + 20) if switch is not None
             else (focus.width // 2, focus.height // 2))
    player.click()
    press_tile(focus, point)


def nudge_light(step):
    """LT / RT on a framed light: move its dimmer now, send it from light_send_tick()."""
    global pending_light, light_quiet_at  # pylint: disable=global-statement
    set_focus(focus)
    if not focus.nudge(step):
        return
    color = focus.color()
    if pending_light is not None and pending_light[0] != focus.feed:
        light_send_tick(force=True)
    deliver(focus.feed, color)            # other tiles showing this light follow
    pending_light = (focus.feed, color)
    light_quiet_at = time.monotonic() + LIGHT_SEND_QUIET


def light_send_tick(force=False):
    """Send a trigger-dimmed light to Adafruit IO, at most once a LIGHT_SEND_EVERY
    while the trigger is held, so a held trigger doesn't hit IO's rate limit."""
    global pending_light, last_light_send  # pylint: disable=global-statement
    if pending_light is None:
        return
    the_now = time.monotonic()
    if force or the_now >= light_quiet_at or the_now >= last_light_send + LIGHT_SEND_EVERY:
        publish(*pending_light)  # pylint: disable=not-an-iterable
        pending_light, last_light_send = None, the_now


root = displayio.Group()
for item in (background, title_box, clock_box, title_label, date_label, status_dot, clock,
             tab_bar, pages, focus_frame):
    root.append(item)
sheet_slot = displayio.Group()   # chart / calendar / system sheets, over the pages
root.append(sheet_slot)
display.root_group = root


def deliver(feed, value):
    """Show a new value from a feed on every tile that displays it."""
    latest[feed] = value
    for receiver in listeners.get(feed, ()):
        receiver.receive(value)


# ---------- Adafruit IO ----------
def connected(client):
    print("Connected to Adafruit IO")
    for feed in ALL_FEEDS:
        client.subscribe(feed)
    # Latest values come from one GET of /feeds (prime_feeds) rather than a
    # get() per feed here - ~20 fewer round trips on a link that times out easily.


prime_queue = sorted(ALL_FEEDS)   # feeds still to fetch at boot, one per second


def prime_feeds():
    """Each feed's last value, delivered to its tiles: one small request per
    call (the schedule runs it every second until the queue is empty). One GET
    of /feeds for everything was a 280 KB reply - every feed the account has,
    photos included - which the heap couldn't hold once the slideshow's
    pictures were preloaded."""
    if not prime_queue:
        return
    feed = prime_queue[0]
    with requests.get(f"https://io.adafruit.com/api/v2/{aio_user}/feeds/{feed}",
                      headers={"X-AIO-Key": aio_key}, timeout=10) as response:
        value = response.json().get("last_value")
    prime_queue.pop(0)          # only after a reply, so a failed fetch is retried
    if value is not None:
        deliver(feed, value)
    if not prime_queue:
        print("Feeds primed:", len(ALL_FEEDS))
        for task in SCHEDULE:
            if task[0] == "Prime feeds":
                task[2] = 10 ** 9   # done; don't run again


def message(_client, feed_id, payload):
    print("Feed:", feed_id, "=", payload[:60])  # photos are long, so print the start
    deliver(feed_id, payload)


pool = adafruit_connection_manager.get_radio_socketpool(wifi.radio)
ssl_context = adafruit_connection_manager.get_radio_ssl_context(wifi.radio)
aio_user, aio_key = os.getenv("ADAFRUIT_AIO_USERNAME"), os.getenv("ADAFRUIT_AIO_KEY")
requests = adafruit_requests.Session(pool, ssl_context)
io_http = IO_HTTP(aio_user, aio_key, requests)
# "mqtt_tls": false in config.json uses plain port 1883, which has been far
# more reliable on the ESP32-P4 than TLS (see circuitpython issue #11682).
io = IO_MQTT(MQTT.MQTT(broker="io.adafruit.com", username=aio_user, password=aio_key,
                       socket_pool=pool, socket_timeout=NET_TIMEOUT,
                       **({"port": 8883, "ssl_context": ssl_context}
                          if config.get("mqtt_tls", True) else {"port": 1883, "is_ssl": False})))
io.on_connect = connected
io.on_message = message
# Errors from the network itself (Wi-Fi, sockets, Adafruit IO), plus a reply that
# isn't the JSON expected. These are printed and retried; any other error stops
# the program with a traceback.
NETWORK_ERRORS = (OSError, MQTT.MMQTTException, adafruit_requests.OutOfRetries,
                  AdafruitIO_MQTTError, AdafruitIO_RequestError, ValueError, KeyError,
                  MemoryError)   # a reply too big for the moment: retried, not fatal


clock_sync = {"utc_offset": None}  # seconds from UTC to local time, after the first sync


def sync_clock():
    """Set the board's clock to local time. Also keep the offset from UTC, since
    the weather gives sunrise and sunset in UTC."""
    url = TIME_URL.format(aio_user)
    if os.getenv("TIMEZONE"):  # otherwise Adafruit IO goes by the IP address
        url += "&tz=" + os.getenv("TIMEZONE")
    with requests.get(url, headers={"X-AIO-Key": aio_key}) as response:
        unix_time, offset = response.text.split()
    sign = -1 if offset[0] == "-" else 1
    clock_sync["utc_offset"] = sign * (int(offset[1:3]) * 3600 + int(offset[3:5]) * 60)
    rtc.RTC().datetime = time.localtime(int(unix_time) + clock_sync["utc_offset"])
    update_clock(time.localtime())
    print("Clock synced from Adafruit IO, UTC offset", offset)


def utc_to_local(stamp):
    """A UTC time like "2026-11-06T11:24:11Z" as local time (a struct_time)."""
    utc = time.mktime((int(stamp[0:4]), int(stamp[5:7]), int(stamp[8:10]),
                       int(stamp[11:13]), int(stamp[14:16]), int(stamp[17:19]), 0, -1, -1))
    return time.localtime(utc + clock_sync["utc_offset"])


def spaced(code):
    """Put spaces in a WeatherKit condition code: "MostlyCloudy" -> "Mostly Cloudy"."""
    words = ""
    for letter in code:
        words += " " + letter if letter.isupper() and words else letter
    return words


def fahrenheit(celsius):
    return celsius * 9 / 5 + 32


def load_weather():
    """One request returns the current conditions and every forecast. This boils it
    down to what the tiles show, then hands that to every weather tile."""
    report = io_http.receive_weather(WEATHER_ID)
    weather = {"temp": fahrenheit(report["current"]["temperature"]),
               "condition": spaced(report["current"]["conditionCode"]),
               "forecast": {hours: fahrenheit(report[kind]["temperature"])
                            for kind, hours in WEATHER_HOURS.items() if hours}}
    if clock_sync["utc_offset"] is not None:  # needed to turn UTC into local time
        day = report["forecast_days_1"]
        weather["sunrise"] = format_time(utc_to_local(day["sunrise"]))
        weather["sunset"] = format_time(utc_to_local(day["sunset"]))
    global last_weather  # pylint: disable=global-statement
    last_weather = weather
    for tile in weather_tiles:
        tile.show_weather(weather)
    print("Weather updated")


def chart_values(feed, hours=HISTORY_HOURS):
    """A feed's last `hours` as 30-minute averages from the chart API, oldest
    first. A young feed (fewer than four buckets) falls back to its raw points so
    a graph draws something from the first minutes of data."""
    headers = {"X-AIO-Key": aio_key}
    url = (f"https://io.adafruit.com/api/v2/{aio_user}/feeds/{feed}"
           f"/data/chart?hours={hours}&resolution=30")
    with requests.get(url, headers=headers, timeout=10) as response:
        rows = response.json()["data"]  # [[time, value], ...], oldest first
    values = [float(value) for _, value in rows if value is not None]
    if len(values) < 4:
        url = f"https://io.adafruit.com/api/v2/{aio_user}/feeds/{feed}/data?limit=60"
        with requests.get(url, headers=headers, timeout=10) as response:
            raw = response.json()
        values = [float(row["value"]) for row in reversed(raw)
                  if row.get("value") not in (None, "")] or values
    return values


def chart_rows(feed, hours=HISTORY_HOURS):
    """[(unix_utc, value), ...] oldest first, 30-minute averages, for sums over
    the day. Only the chart API (no raw fallback) so every row is a half hour."""
    url = (f"https://io.adafruit.com/api/v2/{aio_user}/feeds/{feed}"
           f"/data/chart?hours={hours}&resolution=30")
    with requests.get(url, headers={"X-AIO-Key": aio_key}, timeout=10) as response:
        rows = response.json()["data"]
    out = []
    for stamp, value in rows:
        if value is not None:
            t = time.mktime((int(stamp[0:4]), int(stamp[5:7]), int(stamp[8:10]),
                             int(stamp[11:13]), int(stamp[14:16]), 0, 0, -1, -1))
            out.append((t, float(value)))
    return out


def load_history():
    """The last 24 hours of each history tile's feeds. Points are spaced evenly."""
    for tile in history_tiles:
        for i, feed in enumerate(tile.feeds):
            history_cache[feed] = chart_values(feed)
            tile.set_series(i, history_cache[feed])
    print("History updated")


# HTTP requests made on a timer, in this order: [name, function, seconds apart, next run].
# Weather and history are only fetched if config.json has tiles that show them.
SCHEDULE = [["Clock sync", sync_clock, CLOCK_EVERY, 0],
            ["Prime feeds", prime_feeds, 1, 0]]   # one feed a second until all are in
ALL_TILE_TYPES = {spec["type"] for tab in config["tabs"] for spec in tab.get("tiles", [])}
if ALL_TILE_TYPES & {"weather", "forecast", "conditions"}:
    SCHEDULE.append(["Weather", load_weather, WEATHER_EVERY, 0])
if "history" in ALL_TILE_TYPES:
    SCHEDULE.append(["History", load_history, HISTORY_EVERY, 0])


def run_schedule():
    for task in SCHEDULE:
        name, function, every, due = task
        if time.monotonic() >= due:
            task[3] = time.monotonic() + 60  # if this attempt fails, retry in a minute
            try:
                function()
                task[3] = time.monotonic() + every
            except NETWORK_ERRORS as e:
                print(name, "failed:", e)


def publish(feed, value):
    try:
        io.publish(feed, value)
        print("Sent:", feed, "=", value)
    except NETWORK_ERRORS as e:
        print("Publish failed:", e)


# ---------- Sheets: full-screen views that slide over the pages ----------
sheet = None


def present(group):
    """Show a sheet. Live video sits on the top-level group, so stop it first."""
    global sheet  # pylint: disable=global-statement
    for tile in live_tiles:
        tile.stop(root)
    while len(sheet_slot):
        sheet_slot.pop()
    sheet_slot.append(group)
    sheet = group


def dismiss():
    global sheet  # pylint: disable=global-statement
    if timer_state == "ringing":      # closing the sheet (pull down, Esc) stops the alarm
        timer_stop_ringing()
    while len(sheet_slot):
        sheet_slot.pop()
    sheet = None
    drop_sheets()
    show_tab(pages.showing_page_index)   # restarts live video if its tab is showing


def drop_sheets():
    """Forget the sheets (they're rebuilt on the next open) so the display engine
    gets their memory back. The slideshow keeps its one big canvas."""
    global chart_sheet, moon_calendar, overview_sheet, system_sheet, settings_sheet  # pylint: disable=global-statement
    global ring_sheet, eq_sheet, command_bar, background_sheet, timer_sheet  # pylint: disable=global-statement
    chart_sheet = moon_calendar = overview_sheet = system_sheet = settings_sheet = None
    ring_sheet = eq_sheet = command_bar = background_sheet = timer_sheet = None
    collect_garbage()


def sheet_frame(title_text):
    """The common chrome: dark background, grab bar, title. Returns (group, hint)."""
    g = displayio.Group()
    g.append(RoundRect(0, 18, W, H - 18, 28, fill=0x101012))
    g.append(RoundRect(W // 2 - 30, 30, 60, 6, 3, fill=GREY))
    g.append(text(title_text, MEDIUM, WHITE, (0, 0), (MARGIN, 52)))
    hint = text("pull down to close", SMALL, GREY, (0.5, 0), (W // 2, 46))  # under the grab bar
    g.append(hint)
    return g, hint


class ChartSheet(displayio.Group):
    """Tap a gauge: its last 24 hours, full screen. Swipe left/right to step
    through the other gauges on the same tab; pull down to close."""

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("")
        self.append(frame)
        self.title = frame[2]
        self.value = text("", LARGE, WHITE, (1.0, 0), (W - MARGIN, 44))
        self.status = text("", SMALL, GREY, (1.0, 0), (W - MARGIN, 112))
        self.pager = text("", SMALL, GREY, (0, 0), (MARGIN, 112))
        self.note = text("", SMALL, GREY, (0.5, 0.5), (W // 2, H // 2))
        self.hint.text = "swipe for the next gauge  -  pull down to close"
        self.graph = GraphTile("", legend=(),
                               x_labels=((0, "24h ago"), (0.5, "12h ago"), (1, "Now")),
                               series=((YELLOW, "{:.1f}"),))
        self.graph.SHOW_NAME = False
        self.graph.resize(W - 2 * MARGIN, H - 170)
        self.graph.x, self.graph.y = MARGIN, 150
        for the_item in (self.value, self.status, self.pager, self.graph, self.note):
            self.append(the_item)
        self.tiles, self.index = [], 0

    def open(self, tile, tiles):
        self.tiles = tiles
        self.index = tiles.index(tile) if tile in tiles else 0
        self.load(tile)

    def step(self, delta):
        if self.tiles:
            self.index = (self.index + delta) % len(self.tiles)
            self.load(self.tiles[self.index])

    def load(self, tile):
        self.title.text = tile.name
        self.pager.text = f"{self.index + 1} / {len(self.tiles)}   {tile.feed_key}"
        if isinstance(tile, Gauge):
            self.value.text, self.status.text = tile.value_label.text, tile.status_label.text
            self.status.color = tile.status_label.color
        else:
            self.value.text, self.status.text = tile.temp.text, tile.status.text
            self.status.color = tile.status.color
        self.graph.set_series(0, [])
        for the_item in self.graph.y_labels[0]:
            the_item.text = "--"
        self.note.text = "Loading..."
        display.refresh()
        try:
            values = chart_values(tile.feed_key)
            self.graph.set_series(0, values)
            self.note.text = ("No data yet" if not values else
                              f"Collecting history: {len(values)} points so far"
                              if len(values) < 4 else "")
        except Exception as e:  # pylint: disable=broad-except
            self.note.text = "Couldn't load history"
            print("History failed:", e)


class MoonCalendar(displayio.Group):
    """A month of moon phases: a shaded disc per day, the four principal phases
    named, today highlighted. Swipe for other months, pull down to close."""

    R = 15
    COLS, ROWS = 7, 6
    WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")

    def __init__(self):
        super().__init__()
        frame, hint = sheet_frame("")
        self.append(frame)
        self.title = frame[2]
        hint.text = "swipe for other months  -  pull down to close"
        top, left = 150, MARGIN
        self.cw = (W - 2 * MARGIN) // self.COLS
        self.ch = (H - top - 16) // self.ROWS
        for i, name in enumerate(self.WEEKDAYS):
            self.append(text(name, SMALL, GREY, (0.5, 0), (left + i * self.cw + self.cw // 2, 112)))
        palette = moon_palette()
        d = 2 * self.R + 1
        self.cells = []
        for i in range(self.COLS * self.ROWS):
            x = left + (i % self.COLS) * self.cw
            y = top + (i // self.COLS) * self.ch
            box = RoundRect(x + 4, y + 4, self.cw - 8, self.ch - 8, 12, fill=TILE_COLOR)
            number = text("", SMALL, WHITE, (0, 0), (x + 16, y + 12))
            bitmap = displayio.Bitmap(d, d, 3)
            disc = displayio.TileGrid(bitmap, pixel_shader=palette,
                                      x=x + self.cw - d - 14, y=y + 10)
            label = text("", SMALL, YELLOW, (0, 1.0), (x + 16, y + self.ch - 14))
            for the_item in (box, number, disc, label):
                self.append(the_item)
            self.cells.append((box, number, bitmap, disc, label))
        self.year = self.month = None

    def step(self, delta):
        m = self.month + delta
        self.show(self.year + (m - 1) // 12, (m - 1) % 12 + 1)

    def show(self, year, month):
        self.year, self.month = year, month
        self.title.text = f"{MONTH_NAMES[month - 1]} {year}"
        today = time.localtime()
        first = time.localtime(time.mktime((year, month, 1, 12, 0, 0, 0, -1, -1)))
        the_start = (first.tm_wday + 1) % 7          # tm_wday: Monday = 0; grid starts Sunday
        days = 31
        while time.localtime(time.mktime((year, month, days, 12, 0, 0, 0, -1, -1))).tm_mon != month:
            days -= 1
        offset = clock_sync["utc_offset"] or 0
        prev = moon_phase(time.mktime((year, month, 1, 12, 0, 0, 0, -1, -1)) - 86400 - offset)
        for i, (box, number, bitmap, disc, label) in enumerate(self.cells):
            day = i - the_start + 1
            if 1 <= day <= days:
                box.hidden = number.hidden = disc.hidden = False
                number.text = str(day)
                phase = moon_phase(time.mktime((year, month, day, 12, 0, 0, 0, -1, -1)) - offset)
                draw_moon(bitmap, self.R, phase)
                crossed = int(phase * 4) != int(prev * 4) or phase < prev
                label.text = QUARTER_NAMES[int(phase * 4) % 4] if crossed else ""
                prev = phase
                is_today = (year, month, day) == (today.tm_year, today.tm_mon, today.tm_mday)
                box.fill = TAB_ACTIVE if is_today else TILE_COLOR
            else:
                box.hidden = number.hidden = disc.hidden = True
                label.text = ""


class OverviewSheet(displayio.Group):
    """Every graphable feed on a tab, on one chart. Lines have different units,
    so each is scaled to its own range (shown in the legend). A tab can give its
    own "overview" in config.json (Energy: both gateways' solar plus totals);
    otherwise it's the tab's gauges. Pull down to close."""

    PALETTE = ("color2", "color3", "color1", "color7", "color5", "color4", "color8", "color6")

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("")
        self.append(frame)
        self.title = frame[2]
        self.total = text("", LARGE, WHITE, (1.0, 0), (W - MARGIN, 44))
        self.total_caption = text("", SMALL, GREY, (1.0, 0), (W - MARGIN, 112))
        self.note = text("", SMALL, GREY, (0.5, 0.5), (W // 2, H // 2 + 40))
        self.legend = displayio.Group()
        self.plot = displayio.Group()
        for the_item in (self.total, self.total_caption, self.legend, self.plot, self.note):
            self.append(the_item)
        self.spark = None
        self.cache = overview_cache   # tab name -> (monotonic time, series, data, fetched)

    def open(self, tab_name):
        try:
            self._open(tab_name)
        except Exception as e:  # pylint: disable=broad-except
            print("Overview failed:", repr(e))
            self.note.text = "Couldn't draw: " + repr(e)[:50]

    def _open(self, tab_name):
        spec = next(t for t in config["tabs"] if t["name"] == tab_name).get("overview")
        if spec:
            series = [(l["label"], l["feed"], parse_color(l["color"]), l.get("format", "{:.0f}"))
                      for l in spec["series"]]
            self.title.text = spec.get("title", tab_name)
        else:
            series, i = [], 0
            for tile in grids[tab_name]:
                if getattr(tile, "feed_key", None) and isinstance(tile, (Gauge, TempTile)):
                    fmt = tile.fmt if isinstance(tile, Gauge) else "{:.0f}"
                    series.append((tile.name, tile.feed_key, parse_color(self.PALETTE[i % 8]), fmt))
                    i += 1
            self.title.text = tab_name + " - all readings"
        self.hint.text = "each line on its own scale  -  pull down to close"
        self.total.text = self.total_caption.text = ""
        while len(self.legend):
            self.legend.pop()
        while len(self.plot):
            self.plot.pop()
        # Fetch (one chart-API call per line), or reuse this tab's data if it's
        # less than HISTORY_EVERY old - reopening is then instant.
        cached = self.cache.get(tab_name)
        if cached and time.monotonic() - cached[0] < HISTORY_EVERY and cached[1] == series:
            data = cached[2]
            fetched = cached[3]
        else:
            data = []
            for i, (label, feed, color, fmt) in enumerate(series):
                self.note.text = f"Loading {i + 1} of {len(series)}: {label}"
                display.refresh()
                try:
                    data.append(chart_rows(feed))
                except Exception as e:  # pylint: disable=broad-except
                    print("Overview", feed, "failed:", e)
                    data.append([])
            fetched = format_time(time.localtime())
            self.cache[tab_name] = (time.monotonic(), series, data, fetched)
        self.hint.text = f"each line on its own scale  -  fetched {fetched}  -  pull down to close"

        # legend: name + latest value, up to 4 per row, with each line's range under it
        the_latest, ranges = [], []
        for rows in data:
            values = [v for _, v in rows]
            the_latest.append(values[-1] if values else None)
            ranges.append((min(values), max(values)) if values else None)
        cols = min(4, max(1, len(series)))
        col_w = (W - 2 * MARGIN) // cols
        for i, (label, feed, color, fmt) in enumerate(series):
            x = MARGIN + (i % cols) * col_w
            y = 150 + (i // cols) * 70
            value = fmt.format(the_latest[i]) if the_latest[i] is not None else "--"
            self.legend.append(text(f"{label}  {value}", SMALL, color, (0, 0), (x, y)))
            rng = ranges[i]
            self.legend.append(text(
                f"{fmt.format(rng[0])} to {fmt.format(rng[1])}" if rng else "no data",
                SMALL, GREY, (0, 0), (x, y + 32)))
        rows_of_legend = (len(series) + cols - 1) // cols
        plot_y = 150 + rows_of_legend * 70 + 10
        plot_h = H - plot_y - 60
        plot_w = W - 2 * MARGIN
        grid = displayio.Palette(1)
        grid[0] = 0x3A3A3C
        for j in range(3):
            self.plot.append(vectorio.Rectangle(pixel_shader=grid, width=plot_w, height=1,
                                                x=MARGIN, y=plot_y + j * (plot_h - 1) // 2))
        self.plot.append(text("24h ago", SMALL, GREY, (0, 0), (MARGIN, plot_y + plot_h + 12)))
        self.plot.append(text("Now", SMALL, GREY, (1.0, 0), (W - MARGIN, plot_y + plot_h + 12)))
        if series:
            self.spark = MultiSparkline(plot_w, plot_h, 100, [c for _, _, c, _ in series],
                                        x=MARGIN, y=plot_y)
            self.plot.append(self.spark)
            for i, rng in enumerate(ranges):
                if rng:
                    pad = max((rng[1] - rng[0]) * 0.1, 0.1)
                    self.spark.y_mins[i] = self.spark.y_bottoms[i] = rng[0] - pad
                    self.spark.y_maxs[i] = self.spark.y_tops[i] = rng[1] + pad
            longest = max([len(d) for d in data] + [0])
            step_from = max(0, longest - 100)
            for step in range(step_from, longest):
                self.spark.add_values([d[step][1] if step < len(d) else None for d in data],
                                      update=False)
            self.spark.update_line()
        # totals (Energy): sum of the latest values, and kWh since local midnight
        if spec and spec.get("total") and any(v is not None for v in the_latest):
            now_total = sum(v for v in the_latest if v is not None)
            self.total.text = f"{now_total:.1f} kW"
            t = time.localtime()
            midnight = (time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, -1, -1))
                        - (clock_sync["utc_offset"] or 0))
            kwh = sum(v * 0.5 for rows in data for stamp, v in rows if stamp >= midnight)
            self.total_caption.text = f"{spec['total']} now  -  today about {kwh:.1f} kWh"
        self.note.text = "" if any(data) else "No data yet"


overview_sheet = None
overview_cache = {}


def open_overview(tab_name):
    global overview_sheet  # pylint: disable=global-statement
    print("Overview:", tab_name)
    if overview_sheet is None:
        overview_sheet = OverviewSheet()
    present(overview_sheet)              # on screen first, so progress shows
    overview_sheet.open(tab_name)


# ---------- System: a BME680 on the Metro's STEMMA QT port ----------
# Read every 10 s for the gauges; one point every "sample_minutes" is kept for
# the graphs (100 points, so 15 min -> about a day). Opened from the top-right
# clock box ("header_tap": "system" in config.json).
SYSTEM = config.get("system", {})
bme = None
try:
    import adafruit_bme680

    bme = adafruit_bme680.Adafruit_BME680_I2C(i2c)
    bme.sea_level_pressure = 1013.25
    print("BME680 found")
except Exception as e:  # pylint: disable=broad-except
    print("No BME680:", e)

system_now = {}                        # reading name -> latest value
system_history = {"temperature": [], "humidity": [], "pressure": [], "gas": []}
system_sheet = None
next_system_read = 0
next_system_sample = 0


system_failures = 0


def read_system():
    """Latest BME680 values in display units; None if there's no sensor or the
    read failed. The library polls the sensor and raises RuntimeError if the
    (shared) I2C bus keeps it waiting too long - skip that reading and carry on;
    after ten misses in a row, stop asking."""
    global bme, system_failures  # pylint: disable=global-statement
    if bme is None:
        return None
    try:
        values = {"temperature": bme.temperature * 9 / 5 + 32 + SYSTEM.get("temp_offset_f", 0),
                  "humidity": bme.relative_humidity,
                  "pressure": bme.pressure,
                  "gas": bme.gas / 1000}       # kOhm; higher is cleaner air
        system_failures = 0
        return values
    except (OSError, RuntimeError, ValueError) as err:
        system_failures += 1
        print("BME680 read failed:", err)
        if system_failures >= 10:
            print("BME680 giving up after repeated failures")
            bme = None
        return None


def system_tick():
    """Called from the main loop: refresh readings, keep history, update the sheet."""
    global next_system_read, next_system_sample  # pylint: disable=global-statement
    the_now = time.monotonic()
    if the_now < next_system_read:
        return
    next_system_read = the_now + 10
    values = read_system()
    if not values:
        return
    system_now.update(values)
    if the_now >= next_system_sample:
        next_system_sample = the_now + SYSTEM.get("sample_minutes", 15) * 60
        for key, value in values.items():
            system_history[key] = (system_history[key] + [value])[-100:]
        if system_sheet:
            system_sheet.refresh_graphs()
    if system_sheet and sheet is system_sheet:
        system_sheet.refresh_gauges()


class SystemSheet(displayio.Group):
    """Gauges and graphs for the hub's own BME680, laid out from the "system"
    section of config.json with the same tile types as the tabs."""

    def __init__(self):
        super().__init__()
        frame, hint = sheet_frame(SYSTEM.get("title", "System"))
        self.append(frame)
        self.hint = hint
        self.gauges, self.graphs = [], []
        grid = GridLayout(x=MARGIN - PAD, y=HEADER_H, width=W - 2 * (MARGIN - PAD),
                          height=H - HEADER_H - (MARGIN - PAD), grid_size=(4, 2), cell_padding=PAD)
        for spec in SYSTEM.get("tiles", []):
            if spec["type"] == "gauge":
                tile = Gauge(spec["title"], spec["min"], spec["max"], spec.get("format", "{:.0f}"),
                             parse_bands(spec.get("bands", [])))
                tile.reading = spec["reading"]
                self.gauges.append(tile)
            else:
                lines = spec["series"]
                tile = GraphTile(spec["title"],
                                 legend=[(l["label"], parse_color(l["color"])) for l in lines],
                                 x_labels=((0, "earlier"), (1, "now")),
                                 series=[(parse_color(l["color"]), l.get("format", "{:.0f}"))
                                         for l in lines])
                tile.readings = [l["reading"] for l in lines]
                self.graphs.append(tile)
            grid.add_content(tile, grid_position=tuple(spec["at"]),
                             cell_size=tuple(spec.get("size", (1, 1))))
        self.append(grid)
        if bme is None:
            self.append(text("No BME680 found on the STEMMA QT port", MEDIUM, GREY, (0.5, 0.5),
                             (W // 2, H // 2)))
        self.refresh_gauges()
        self.refresh_graphs()

    def refresh_gauges(self):
        for tile in self.gauges:
            if tile.reading in system_now:
                tile.set(system_now[tile.reading])
        if system_now:
            self.hint.text = "updated " + format_time(time.localtime()) + "  -  pull down to close"

    def refresh_graphs(self):
        for tile in self.graphs:
            for i, reading in enumerate(tile.readings):
                tile.set_series(i, system_history[reading])


def open_system():
    global system_sheet  # pylint: disable=global-statement
    if system_sheet is None:
        system_sheet = SystemSheet()
    system_sheet.refresh_gauges()
    present(system_sheet)


chart_sheet = None
moon_calendar = None


def open_chart(tile):
    global chart_sheet  # pylint: disable=global-statement
    grid = grids.get(TABS[pages.showing_page_index])
    tiles = [t for t in grid if getattr(t, "feed_key", None) and isinstance(t, (Gauge, TempTile))]
    if chart_sheet is None:
        chart_sheet = ChartSheet()
    present(chart_sheet)                 # on screen first, so "Loading..." shows
    chart_sheet.open(tile, tiles or [tile])


def open_calendar():
    global moon_calendar  # pylint: disable=global-statement
    if moon_calendar is None:
        moon_calendar = MoonCalendar()     # 42 cells; built on each open
    the_now = time.localtime()
    moon_calendar.show(the_now.tm_year, the_now.tm_mon)
    present(moon_calendar)


def do_tap(action):
    """A tile's "tap" from config.json: "tab:<name>", "calendar", "system", "timer" or
    "overview"."""
    print("Tap:", action)
    if action.startswith("tab:") and action[4:] in TABS:
        show_tab(TABS.index(action[4:]))
    elif action == "calendar":
        later(open_calendar)
    elif action == "system":
        later(open_system)
    elif action == "settings":
        later(open_settings)
    elif action == "eq":
        later(open_eq)
    elif action == "neopixels":
        later(open_ring_sheet)
    elif action == "timer":
        later(open_timer)
    elif action == "slideshow":
        later(start_slideshow)
    elif action == "overview":
        tab_name = TABS[pages.showing_page_index]
        has_gauges = any(getattr(t, "feed_key", None) and isinstance(t, (Gauge, TempTile))
                         for t in grids.get(tab_name, ()))
        spec = next(t for t in config["tabs"] if t["name"] == tab_name).get("overview")
        if has_gauges or spec:
            later(open_overview, tab_name)
        elif tab_name == TABS[0]:
            later(open_settings)              # Home's title box: the hub's own settings
        else:
            print("No graphable readings on", tab_name)
    else:
        print("Unknown tap action in config.json:", action)


# ---------- Settings sheet (Home's title box) ----------
class SettingsSheet(displayio.Group):
    """Switches and buttons for the hub itself, in two columns, plus status.
    Settings live in RAM (CIRCUITPY is read-only to code while USB is
    connected); edit config.json to change the defaults."""

    ROW_H = 88
    BUTTON_W = 120
    COL_W = W // 2 - MARGIN          # each column's span; controls sit at its right edge

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("Settings")
        self.append(frame)
        self.hint.text = "pull down to close"
        self.rows = []          # (y, kind, payload, extra, column) for hit-testing
        self.captions = {}      # key -> caption label, for the ones that change
        # Left column: the screen
        y = 150
        self.switch_night = self.add_switch(0, y, "Dim at night",
                                            f"{BACKLIGHT.get('night', 1)} of 31 from "
                                            f"{BACKLIGHT.get('night_start', 22)}:00 to "
                                            f"{BACKLIGHT.get('night_end', 7)}:00",
                                            BACKLIGHT.get("night_enabled", True), "night_enabled")
        y += self.ROW_H
        self.switch_sleep = self.add_switch(0, y, "Screen off at night",
                                            f"after {BACKLIGHT.get('sleep_after_minutes', 20)} "
                                            "minutes, any touch wakes it",
                                            bool(BACKLIGHT.get("sleep_after_minutes", 20)), "sleep")
        y += self.ROW_H
        self.add_row(0, y, "Brightness now", "", "brightness")
        self.add_button(0, y, 260, "Dimmer", "dimmer")
        self.add_button(0, y, 120, "Brighter", "brighter")
        y += self.ROW_H
        self.add_switch(0, y, "Tap sounds", "a click through the amp on every tap",
                        player.click_sounds, "clicks")
        y += self.ROW_H
        self.add_row(0, y, "Refresh data", "re-read feeds, weather and graphs now")
        self.add_button(0, y, 120, "Go", "refresh")
        # Right column: the Metro's extras
        y = 150
        self.add_row(1, y, "NeoPixels", "", "ring")
        self.add_button(1, y, 120, "Open", "neopixels")
        y += self.ROW_H
        self.add_row(1, y, "Background", "", "background")
        self.add_button(1, y, 120, "Edit", "background")
        y += self.ROW_H
        self.add_switch(1, y, "Slideshow when idle",
                        f"after {SLIDES.get('idle_minutes', 3)} minutes without a touch",
                        slideshow_auto, "slideshow_auto")
        y += self.ROW_H
        self.add_row(1, y, "Slideshow", "", "slides")
        self.add_button(1, y, 120, "Start", "slideshow")
        y += self.ROW_H
        self.add_row(1, y, "Music", "", "music")
        self.add_button(1, y, 120, "Rescan", "rescan")
        y += self.ROW_H
        self.add_row(1, y, "Restart", "reload code.py (same as Ctrl-D)")
        self.add_button(1, y, 120, "Go", "restart")
        y = 150 + 5 * self.ROW_H + 4            # under the left column's five rows
        self.status = [text("", SMALL, GREY, (0, 0), (self.left(0), y + i * 32)) for i in range(3)]
        for the_item in self.status:
            self.append(the_item)
        self.refresh()

    def left(self, column):
        return MARGIN + 20 + column * self.COL_W

    def add_row(self, column, y, title_text, caption, key=None):
        self.append(text(title_text, MEDIUM, WHITE, (0, 0), (self.left(column), y)))
        label = text(caption, SMALL, GREY, (0, 0), (self.left(column), y + 46))
        self.append(label)
        if key:
            self.captions[key] = label

    def add_switch(self, column, y, title_text, caption, value, key):
        self.add_row(column, y, title_text, caption)
        switch = SwitchRound(self.left(column) + self.COL_W - 40 - 100, y + 4, height=44,
                             display_button_text=False, animation_time=0,
                             fill_color_off=WHITE, fill_color_on=WHITE,
                             outline_color_off=WHITE, outline_color_on=WHITE,
                             background_color_off=0x3A3A3C, background_color_on=GREEN,
                             background_outline_color_off=0x3A3A3C,
                             background_outline_color_on=GREEN)
        switch.value = value
        self.append(switch)
        self.rows.append((y, "switch", key, switch, column))
        return switch

    def add_button(self, column, y, from_right, caption, action):
        x = self.left(column) + self.COL_W - 40 - from_right
        w = self.BUTTON_W
        self.append(RoundRect(x, y - 2, w, 56, 28, fill=TAB_ACTIVE))
        self.append(text(caption, SMALL, WHITE, (0.5, 0.5), (x + w // 2, y + 26)))
        self.rows.append((y, "button", action, (x, x + w), column))

    def refresh(self):
        self.captions["brightness"].text = f"{backlight} of 31" + ("  (asleep)" if asleep else "")
        self.captions["ring"].text = (f"{ring.name()}  -  {round(ring.level * 100)}%"
                                      if ring.present else "no ring found on D13")
        self.captions["slides"].text = (sd_error[:40] if sd_error else
                                        f"{len(images)} pictures in {SLIDE_FOLDERS[0]}")
        self.captions["background"].text = f"#{background.start:06X} to #{background.end:06X}"
        self.captions["music"].text = (player.problem[:40] if player.problem and not player.tracks
                                       else f"{len(player.tracks)} MP3s in {MUSIC_FOLDER}")
        try:
            ip = wifi.radio.ipv4_address
            rssi = wifi.radio.ap_info.rssi if wifi.radio.ap_info else None
            net = f"Wi-Fi {os.getenv('CIRCUITPY_WIFI_SSID')}  {ip}  {rssi} dBm"
        except Exception:  # pylint: disable=broad-except
            net = "Wi-Fi: not connected"
        extras = []
        if keyboard.name:
            extras.append("keyboard: " + keyboard.name[:20])
        if microphone.name:
            extras.append("mic: " + microphone.name[:20])
        self.status[0].text = net + ("  -  " + "  -  ".join(extras) if extras else "")
        self.status[1].text = ("Adafruit IO: connected" if io.is_connected
                               else "Adafruit IO: offline") + \
            f"  -  {len(listeners)} feeds" + ("  -  BME680 ok" if bme else "  -  no BME680")
        self.status[2].text = (f"Build {BUILD}  -  up {int(time.monotonic() // 3600)} h "
                               f"{int(time.monotonic() // 60 % 60)} min  -  "
                               f"{gc.mem_free() // 1024} KB free")

    def tap(self, point):
        global slideshow_auto  # pylint: disable=global-statement
        x, y = point
        for row_y, kind, payload, extra, column in self.rows:
            if not row_y - 10 <= y < row_y + 62:
                continue
            if not self.left(column) <= x < self.left(column) + self.COL_W:
                continue
            if kind == "switch" and x >= self.left(column) + self.COL_W // 2:
                extra.value = not extra.value
                if payload == "night_enabled":
                    BACKLIGHT["night_enabled"] = extra.value
                    backlight_tick(time.localtime())
                    if not extra.value:
                        set_backlight(BACKLIGHT.get("day", 8))
                elif payload == "sleep":
                    BACKLIGHT["sleep_after_minutes"] = SLEEP_DEFAULT if extra.value else 0
                    backlight_tick(time.localtime())
                elif payload == "clicks":
                    player.click_sounds = extra.value
                    player.click()
                elif payload == "slideshow_auto":
                    slideshow_auto = extra.value
            elif kind == "button" and extra[0] <= x < extra[1]:
                self.button(payload)
        self.refresh()

    def button(self, action):
        if action in ("dimmer", "brighter"):
            level = max(1, min(31, backlight + (-4 if action == "dimmer" else 4)))
            set_backlight(level)
            # the level you set becomes the default for the current period
            BACKLIGHT["night" if is_night(time.localtime()) else "day"] = level
        elif action == "refresh":
            for task in SCHEDULE:
                task[3] = 0                   # everything due now
            self.hint.text = "refreshing...  -  pull down to close"
        elif action == "restart":
            supervisor.reload()
        elif action == "neopixels":
            later(open_ring_sheet)
        elif action == "slideshow":
            later(start_slideshow)
        elif action == "rescan":
            rescan_card()
        elif action == "background":
            later(open_background)


settings_sheet = None


def open_settings():
    global settings_sheet  # pylint: disable=global-statement
    if settings_sheet is None:
        settings_sheet = SettingsSheet()
    settings_sheet.refresh()
    present(settings_sheet)


# ---------- Background sheet (Settings > Background) ----------
BACKGROUND_SWATCHES = (
    0xE8628F, 0xFF453A, 0xFF6B2C, 0xF9A04B, 0xFFD60A, 0xA6E22E, 0x30D158, 0x2BB5A0,
    0x64D2FF, 0x0A84FF, 0x5E5CE6, 0xBF5AF2, 0xFF2D92, 0x8E8E93, 0x3A3A3C, 0x101012,
)


class BackgroundSheet(displayio.Group):
    """Two rows of swatches - one for the top of the background gradient, one
    for the bottom - with a preview. Changes apply at once and are saved to
    the microSD card."""

    RADIUS = 30

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("Background")
        self.append(frame)
        self.hint.text = "tap a color for each end  -  pull down to close"
        self.rows = {}        # "top" / "bottom" -> (y, [x of each swatch])
        self.selectors = {}   # "top" / "bottom" -> the white ring on the chosen swatch
        the_count = len(BACKGROUND_SWATCHES)
        spacing = W - 2 * MARGIN - 2 * self.RADIUS - 24
        xs = [MARGIN + self.RADIUS + 12 + i * spacing // (the_count - 1)
              for i in range(the_count)]
        for row, end in enumerate(("top", "bottom")):
            y = 230 + row * 150
            self.append(text(f"{end[0].upper()}{end[1:]} color", MEDIUM, WHITE, (0, 0),
                             (MARGIN, y - 90)))
            selector = circle(self.RADIUS + 6, xs[0], y, WHITE)
            self.append(selector)
            self.selectors[end] = selector
            for x, color in zip(xs, BACKGROUND_SWATCHES):
                self.append(circle(self.RADIUS, x, y, color))
            self.rows[end] = (y, xs)
        self.preview = GradientBands(W - 2 * MARGIN, 130, 0, 0, bands=30, x=MARGIN, y=H - 160)
        self.append(self.preview)
        self.buttons = []
        x = W - MARGIN
        for action, caption in (("reset", "Reset"), ("swap", "Swap")):
            x -= 120
            self.append(RoundRect(x, 44, 120, 56, 28, fill=TAB_ACTIVE))
            self.append(text(caption, SMALL, WHITE, (0.5, 0.5), (x + 60, 72)))
            self.buttons.append((action, x))
            x -= 14
        self.show_colors()

    def show_colors(self):
        for end, color in (("top", background.start), ("bottom", background.end)):
            _y, xs = self.rows[end]
            selector = self.selectors[end]
            if color in BACKGROUND_SWATCHES:
                selector.hidden = False
                selector.x = xs[BACKGROUND_SWATCHES.index(color)]
            else:
                selector.hidden = True    # a config.json color that isn't a swatch
        self.preview.set_colors(background.start, background.end)
        self.hint.text = (f"#{background.start:06X} to #{background.end:06X}"
                          "  -  tap a color for each end  -  pull down to close")

    def apply(self, the_start, end):
        background.set_colors(the_start, end)
        prefs["background"] = [the_start, end]
        save_prefs()
        self.show_colors()
        print(f"Background: #{the_start:06X} to #{end:06X}")

    def tap(self, point):
        x, y = point
        if 40 <= y < 110:
            for action, bx in self.buttons:
                if bx <= x < bx + 120:
                    if action == "reset":
                        self.apply(*DEFAULT_BACKGROUND)
                    else:
                        self.apply(background.end, background.start)
            return
        for end, (row_y, xs) in self.rows.items():
            if abs(y - row_y) > self.RADIUS + 10:
                continue
            for sx, color in zip(xs, BACKGROUND_SWATCHES):
                if abs(x - sx) <= self.RADIUS + 6:
                    if end == "top":
                        self.apply(color, background.end)
                    else:
                        self.apply(background.start, color)
                    return


background_sheet = None


def open_background():
    global background_sheet  # pylint: disable=global-statement
    if background_sheet is None:
        background_sheet = BackgroundSheet()
    background_sheet.show_colors()
    present(background_sheet)


# ---------- NeoPixels sheet (Settings > NeoPixels) ----------
class RingSheet(displayio.Group):
    """The ring's animations, color and brightness on the left; what feeds the
    Air Gauge on the right."""

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("NeoPixels")
        self.append(frame)
        self.hint.text = "pull down to close"
        self.panel = RingPanel(ring, MARGIN, 150, 760, H - 180, Ring.MODES)
        self.panel.on_change = self.refresh
        self.append(self.panel)
        self.source_x = MARGIN + 760 + 50
        self.append(text("Air Gauge source", SMALL, WHITE, (0, 0), (self.source_x, 150)))
        self.source_boxes = []
        for i, source in enumerate(GAUGE_SOURCES):
            y = 196 + i * 68
            box = RoundRect(self.source_x, y, W - MARGIN - self.source_x, 56, 20, fill=0x3A3A3C)
            self.append(box)
            self.append(text(source["label"], SMALL, WHITE, (0, 0.5),
                             (self.source_x + 24, y + 28)))
            self.source_boxes.append(box)
        self.gauge_value = text("", SMALL, GREY, (0, 0),
                                (self.source_x, 196 + len(GAUGE_SOURCES) * 68 + 10))
        self.append(self.gauge_value)
        if not ring.present:
            self.append(text("No NeoPixel ring found on D13", MEDIUM, GREY,
                             (0.5, 0.5), (W // 2, H - 80)))
        self.refresh()

    def refresh(self):
        for i, box in enumerate(self.source_boxes):
            box.fill = BLUE if i == gauge_source else 0x3A3A3C
        value = gauge_reading()
        source = GAUGE_SOURCES[gauge_source]
        self.gauge_value.text = ("no reading yet" if value is None else
                                 f"{value:.0f} {source.get('units', '')}  -  "
                                 f"{round(ring.gauge[0] * 100)}% lit")
        self.panel.show()

    def in_panel(self, point):
        return relative(point, (self.panel.x, self.panel.y))

    def press(self, point):
        return self.panel.press(self.in_panel(point))

    def drag(self, point):
        self.panel.drag(self.in_panel(point))

    def release(self, point):
        self.panel.release(self.in_panel(point))

    def tap(self, point):
        global gauge_source  # pylint: disable=global-statement
        x, y = point
        if x >= self.source_x:
            for i, box in enumerate(self.source_boxes):
                if box.y <= y < box.y + 56:
                    gauge_source = i
                    ring.gauge_source = GAUGE_SOURCES[i]["label"]
                    ring.set_mode(Ring.GAUGE)
                    gauge_tick(force=True)
                    print("Air Gauge source:", ring.gauge_source)
        else:
            self.panel.release(self.in_panel(point))
        self.refresh()


ring_sheet = None


def open_ring_sheet():
    global ring_sheet  # pylint: disable=global-statement
    if ring_sheet is None:
        ring_sheet = RingSheet()
    ring_sheet.refresh()
    present(ring_sheet)


# ---------- Kitchen timer ----------
# One timer for the whole hub, set from a "timer" tile. It's an end time on
# time.monotonic_ns() checked from the main loop (CircuitPython has no timer
# callbacks); the _ns clock keeps full precision however long the hub has been
# up, where time.monotonic()'s float coarsens after days. The tiles and the
# sheet only show it, so it keeps running while its tab isn't built.
TIMER_RING_SECONDS = 120          # stop beeping by itself after this long
TIMER_MAX_NS = 60 * 60 * 1_000_000_000   # a baking timer: an hour at most
MINUTE_NS = 60 * 1_000_000_000
timer_state = "idle"              # "idle", "running", "paused" or "ringing"
timer_end_ns = 0                  # when a running timer is due
timer_left_ns = 0                 # time set, or left when paused
timer_rang_at = 0.0               # time.monotonic() when it started ringing
timer_shown = None                # (seconds, state) last drawn, so it redraws once a second


def timer_seconds_left():
    if timer_state == "running":
        return max(0, timer_end_ns - time.monotonic_ns()) / 1e9
    return timer_left_ns / 1e9 if timer_state in ("paused", "idle") else 0


def timer_set(left_ns):
    """Set the time left, 0 to an hour. A running timer keeps running."""
    global timer_end_ns, timer_left_ns  # pylint: disable=global-statement
    left_ns = max(0, min(TIMER_MAX_NS, left_ns))
    if timer_state == "ringing":
        timer_stop_ringing()
    if timer_state == "running":
        timer_end_ns = time.monotonic_ns() + left_ns
    else:
        timer_left_ns = left_ns


def timer_preset(minutes):
    """A preset or the dial: set the time, and start it unless it's paused."""
    timer_set(minutes * MINUTE_NS)
    if timer_state == "idle":
        timer_start_pause()


def timer_start_pause():
    global timer_end_ns, timer_left_ns, timer_state  # pylint: disable=global-statement
    if timer_state == "running":
        timer_left_ns = max(0, timer_end_ns - time.monotonic_ns())
        timer_state = "paused"
    elif timer_left_ns > 0:
        timer_end_ns = time.monotonic_ns() + timer_left_ns
        timer_state = "running"
    print("Timer:", timer_state, timer_text(timer_seconds_left()))


def timer_reset():
    global timer_left_ns, timer_state  # pylint: disable=global-statement
    if timer_state == "ringing":
        timer_stop_ringing()
    timer_left_ns, timer_state = 0, "idle"


def timer_stop_ringing():
    global timer_state  # pylint: disable=global-statement
    player.alarm(False)
    timer_state = "idle"
    print("Timer: stopped")


def timer_ring():
    """Due: wake the screen, beep, and put the timer sheet up."""
    global timer_state, timer_left_ns, timer_rang_at  # pylint: disable=global-statement
    global asleep, last_touch  # pylint: disable=global-statement
    timer_state, timer_left_ns, timer_rang_at = "ringing", 0, time.monotonic()
    print("Timer: done")
    if asleep:
        asleep = False
        set_backlight(BACKLIGHT.get("night", 1) if is_night(time.localtime())
                      else BACKLIGHT.get("day", 8))
    last_touch = time.monotonic()      # so the screen doesn't go back to sleep at once
    player.alarm(True)
    later(open_timer, False)


def timer_tick():
    """Every pass of the main loop: ring when due, stop ringing after a while,
    and redraw the tiles and sheet when the shown second changes."""
    global timer_shown  # pylint: disable=global-statement
    if timer_state == "idle" and timer_shown is not None and timer_shown[1] == "idle":
        return                               # nothing to check or redraw
    if timer_state == "running" and time.monotonic_ns() >= timer_end_ns:
        timer_ring()
    elif timer_state == "ringing" and time.monotonic() - timer_rang_at > TIMER_RING_SECONDS:
        timer_stop_ringing()
    shown = (int(timer_seconds_left() + 0.999), timer_state)
    if shown == timer_shown:
        return
    timer_shown = shown
    for tile in timer_tiles:
        tile.show(timer_seconds_left(), timer_state)
    for tile in clock_tiles:                 # the Home clock shows the countdown too
        tile.show_timer(timer_seconds_left(), timer_state)
    if timer_sheet is not None and sheet is timer_sheet:
        timer_sheet.refresh()


class TimerSheet(displayio.Group):
    """Set the kitchen timer on a dial like the gauges: one segment per minute up
    to an hour. Touch or drag the dial, or tap a preset; either starts it when
    the finger lifts. Start / pause and reset below the presets. When it's
    ringing, any tap stops it."""

    PRESETS = (5, 10, 15, 30, 60)       # minutes
    R = 190                             # dial radius
    dial_ring = None                    # the ring bitmap, kept between opens

    def __init__(self):
        super().__init__()
        frame, self.hint = sheet_frame("Timer")
        self.append(frame)
        r = self.R
        self.cx, self.cy = MARGIN + 40 + r, HEADER_H + 30 + r
        if TimerSheet.dial_ring is None:      # about a second, on the first open only
            TimerSheet.dial_ring = make_ring(r, r // 5, 60)
        self.palette = displayio.Palette(61)
        self.palette.make_transparent(0)
        self.append(displayio.TileGrid(TimerSheet.dial_ring, pixel_shader=self.palette,
                                       x=self.cx - r, y=self.cy - r))
        self.knob = circle(r // 10 + 6, self.cx, self.cy - r, WHITE)
        self.append(self.knob)
        self.readout = text("0:00", LARGE, WHITE, (0.5, 0.5), (self.cx, self.cy - 10))
        self.append(self.readout)
        self.status = text("", SMALL, GREY, (0.5, 0.5), (self.cx, self.cy + 60))
        self.append(self.status)
        self.dragging = False
        self.minutes = 0                    # shown on the dial while dragging
        # Presets and controls on the right
        left = self.cx + r + 70
        row_width, gap = W - MARGIN - left, 20
        self.append(text("Presets (minutes)", SMALL, GREY, (0, 0), (left, HEADER_H + 40)))
        self.boxes = []    # (RoundRect, label, action, (x, y, width, height))
        rows = ((HEADER_H + 90, [(str(m), m) for m in self.PRESETS]),
                (HEADER_H + 230, [("start", "start"), ("reset", "reset")]))
        for y, buttons in rows:
            w = (row_width - gap * (len(buttons) - 1)) // len(buttons)
            for i, (label, action) in enumerate(buttons):
                x = left + i * (w + gap)
                box = RoundRect(x, y, w, 100, 28, fill=0x3A3A3C)
                label_text = text(label, MEDIUM, WHITE, (0.5, 0.5), (x + w // 2, y + 50))
                self.append(box)
                self.append(label_text)
                self.boxes.append((box, label_text, action, (x, y, w, 100)))
        # Alarm volume, under the buttons: the chime plays once when the finger lifts
        self.vol_y = HEADER_H + 420
        self.vol_left, self.vol_right = left + 18, W - MARGIN - 18
        self.append(text("Alarm volume", SMALL, GREY, (0, 0), (left, self.vol_y - 50)))
        self.append(RoundRect(left, self.vol_y - 8, row_width, 16, 8, fill=TRACK))
        self.vol_color = displayio.Palette(1)
        self.vol_color[0] = ORANGE
        self.vol_fill = vectorio.Rectangle(pixel_shader=self.vol_color, width=1, height=16,
                                           x=left, y=self.vol_y - 8)
        self.append(self.vol_fill)
        self.vol_knob = circle(18, self.vol_left, self.vol_y, WHITE)
        self.append(self.vol_knob)
        self.vol_dragging = False
        self.show_volume()
        self.refresh()

    def show_volume(self):
        span = self.vol_right - self.vol_left
        self.vol_knob.x = self.vol_left + round(span * player.alarm_volume)
        self.vol_fill.width = max(1, self.vol_knob.x - (self.vol_left - 18))

    def on_volume(self, point):
        return abs(point[1] - self.vol_y) < 40 and point[0] >= self.vol_left - 30

    def set_volume(self, point):
        level = (point[0] - self.vol_left) / (self.vol_right - self.vol_left)
        player.set_alarm_volume(level)
        self.show_volume()

    def show_minutes(self, seconds, color):
        """Fill the dial to seconds (of an hour) and put the knob at its end."""
        filled = min(60, int(seconds / 60 + 0.999))
        for i in range(60):
            self.palette[i + 1] = color if i < filled else TRACK
        # make_ring's angles: 0 at the bottom left (135 deg on screen), clockwise
        angle = math.radians(135 + 270 * min(seconds, 3600) / 3600)
        self.knob.x = self.cx + round((self.R - self.R // 10) * math.cos(angle))
        self.knob.y = self.cy + round((self.R - self.R // 10) * math.sin(angle))

    def refresh(self):
        ringing = timer_state == "ringing"
        seconds = self.minutes * 60 if self.dragging else timer_seconds_left()
        self.show_minutes(seconds, ORANGE if ringing or timer_state == "running" else BLUE)
        self.readout.text = "Done!" if ringing else timer_text(seconds)
        self.readout.color = ORANGE if ringing else WHITE
        self.status.text = {"idle": "drag or pick a preset", "running": "running",
                            "paused": "paused", "ringing": "tap anywhere to stop"}[timer_state]
        start_box, start_label, _, _ = self.boxes[len(self.PRESETS)]
        start_label.text = "pause" if timer_state == "running" else "start"
        start_box.fill = GREEN if timer_state == "running" else BLUE
        for box, label_text, _, _ in self.boxes:
            box.hidden = label_text.hidden = ringing

    def minutes_at(self, point):
        """Whole minutes for a point on the dial, or None if it's not on it."""
        dx, dy = point[0] - self.cx, point[1] - self.cy
        if not (self.R - 90) ** 2 <= dx * dx + dy * dy <= (self.R + 50) ** 2:
            return None
        angle = (math.degrees(math.atan2(dy, dx)) - 135) % 360   # as make_ring draws it
        if angle > 270:                     # the gap at the bottom: the nearer end
            angle = 0 if angle > 315 else 270
        return round(angle / 270 * 60)

    def press(self, point):
        """A finger down on the dial, or on the volume slider, makes the touch a drag."""
        # while ringing, any touch is a tap that stops it
        self.vol_dragging = timer_state != "ringing" and self.on_volume(point)
        if self.vol_dragging:
            self.set_volume(point)
            return True
        minutes = None if timer_state == "ringing" else self.minutes_at(point)
        self.dragging = minutes is not None
        if self.dragging:
            self.minutes = minutes
            self.refresh()
        return self.dragging

    def drag(self, point):
        if self.vol_dragging:
            self.set_volume(point)
            return
        minutes = self.minutes_at(point)
        if minutes is not None and minutes != self.minutes:
            self.minutes = minutes
            self.refresh()

    def release(self, point):
        if self.vol_dragging:
            self.vol_dragging = False
            self.set_volume(point)
            prefs["alarm_volume"] = round(player.alarm_volume, 2)
            save_prefs()
            player.chime_once()              # hear the new level
            print(f"Timer: alarm volume {round(player.alarm_volume * 100)}%")
            return
        self.drag(point)
        self.dragging = False
        if self.minutes:
            timer_preset(self.minutes)
        else:
            timer_reset()
        self.refresh()

    def tap(self, point):
        if timer_state == "ringing":
            timer_stop_ringing()
            self.refresh()
            return
        x, y = point
        for _, _, action, (left, top, width, height) in self.boxes:
            if left <= x < left + width and top <= y < top + height:
                if action == "start":
                    timer_start_pause()
                elif action == "reset":
                    timer_reset()
                else:
                    timer_preset(action)
        self.refresh()


timer_sheet = None


def open_timer(stop_ringing=True):
    """stop_ringing: a tap on the tile while it rings stops it; timer_ring()
    opens the sheet without stopping."""
    global timer_sheet  # pylint: disable=global-statement
    if stop_ringing and timer_state == "ringing":
        timer_stop_ringing()
    if timer_sheet is None:
        timer_sheet = TimerSheet()
    timer_sheet.refresh()
    present(timer_sheet)


def gauge_reading():
    """The current value of the Air Gauge's source, or None."""
    source = GAUGE_SOURCES[gauge_source]
    try:
        if "reading" in source:
            value = system_now.get(source["reading"])
        else:
            value = latest.get(source["feed"])
        return None if value is None else float(value)
    except (ValueError, TypeError):
        return None


next_gauge = 0


def gauge_tick(force=False):
    """Every few seconds: the Air Gauge's fill and color from its source."""
    global next_gauge  # pylint: disable=global-statement
    if not force and time.monotonic() < next_gauge:
        return
    next_gauge = time.monotonic() + 5
    value = gauge_reading()
    if value is None:
        return
    source = GAUGE_SOURCES[gauge_source]
    lo, hi = source.get("min", 0), source.get("max", 100)
    fraction = max(0.0, min(1.0, (value - lo) / (hi - lo)))
    color = band(value, parse_bands(source.get("bands", [])))[1]
    if ring.gauge != (fraction, color):
        ring.gauge = (fraction, color)
        if ring.mode == Ring.GAUGE:
            ring.dirty = True


# ---------- Music: EQ sheet, meter ----------
eq_sheet = None


def open_eq():
    global eq_sheet  # pylint: disable=global-statement
    if eq_sheet is None:
        eq_sheet = EqSheet(player, W, H, sheet_frame)
    eq_sheet.show()
    present(eq_sheet)


next_meter = 0
listening = False


def meter_tick():
    """Feed the Music tab's meter (and the ring's Sound Meter mode) from the
    music, or from the USB microphone when the meter has been tapped over."""
    global next_meter, listening  # pylint: disable=global-statement
    on_screen = (music_page is not None and sheet is None
                 and TABS[pages.showing_page_index] == music_page.tab)
    source = music_page.source if music_page else "music"
    wanted = on_screen or ring.mode == Ring.METER
    if not wanted or source != "mic":
        if listening:
            listening = False
            microphone.stop()
    if not wanted:
        return
    if source == "mic":
        listening = True
        reading = microphone.read()
        status = (microphone.name or microphone.problem or "Plug in a USB microphone")[:34]
        status += "  -  tap for music"
    else:
        reading = player.read_meter()
        status = ("Music  -  tap for the microphone" if player.state == "play"
                  else "Nothing playing  -  tap for the microphone")
    if reading:
        ring.set_meter(reading[0])
    elif source == "mic" or player.state != "play":
        ring.set_meter(0.0)
    if on_screen and time.monotonic() >= next_meter:
        next_meter = time.monotonic() + 1 / METER_FPS
        if reading:
            music_page.show_meter(reading, status)
        elif source == "mic" or player.state != "play":
            music_page.show_meter(None, status)   # nothing to hear: flat
        else:
            music_page.set_meter_status(status)   # between tap readings: keep the bars


# ---------- Slideshow (screen saver) ----------
# On by default whenever the card has pictures ("auto": false in config.json turns it off)
slideshow_auto = bool(SLIDES.get("auto", True) and images)


def rescan_card(force=False):
    """Look at the card again (after swapping it, or adding files). force: the
    card stopped answering (every file "not found"), so start it over first."""
    global sd_error  # pylint: disable=global-statement
    sd_error = mount_sd(force)
    del images[:]
    if not sd_error:
        images.extend(find_images(SLIDE_FOLDERS))
    player.scan([] if sd_error else find_mp3s(MUSIC_FOLDER))
    if slideshow is not None:
        slideshow.paths = images
    print("microSD:", sd_error or f"{len(images)} pictures, {len(player.tracks)} MP3s")


def start_slideshow():
    """Show the card's pictures. Looks again first if none were found at boot."""
    if not images:
        rescan_card()
    if not images:
        print("Slideshow: no pictures in", SLIDE_FOLDERS)
        return
    if slideshow is None:
        print("Slideshow: no memory for the canvas at boot")
        return
    slideshow.paths = images
    present(slideshow)
    slideshow.step()


def slideshow_tick():
    if (slideshow is not None and slideshow.card_lost) or player.card_lost:
        player.card_lost = False
        if slideshow is not None:
            slideshow.card_lost = False
        print("microSD: files unreadable, remounting the card")
        rescan_card(force=True)
    if sheet is not None and sheet is slideshow:
        slideshow.tick()
    elif (sheet is None and slideshow_auto and images and not asleep
          and time.monotonic() - last_touch > SLIDES.get("idle_minutes", 3) * 60):
        print("Idle: starting the slideshow")
        start_slideshow()


# ---------- Keyboard: tabs, ring brightness, Esc, and the Ctrl+Space command bar ----------
class CommandBar(displayio.Group):
    """A line you type into: a color name or #RRGGBB for the ring, or =maths."""

    def __init__(self):
        super().__init__()
        self.append(RoundRect(W // 2 - 420, 150, 840, 170, 28, fill=0x101012))
        self.append(RoundRect(W // 2 - 400, 170, 800, 64, 20, fill=0x2C2C2E))
        self.entry = text("", MEDIUM, WHITE, (0, 0.5), (W // 2 - 380, 202))
        self.result = text("", SMALL, GREY, (0, 0), (W // 2 - 380, 256))
        self.append(self.entry)
        self.append(self.result)
        self.line = ""
        self.show("a color, #RRGGBB or animation for the ring  -  =2+2 for maths  -  Esc closes")

    def show(self, result=""):
        self.entry.text = self.line + "_"
        self.result.text = result

    def key(self, key):
        """A key from the keyboard. Returns True when the bar should close."""
        if key == "ESC":
            return True
        if key == "BACKSPACE":
            self.line = self.line[:-1]
        elif key == "ENTER":
            return self.run()
        elif len(key) == 1 and len(self.line) < 40:
            self.line += key
        self.show(self.result.text)
        return False

    def run(self):
        line, self.line = self.line.strip(), ""
        if not line:
            return True
        if line.lower() in ("help", "?", "keys"):
            later(open_keys)
            return False
        if line.startswith("="):
            try:
                value = eval(line[1:], {"__builtins__": {}, "math": math, "abs": abs,  # pylint: disable=eval-used
                                        "round": round, "min": min, "max": max,
                                        "sqrt": math.sqrt, "pi": math.pi})
                self.show(f"{line}  ->  {value}")
            except Exception as e:  # pylint: disable=broad-except
                self.show(f"{line}  ->  {e!r}")
            return False
        word = line.lower().replace(" ", "")
        for mode, caption in Ring.MODES + ((Ring.OFF, "Off"),):   # "comet", "rainbow comet", ...
            if word in (mode, caption.lower().replace(" ", "")):
                ring.set_mode(mode)
                print("Ring mode:", caption)
                return True
        color = COLOR_NAMES.get(line.lower())
        if color is None and line.startswith("#") and len(line) == 7:
            try:
                color = int(line[1:], 16)
            except ValueError:
                color = None
        if color is not None:
            if color == 0:
                ring.set_mode(Ring.OFF)
            else:
                ring.set_color(color)
            print("Ring color:", line)
            return True
        self.show(f"'{line[:20]}': try teal, #FF8800, comet, sparkle, chase, twin, meter or =maths")
        return False

    def tap(self, point):  # pylint: disable=unused-argument,no-self-use
        dismiss()


command_bar = None


def open_command_bar():
    global command_bar  # pylint: disable=global-statement
    if command_bar is None:
        command_bar = CommandBar()
    command_bar.line = ""
    command_bar.show("a color, #RRGGBB or animation for the ring  -  =2+2 for maths  -  Esc closes")
    present(command_bar)


# Music from the keyboard: Space play/pause, arrows for tracks and volume,
# L loop, S shuffle, M mute
MUSIC_KEYS = {" ": "toggle", "LEFT": "prev", "RIGHT": "next", "DOWN": "down", "UP": "up",
              "[": "prev", "]": "next", "l": "loop", "s": "shuffle", "m": "mute"}
# Ring brightness: - and + (every keyboard has them), Page Down / Page Up, F1 / F2
# (which some keyboards, like the Kano, don't send at all)
RING_DIM_KEYS, RING_BRIGHT_KEYS = ("-", "PGDN", "F1"), ("+", "=", "PGUP", "F2")
KEY_HELP = (
    ("Tab / Shift+Tab", "next / previous tab"),
    ("Space", "play / pause"),
    ("Left / Right", "previous / next track"),
    ("Up / Down", "volume"),
    ("L  S  M", "loop, shuffle, mute"),
    ("-  +  (or F1 / F2)", "ring dimmer / brighter"),
    ("Esc", "close a sheet; otherwise start the slideshow"),
    ("Ctrl+Space", "this command bar"),
    ("a color", "teal, warm, #FF8800 ... sets the ring"),
    ("an animation", "rainbow, comet, sparkle, chase, twin, meter, off"),
    ("=2+2", "maths"),
)


class KeysSheet(displayio.Group):
    """The keyboard's commands, from typing help into the command bar."""

    def __init__(self):
        super().__init__()
        frame, hint = sheet_frame("Keyboard")
        self.append(frame)
        hint.text = "Esc or pull down to close"
        for i, (keys, what) in enumerate(KEY_HELP):
            y = 150 + i * 48
            self.append(text(keys, SMALL, WHITE, (0, 0), (MARGIN + 20, y)))
            self.append(text(what, SMALL, GREY, (0, 0), (MARGIN + 320, y)))


def open_keys():
    present(KeysSheet())
muted_volume = None


def music_key(action):
    global muted_volume  # pylint: disable=global-statement
    if action == "toggle":
        player.toggle()
    elif action == "prev":
        player.step(-1)
    elif action == "next":
        player.step(1)
    elif action in ("up", "down"):
        player.set_volume(player.volume + (0.05 if action == "up" else -0.05))
    elif action == "loop":
        player.loop = not player.loop
    elif action == "shuffle":
        player.shuffle = not player.shuffle
    elif action == "mute":
        if muted_volume is None:
            muted_volume, _ = player.volume, player.set_volume(0)
        else:
            player.set_volume(muted_volume)
            muted_volume = None
    player.changed = True
    print("Music key:", action)


# The pad's own buttons, as the keyboard key each stands for where the pad has
# nothing of its own to do (the Music tab, sheets, the command bar)
PAD_KEYS = {"PAD_UP": "UP", "PAD_DOWN": "DOWN", "PAD_LEFT": "LEFT", "PAD_RIGHT": "RIGHT",
            "PAD_A": "ENTER", "PAD_B": "ESC", "PAD_LT": "-", "PAD_RT": "+"}
PAD_MOVES = {"PAD_UP": (0, -1), "PAD_DOWN": (0, 1), "PAD_LEFT": (-1, 0), "PAD_RIGHT": (1, 0)}


def pad_key(key):
    """A key from the pad's own buttons (see hub_gamepad.py): move the frame, press
    or dim the framed tile. Returns a keyboard key to handle instead, or None."""
    if sheet is not None:
        if key in ("PAD_LEFT", "PAD_RIGHT") and hasattr(sheet, "step"):
            sheet.step(1 if key == "PAD_RIGHT" else -1)   # charts, slideshow
            return None
        return PAD_KEYS[key]
    if key == "PAD_B":
        set_focus(None)
        return None
    if not focus_tiles():           # the Music tab: the d-pad does tracks and volume
        return PAD_KEYS[key]
    if key in PAD_MOVES:
        move_focus(*PAD_MOVES[key])
    elif key == "PAD_A":
        pad_press()
    elif isinstance(focus, LightTile):
        nudge_light(LIGHT_STEP if key == "PAD_RT" else -LIGHT_STEP)
    else:
        return PAD_KEYS[key]        # triggers with no light framed: ring brightness
    return None


def keyboard_tick():
    global last_touch  # pylint: disable=global-statement
    for key in keyboard.poll() + gamepad.poll():
        last_touch = time.monotonic()    # a key counts as activity (keeps the slideshow off)
        if key.startswith("PAD_"):
            key = pad_key(key)
            if key is None:
                continue
        if sheet is not None and sheet is command_bar:
            if command_bar.key(key):
                dismiss()
            continue
        if key == "CTRL+SPACE":
            later(open_command_bar)
        elif key == "ESC":
            if sheet is not None:
                dismiss()                # the slideshow included
            else:
                later(start_slideshow)
        elif key == "TAB":
            show_tab((pages.showing_page_index + 1) % len(TABS))
        elif key == "SHIFT+TAB":
            show_tab((pages.showing_page_index - 1) % len(TABS))
        elif key in RING_DIM_KEYS or key in RING_BRIGHT_KEYS:
            ring.level = max(0.0, min(1.0, ring.level + (0.1 if key in RING_BRIGHT_KEYS else -0.1)))
            ring.dirty = True
            print("Ring brightness:", round(ring.level * 100), "%")
            if ring_sheet is not None:
                ring_sheet.panel.show()
        elif key in MUSIC_KEYS:
            music_key(MUSIC_KEYS[key])
        else:
            print("Key:", repr(key), "(not used)")


# ---------- Backlight ----------
# IPS LCD, so no burn-in; this is for backlight life and night comfort.
backlight = BACKLIGHT.get("day", 8)
asleep = False
last_touch = time.monotonic()


def is_night(the_now):
    the_start, end = BACKLIGHT.get("night_start", 22), BACKLIGHT.get("night_end", 7)
    h = the_now.tm_hour
    return (h >= the_start or h < end) if the_start > end else (the_start <= h < end)


def set_backlight(level):
    global backlight  # pylint: disable=global-statement
    backlight = level
    try:
        panel.brightness = level
    except (AttributeError, OSError):
        pass


def backlight_tick(the_now):
    """Once a minute: day/night level, and sleep after idle at night."""
    global asleep  # pylint: disable=global-statement
    night = is_night(the_now) and BACKLIGHT.get("night_enabled", True)
    sleep_after = BACKLIGHT.get("sleep_after_minutes", 20) * 60
    if not asleep:
        wanted = BACKLIGHT.get("night", 1) if night else BACKLIGHT.get("day", 8)
        if wanted != backlight:
            set_backlight(wanted)
        if night and sleep_after and time.monotonic() - last_touch > sleep_after:
            asleep = True
            set_backlight(0)
            if sheet is not None and sheet is slideshow:
                dismiss()               # no point decoding pictures for a dark screen
    elif not night:
        asleep = False
        set_backlight(BACKLIGHT.get("day", 8))


# ---------- Behavior ----------
pending_tab = None   # a tab to build from the top of the main loop (see show_tab)
pending_call = None  # (function, args) to run from the top of the main loop


def later(function, *args):
    """Run a sheet-opening function from the main loop rather than from inside
    the touch or keyboard handler. Building a sheet full of labels goes through
    GridLayout, the tiles, bitmap_label and the font; done from deep inside a
    handler, that overflowed CircuitPython's pystack."""
    global pending_call  # pylint: disable=global-statement
    pending_call = (function, args)


def show_tab(index):
    """Switch tabs. A page that isn't built yet is built from the main loop, not
    from inside the touch or keyboard handler: building a graph tile goes
    through GridLayout, the tile, bitmap_label and the font, and from deep in a
    handler that overflowed CircuitPython's pystack."""
    global pending_tab  # pylint: disable=global-statement
    index = max(0, min(index, len(TABS) - 1))
    if TABS[index] not in built_pages:
        pending_tab = index
        return
    show_built_tab(index)


def show_built_tab(index):
    global last_room, pending_tab  # pylint: disable=global-statement
    pending_tab = None
    name = TABS[index]
    keep = focus if focus is not None and focus.tab == name else None   # a sheet closed
    set_focus(None)    # the framed tile goes with the old page
    for built in list(built_pages):
        if built != name:
            drop_page(built)
    if name not in built_pages:
        build_page(name)
    pages.show_page(page_name=name)
    for tile in live_tiles:  # only run live video while it's on screen
        if tile.tab == name:
            grid = grids[tile.tab]
            tile.start(root, pages.x + grid.x + tile.x, pages.y + grid.y + tile.y)
        else:
            tile.stop(root)
    if name in ROOM_TABS:
        last_room = name
    tab_bar.layout(name in ROOM_TABS, name)   # a room expands the Rooms sub-menu
    title_label.text = name
    if keep is not None and keep in focus_tiles():
        set_focus(keep)
    if music_page is not None and name == music_page.tab:
        music_page.refresh()
    print("Tab:", name)


def tab_tapped(entry):
    """A name on the tab bar was tapped."""
    player.click()
    if entry == ROOMS:
        show_tab(TABS.index(last_room))
    else:
        show_tab(TABS.index(entry))


def tile_at(point):
    """The tile under a screen point (x, y), as (tile, its top left corner on
    the screen), or None."""
    grid = grids.get(TABS[pages.showing_page_index])
    if grid is None:
        return None
    for tile in grid:
        tile_x, tile_y = pages.x + grid.x + tile.x, pages.y + grid.y + tile.y
        if tile_x <= point[0] < tile_x + tile.width and tile_y <= point[1] < tile_y + tile.height:
            return tile, (tile_x, tile_y)
    return None


def relative(point, corner):
    """A screen point, relative to a tile's top left corner."""
    return (point[0] - corner[0], point[1] - corner[1])


def release_velocity(the_samples):
    """(vx, vy) in px/s over roughly the last 60 ms of (t, x, y) samples."""
    if len(the_samples) < 2:
        return 0.0, 0.0
    t1, x1, y1 = the_samples[-1]
    t0, x0, y0 = the_samples[0]
    for t0, x0, y0 in reversed(the_samples[:-1]):
        if t1 - t0 > 0.06:
            break
    dt = (t1 - t0) or 0.001
    return (x1 - x0) / dt, (y1 - y0) / dt


def press_tile(tile, point):
    """A tap on a tile, from touch or the pad's A. point is inside the tile."""
    if tile.tap:
        do_tap(tile.tap)
    elif tile.feed_key and isinstance(tile, (Gauge, TempTile)):
        later(open_chart, tile)
    else:
        tile.release(point)


def on_release(the_start, end, the_held, the_dragging, the_samples):
    """Finger lifted. Velocity decides swipes (a short fast flick counts),
    position decides taps. An open sheet gets first say."""
    if the_held and hasattr(the_held[0], "highlight"):
        the_held[0].highlight(False)
    if sheet is not touch_sheet:   # a sheet opened mid-touch (the timer ringing)
        return
    vx, vy = release_velocity(the_samples)
    dx, dy = end[0] - the_start[0], end[1] - the_start[1]
    tap = abs(dx) < TAP_PX and abs(dy) < TAP_PX
    swipe_h = abs(dx) > abs(dy) and (abs(dx) > SWIPE_PX or abs(vx) > FLICK)
    pull = dy > abs(dx) and (dy > PULL_PX or vy > FLICK)
    direction = dx if abs(dx) >= TAP_PX else vx     # tiny travel: go by velocity

    if sheet is not None:
        if the_dragging:                                   # an EQ or brightness slider
            sheet.release(end)
        elif sheet is slideshow and not swipe_h:
            dismiss()                                  # any touch ends the slideshow
        elif pull or (tap and the_start[1] < 60):
            dismiss()
        elif swipe_h and hasattr(sheet, "step"):
            sheet.step(1 if direction < 0 else -1)   # left = next
        elif tap and hasattr(sheet, "tap"):
            player.click()
            sheet.tap(the_start)                           # settings rows, buttons
        return
    if the_dragging:
        tile, corner = the_held
        tile.release(relative(end, corner))
        return
    if swipe_h:
        show_tab(pages.showing_page_index + (1 if direction < 0 else -1))
        return
    if not tap:
        return

    x, y = the_start
    entry = tab_bar.entry_at(x, y)
    if entry:
        tab_tapped(entry)
    elif x >= W - MARGIN - HEADER_BOX_W and y < HEADER_H and config.get("header_tap"):
        player.click()
        do_tap(config["header_tap"])          # the clock box, top right
    elif x < MARGIN + HEADER_BOX_W and y < HEADER_H:
        # the title box, top left: a tab's own "title_tap" (Music: the EQ), else the default
        action = tab_spec(TABS[pages.showing_page_index]).get("title_tap", config.get("title_tap"))
        if action:
            player.click()
            do_tap(action)
    elif the_held:
        tile, corner = the_held
        press_tile(tile, relative(the_start, corner))


def update_clock(the_now):
    clock.text = format_time(the_now)
    for tile in clock_tiles:
        tile.set_time(the_now)
    for tile in moon_tiles:   # the RTC holds local time; the moon wants UTC
        tile.set_time(time.mktime(the_now) - (clock_sync["utc_offset"] or 0))
    date_label.text = f"{DAYS[the_now.tm_wday]}, {MONTHS[the_now.tm_mon - 1]} {the_now.tm_mday}"


show_built_tab(0)
gc.collect()
print("Ready. Free memory:", gc.mem_free())
start = last = held = None
touch_sheet = None   # the sheet open when the finger touched down
dragging = False
samples = []      # (t, x, y) of recent touch points, for release velocity
shown_minute = None
next_network = 0  # network errors in a row
next_refresh = 0

while True:
    if pending_tab is not None:      # a tab change waiting for its page to be built
        show_built_tab(pending_tab)
    if pending_call is not None:     # a sheet to open (see later())
        pending_fn, pending_args = pending_call
        pending_call = None
        pending_fn(*pending_args)
    # Touch
    try:
        points = ts.touch
    except OSError:                  # the odd I2C hiccup on the shared bus
        points = None
    if points and asleep:            # wake on touch; that touch does nothing else
        asleep = False
        set_backlight(BACKLIGHT.get("night", 1) if is_night(time.localtime())
                      else BACKLIGHT.get("day", 8))
        last_touch = time.monotonic()
        while ts.touch:              # wait for the finger to lift
            time.sleep(0.02)
        continue
    if points:
        last_touch = time.monotonic()
        last = (points[0]["x"], points[0]["y"])
        samples.append((time.monotonic(),) + last)
        if len(samples) > 10:
            samples.pop(0)
        if start is None:  # finger just touched down
            start = last
            touch_sheet = sheet
            if focus is not None:
                set_focus(None)
            if sheet is not None:
                # sheets with sliders (EQ, NeoPixels) take the touch as a drag
                held = (sheet, (0, 0)) if hasattr(sheet, "press") else None
            else:
                held = tile_at(start)
            dragging = held is not None and held[0].press(relative(start, held[1]))
            if held and not dragging and hasattr(held[0], "highlight"):
                held[0].highlight(True)  # feedback on touch-down, not on release
                player.click()
        if dragging:
            held[0].drag(relative(last, held[1]))
    elif start is not None:  # finger just lifted
        on_release(start, last, held, dragging, samples)
        start = None
        samples = []

    keyboard_tick()  # USB keyboard: tabs, ring brightness, Esc, Ctrl+Space
    light_send_tick()  # a light dimmed from the pad's triggers
    if focus is not None and time.monotonic() >= focus_until:
        set_focus(None)
    player.tick()    # elapsed time, end of track, one MP3 header at a time
    if prefs_dirty and player.state != "play":
        save_prefs()
    meter_tick()     # the Music tab's meter and the ring's Sound Meter mode
    gauge_tick()     # the ring's Air Gauge, every 5 s
    ring.tick()      # draw the NeoPixels
    system_tick()    # BME680, every 10 s
    timer_tick()     # the kitchen timer
    slideshow_tick()

    # Network: checked once per second so touch stays responsive
    if time.monotonic() >= next_network:
        next_network = time.monotonic() + 1
        try:
            if not wifi.radio.connected:
                ssid = os.getenv("CIRCUITPY_WIFI_SSID")
                if not ssid:
                    raise OSError("No CIRCUITPY_WIFI_SSID in settings.toml "
                                  "(is the file at the root of CIRCUITPY?)")
                print("Connecting to Wi-Fi...")
                wifi.radio.connect(ssid, os.getenv("CIRCUITPY_WIFI_PASSWORD"))
            run_schedule()  # clock, then weather, when each is due
            if not io.is_connected:  # then the live feeds
                print("Connecting to Adafruit IO...")
                io.connect()
            io.loop(timeout=NET_TIMEOUT)
        except NETWORK_ERRORS as error:
            print("Network error:", error)
            next_network = time.monotonic() + 30  # wait before retrying
        status_dot.pixel_shader[0] = GREEN if io.is_connected else RED

    # Clock: only redraw when the minute changes. The board's clock starts in
    # 2000 until it's synced, so leave "--:--" showing until then.
    now = time.localtime()
    if now.tm_year > 2020 and now.tm_min != shown_minute:
        shown_minute = now.tm_min
        update_clock(now)
        if BACKLIGHT:
            backlight_tick(now)

    # Screen: redrawn REFRESH_FPS times a second (auto_refresh is off); only
    # MUSIC_FPS while music plays with nothing animating (the meter is off screen
    # and no finger is down), so redraws starve the audio as little as possible.
    if time.monotonic() >= next_refresh:
        on_music_tab = (music_page is not None and sheet is None
                        and TABS[pages.showing_page_index] == music_page.tab)
        busy = on_music_tab or start is not None or sheet is not None
        next_refresh = time.monotonic() + 1 / (REFRESH_FPS if busy or player.state != "play"
                                               else MUSIC_FPS)
        if on_music_tab:
            music_page.tick()
        display.refresh()
