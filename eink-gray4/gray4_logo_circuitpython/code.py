# SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Show the Adafruit logo in four gray levels on the 1.54" 200x200 SSD1681 e-ink display.

Wired to a Feather ESP32-S3. Needs adafruit_ssd1681 2.1.0 or later.
"""

import time

import board
import displayio
from fourwire import FourWire

import adafruit_ssd1681

displayio.release_displays()

spi = board.SPI()  # Uses SCK and MOSI
epd_cs = board.D9
epd_dc = board.D10
epd_reset = board.D11
epd_busy = board.D12

display_bus = FourWire(spi, command=epd_dc, chip_select=epd_cs, reset=epd_reset, baudrate=1000000)
time.sleep(1)

display = adafruit_ssd1681.SSD1681(
    display_bus,
    width=200,
    height=200,
    busy_pin=epd_busy,
    rotation=180,
    custom_lut=adafruit_ssd1681.GRAY4_LUT,
    grayscale=True,
)

# A 4-color indexed bitmap: white, light gray, dark gray and black
logo = displayio.OnDiskBitmap("/adafruit_logo_gray4.bmp")
group = displayio.Group()
group.append(displayio.TileGrid(logo, pixel_shader=logo.pixel_shader))

display.root_group = group
display.refresh()
print("refreshed")

while True:
    time.sleep(10)
