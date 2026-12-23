# SPDX-FileCopyrightText: 2026 Liz Clark for Adafruit Industries
# SPDX-License-Identifier: MIT
"""
Newxie Nine flip clock, using the adafruit_displayio_flipclock library.

Shows the time across the nine displays:
    H  H  :  M  M  :  S  S  AM/PM
"""

import os
import time

import adafruit_imageload
import adafruit_ntp
import board
import busdisplay
import supervisor
import fourwire
import rtc
import socketpool
import terminalio
import wifi
from adafruit_display_text import label
from adafruit_displayio_flipclock.flip_digit import FlipDigit

# Your time zone, in hours from UTC
UTC_OFFSET = -5
# Seconds between the frames of a flip.
ANIMATION_DELAY = 0.02
SPRITE_SCALE = 2

WIDTH = 135
HEIGHT = 240
DELAY = 0x80

# ST7789 initialization matching the native Newxie Nine board display setup.
INIT_SEQUENCE = bytes(
    [
        0x01, DELAY, 150,  # SWRESET
        0x11, DELAY, 255,  # SLPOUT, then delay 500 ms
        0x3A, DELAY | 1, 0x55, 10,  # COLMOD: 16-bit color
        0x36, 1, 0x08,  # MADCTL
        0x13, DELAY, 10,  # NORON
        0x36, 1, 0xC0,  # MADCTL: MX | MY
        0x21, 0,  # INVON
        0x29, DELAY, 255,  # DISPON, then delay 500 ms
    ]
)

CHIP_SELECTS = (
    board.CS1,
    board.CS2,
    board.CS3,
    board.CS4,
    board.CS5,
    board.CS6,
    board.CS7,
    board.CS8,
    board.CS9,
)
# Release any display and its resources kept from an earlier run.
if supervisor.runtime.display:
    supervisor.runtime.display.deinit()
# Release the nine independent board displays before reusing their pins. SPI and
# TFT_DC_DIO are existing board-owned objects, so they are not re-claimed.
for builtin_display in board.DISPLAYS:
    if builtin_display:
        builtin_display.deinit()
spi1 = board.SPI()
spi2 = board.SPI2()

# J1-J5 are on the first SPI bus and J6-J9 on the second
displays = []
for index, chip_select in enumerate(CHIP_SELECTS):
    bus = fourwire.FourWire(
        spi1 if index < 5 else spi2,
        command=board.TFT_DC,
        chip_select=chip_select,
        baudrate=40_000_000,
    )
    display = busdisplay.BusDisplay(
        bus,
        INIT_SEQUENCE,
        width=WIDTH,
        height=HEIGHT,
        colstart=53,
        rowstart=40,
        rotation=180,
        color_depth=16,
        reverse_bytes_in_word=True,
        auto_refresh=True,
        native_frames_per_second=60,
    )
    displays.append(display)
# Show the REPL and errors on the center display.
supervisor.runtime.display = displays[4]

for backlight in board.BACKLIGHTS:
    backlight.value = True


def load_sprites(filename):
    """Load a sprite sheet. Its black background is see-through."""
    sheet, palette = adafruit_imageload.load(filename)
    for i in range(len(palette)):
        if palette[i] == 0x000000:
            palette.make_transparent(i)
    return sheet, palette


static_sheet, static_palette = load_sprites("/static_sheet.bmp")
top_sheet, top_palette = load_sprites("/top_animation_sheet.bmp")
bottom_sheet, bottom_palette = load_sprites("/bottom_animation_sheet.bmp")
# The static sheet is 3 cards wide and 4 tall. Each sprite is half a card.
SPRITE_WIDTH = static_sheet.width // 3
SPRITE_HEIGHT = static_sheet.height // 4 // 2
FRAME_COUNT = top_sheet.width // SPRITE_WIDTH  # frames in each half of a flip


def make_digit():
    d = FlipDigit(
        static_sheet, static_palette, top_sheet, top_palette, bottom_sheet, bottom_palette,
        SPRITE_WIDTH, SPRITE_HEIGHT,
        anim_frame_count=FRAME_COUNT,
        anim_delay=ANIMATION_DELAY,
        brighter_level=0.99,
        darker_level=0.5,
        medium_level=0.9,
    )
    d.scale = SPRITE_SCALE
    return d


def make_text(text, scale):
    text_label = label.Label(terminalio.FONT, text=text, color=0xFFFFFF, scale=scale)
    text_label.anchor_point = (0.5, 0.5)
    text_label.anchored_position = (WIDTH // 2, HEIGHT // 2)
    return text_label

# Displays 1-2 show the hour, 4-5 the minutes and 7-8 the seconds.
digits = [make_digit() for _ in range(6)]
for display, digit in zip((displays[0], displays[1], displays[3], displays[4],
                           displays[6], displays[7]), digits):
    display.root_group = digit
displays[2].root_group = make_text(":", 8)
displays[5].root_group = make_text(":", 8)
am_pm = make_text("WiFi", 5)  # until the clock has the time
displays[8].root_group = am_pm


def show_time(n):
    hour = n.tm_hour % 12 or 12
    digits[0].hidden = hour < 10  # 9:05, not 09:05
    am_or_pm = "AM" if n.tm_hour < 12 else "PM"
    if am_pm.text != am_or_pm:
        am_pm.text = am_or_pm
    values = (hour // 10, hour % 10, n.tm_min // 10, n.tm_min % 10,
              n.tm_sec // 10, n.tm_sec % 10)
    # Each flip takes a moment, so change the seconds first to keep them on time.
    for d, value in reversed(list(zip(digits, values))):
        d.value = value

pool = socketpool.SocketPool(wifi.radio)
ntp = adafruit_ntp.NTP(pool, tz_offset=UTC_OFFSET)


def set_clock_from_internet():
    """Join Wi-Fi and set the board's clock to internet time."""
    try:
        if not wifi.radio.connected:
            ssid = os.getenv("CIRCUITPY_WIFI_SSID")
            if not ssid:
                print("Add CIRCUITPY_WIFI_SSID and CIRCUITPY_WIFI_PASSWORD to settings.toml")
                return False
            print("Connecting to", ssid)
            wifi.radio.connect(ssid, os.getenv("CIRCUITPY_WIFI_PASSWORD"))
        rtc.RTC().datetime = ntp.datetime
        print("Got the time.")
        return True
    except (ConnectionError, OSError, ArithmeticError) as error:
        print("Could not get the time:", error)
        return False


have_time = False
next_sync = 0
last_second = None
while True:
    # Set the clock from the internet at startup, then once an hour
    if time.monotonic() >= next_sync:
        if set_clock_from_internet():
            have_time = True
            next_sync = time.monotonic() + 3600
        else:
            next_sync = time.monotonic() + 30

    if have_time:
        now = time.localtime()
        if now.tm_sec != last_second:
            last_second = now.tm_sec
            show_time(now)
