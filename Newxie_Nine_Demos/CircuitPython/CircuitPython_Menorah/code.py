# SPDX-FileCopyrightText: 2026 Scott Shawcroft for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Newxie Nine Menorah - shows a candle gif on each display
cap touch pad toggles the display backlight on/off"""

import time

import board
import busdisplay
import displayio
import supervisor
import fourwire
import videocore
import videogif
import adafruit_mpr121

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
BACKLIGHTS = tuple(reversed(board.BACKLIGHTS))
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
multi_bus = fourwire.FourWire(
    (spi1, spi2),
    command=board.TFT_DC,
    chip_select=CHIP_SELECTS,
    baudrate=40_000_000,
)
display = busdisplay.BusDisplay(
    multi_bus,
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
# Show the REPL and errors on this display.
supervisor.runtime.display = display

# videogif decodes frames in the background into VideoBuffer's plain buffer.
candle = videogif.GifDecoder("/candle.gif")
framebuffer = bytearray(candle.width * candle.height * 2)
video = videocore.VideoBuffer(framebuffer)
video.x = (WIDTH - candle.width) // 2
video.y = (HEIGHT - candle.height) // 2
video.play(candle)

group = displayio.Group()
group.append(video)
display.root_group = group

# The board-owned backlight objects stay allocated when the displays are released.
for backlight in BACKLIGHTS:
    backlight.value = False

touch = adafruit_mpr121.MPR121(board.I2C())
was_touched = [False] * len(BACKLIGHTS)

while True:
    # GIF decoding runs in the background. A new touch on pads 0-8 toggles
    # the matching display's backlight.
    touched_pins = touch.touched_pins
    for pad, backlight in enumerate(BACKLIGHTS):
        touched = touched_pins[pad]
        if touched and not was_touched[pad]:
            backlight.value = not backlight.value
        was_touched[pad] = touched

    time.sleep(0.01)
