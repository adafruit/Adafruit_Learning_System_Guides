# SPDX-FileCopyrightText: 2026 Noe Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""Circuit Playground Bluefruit Holiday Light Bulb
Use the Bluefruit Connect app to control CPB NeoPixels"""
import board
import neopixel
from adafruit_ble import BLERadio
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.services.nordic import UARTService
from adafruit_bluefruit_connect.packet import Packet
from adafruit_bluefruit_connect.color_packet import ColorPacket
from adafruit_bluefruit_connect.button_packet import ButtonPacket
from adafruit_led_animation.animation.rainbow import Rainbow

# Setup NeoPixels
pixel_pin = board.NEOPIXEL
pixel_num = 10
pixels = neopixel.NeoPixel(pixel_pin, pixel_num, brightness=1, auto_write=False)
rainbow = Rainbow(pixels, speed=0.01, period=10)

# BLE setup (Bluefruit Connect talks to the board over the UART service)
ble = BLERadio()
ble.name = "Holiday Lightbulb"  # Name shown in Bluefruit Connect
uart = UARTService()
advertisement = ProvideServicesAdvertisement(uart)

rainbow_on = True

def set_all(color):
    """Fill every NeoPixel with one color and push it to the LEDs."""
    pixels.fill(color)
    pixels.show()

while True:
    # Advertise until the phone connects
    ble.start_advertising(advertisement)

    while not ble.connected:
        # Keep the rainbow running even before a phone connects
        if rainbow_on:
            rainbow.animate()

    ble.stop_advertising()

    # Connected: handle incoming packets and keep animating
    while ble.connected:
        if uart.in_waiting:
            try:
                packet = Packet.from_stream(uart)
            except ValueError:
                # Malformed or partial packet, skip it
                packet = None
            if packet is not None:
                if isinstance(packet, ColorPacket):
                    # Color Picker module: apply the chosen color to all 10 pixels
                    rainbow_on = False
                    set_all(packet.color)
            
                elif isinstance(packet, ButtonPacket) and packet.pressed:
                    # Control Pad module: act on press only, ignore release
                    if packet.button == ButtonPacket.BUTTON_1:
                        # "1" starts the rainbow animation
                        rainbow_on = True
                    elif packet.button == ButtonPacket.BUTTON_2:
                        # "2" turns everything off
                        rainbow_on = False
                        set_all((0, 0, 0))

        if rainbow_on:
            rainbow.animate()

    # Phone disconnected: loop back to advertising again
