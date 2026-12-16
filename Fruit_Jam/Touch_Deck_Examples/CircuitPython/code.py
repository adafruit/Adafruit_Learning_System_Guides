# SPDX-FileCopyrightText: 2026 Liz Clark for Adafruit Industries
# SPDX-License-Identifier: MIT

"""
Touch paint example for Fruit Jam Touch Deck
"""

import board
import displayio
import supervisor
import fourwire
import bitmaptools
import adafruit_ili9341
import adafruit_tsc2007
import simpleio

# Release any display and its resources kept from an earlier run.
if supervisor.runtime.display:
    supervisor.runtime.display.deinit()

ROTATION = 0
spi = board.SPI()
tft_cs = board.D6
tft_dc = board.D7
display_bus = fourwire.FourWire(spi, command=tft_dc, chip_select=tft_cs)
display = adafruit_ili9341.ILI9341(display_bus, width=320, height=240, rotation=ROTATION)
# Show the REPL and errors on this display.
supervisor.runtime.display = display

WIDTH = display.width
HEIGHT = display.height

i2c = board.I2C()
touch = adafruit_tsc2007.TSC2007(i2c, irq=None)

SWAP_XY = True
RAW_LEFT, RAW_RIGHT = 165, 3655
RAW_TOP, RAW_BOTTOM = 3865, 229
MIN_PRESSURE = 100

splash = displayio.Group()
bitmap = displayio.Bitmap(WIDTH, HEIGHT, 8)
color_palette = displayio.Palette(8)
color_palette[0] = 0x000000
color_palette[1] = 0xFF0000
color_palette[2] = 0xFFFF00
color_palette[3] = 0x00FF00
color_palette[4] = 0x00FFFF
color_palette[5] = 0x0000FF
color_palette[6] = 0xFF00FF
color_palette[7] = 0xFFFFFF

tile_grid = displayio.TileGrid(bitmap, pixel_shader=color_palette)
splash.append(tile_grid)
display.root_group = splash


def touch_to_screen(p):
    """Convert a raw TSC2007 reading into display pixel coordinates."""
    raw_a, raw_b = p["x"], p["y"]
    if SWAP_XY:
        raw_a, raw_b = raw_b, raw_a
    sx = int(simpleio.map_range(raw_a, RAW_LEFT, RAW_RIGHT, 0, WIDTH - 1))
    sy = int(simpleio.map_range(raw_b, RAW_TOP, RAW_BOTTOM, 0, HEIGHT - 1))
    return sx, sy

pixel_size = 10
palette_height = 45            # height of the color strip at the top
swatch_width = WIDTH // 8      # 8 swatches across the top

# Swatch order across the top: white, red, yellow, green, cyan, blue, magenta, black
swatch_colors = (7, 1, 2, 3, 4, 5, 6, 0)
for slot, color in enumerate(swatch_colors):
    x1 = slot * swatch_width
    bitmaptools.fill_region(bitmap, x1, 0, x1 + swatch_width, palette_height, color)

current_color = 7

while True:
    if not touch.touched:
        continue
    point = touch.touch
    if point["pressure"] < MIN_PRESSURE:
        continue  # ignore light / false touches

    x, y = touch_to_screen(point)

    if y < palette_height:
        current_color = bitmap[x, y]
    else:
        x1 = max(x - pixel_size // 2, 0)
        y1 = max(y - pixel_size // 2, palette_height)
        x2 = min(x1 + pixel_size, WIDTH)
        y2 = min(y1 + pixel_size, HEIGHT)
        bitmaptools.fill_region(bitmap, x1, y1, x2, y2, current_color)
