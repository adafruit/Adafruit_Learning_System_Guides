# SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Spin a teapot GIF on the 1.54" 200x200 e-ink display with fast partial updates.

Needs CircuitPython 11 or later. Wiring for a Feather and the EYESPI breakout:
TCS to D9, DC to D10, RST to D11, BUSY to D12. The Feather RP2040 ThinkInk uses its
24-pin connector instead.

Fast updates exceed panel makers' refresh limits, and long-term wear on the panel is unknown.
"""

import time

import board
import busio
import displayio
import gifio
from fourwire import FourWire

import adafruit_ssd1681

LAG_FRAMES = 6  # 1 to 32: higher gives darker motion with more smear
CLEAN_SECONDS = 30  # wipe the gray build-up this often

if "EPD_MOSI" in dir(board):  # Feather RP2040 ThinkInk
    spi = busio.SPI(board.EPD_SCK, MOSI=board.EPD_MOSI, MISO=None)
    epd_cs = board.EPD_CS
    epd_dc = board.EPD_DC
    epd_reset = board.EPD_RESET
    epd_busy = board.EPD_BUSY
else:
    spi = board.SPI()  # Uses SCK and MOSI
    epd_cs = board.D9
    epd_dc = board.D10
    epd_reset = board.D11
    epd_busy = board.D12

displayio.release_displays()
display_bus = FourWire(
    spi, command=epd_dc, chip_select=epd_cs, reset=epd_reset, baudrate=20_000_000
)

# lag_frames turns on fast partial updates
display = adafruit_ssd1681.SSD1681(
    display_bus,
    width=200,
    height=200,
    rotation=180,
    busy_pin=epd_busy,
    lag_frames=LAG_FRAMES,
)

# Each GIF frame is decoded into one 8-bit bitmap that the display shows
teapot = gifio.OnDiskGif("teapot.gif", use_palette=True)
teapot.next_frame()
root = displayio.Group()
root.append(displayio.TileGrid(teapot.bitmap, pixel_shader=teapot.palette))
display.root_group = root

frames = 0
fps_start = last_clean = time.monotonic()
while True:
    if time.monotonic() - last_clean > CLEAN_SECONDS:
        display.clean()
        last_clean = time.monotonic()
    while display.busy:
        pass
    display.refresh()
    # The panel updates while the next frame is decoded
    teapot.next_frame()
    frames += 1
    if time.monotonic() - fps_start >= 5:
        print(f"{frames / (time.monotonic() - fps_start):.1f} fps")
        frames = 0
        fps_start = time.monotonic()
