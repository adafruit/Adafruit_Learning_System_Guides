# SPDX-FileCopyrightText: 2017 John Park for Adafruit Industries
#
# SPDX-License-Identifier: MIT

import adafruit_irremote
import board
import digitalio
import neopixel
import pulseio

pixels = neopixel.NeoPixel(board.NEOPIXEL, 10)

red_led = digitalio.DigitalInOut(board.D13)
red_led.direction = digitalio.Direction.OUTPUT

pulsein = pulseio.PulseIn(board.REMOTEIN, maxlen=120, idle_state=True)
decoder = adafruit_irremote.GenericDecode()

# among others, this example works with the Adafruit mini IR remote:
# https://www.adafruit.com/product/389
# size must match what you are decoding! for NEC use 4
received_code = bytearray(4)

# IR Remote Mapping
# (adafruit_irremote 5.0.0 and later; earlier versions decoded every bit inverted)
'''
 1: [0, 253, 8, 247]
 2: [0, 253, 136, 119]
 3: [0, 253, 72, 183]
 4: [0, 253, 40, 215]
 5: [0, 253, 168, 87]
 6: [0, 253, 104, 151]
 7: [0, 253, 24, 231]
 8: [0, 253, 152, 103]
 9: [0, 253, 88, 167]
 0: [0, 253, 48, 207]

^ : [0, 253, 160, 95]
v : [0, 253, 176, 79]
> : [0, 253, 80, 175]
< : [0, 253, 16, 239]

Enter: [0, 253, 144, 111]
Setup: [0, 253, 32, 223]
Stop/Mode: [0, 253, 96, 159]
Back: [0, 253, 112, 143]

Vol - : [0, 253, 0, 255]
Vol + : [0, 253, 64, 191]

Play/Pause: [0, 253, 128, 127]
'''

RED = (255, 0, 0)
GREEN = (0, 255, 0)
WHITE = (85, 85, 85)
BLUE = (0, 0, 255)
PINK = (128, 0, 128)
YELLOW = (148, 108, 0)
PURPLE = (200, 0, 55)
TEAL = (0, 200, 100)
ORANGE = (100, 45, 0)
BLACK = (0, 0, 0)

last_command = None

while True:
    red_led.value = False
    try:
        pulses = decoder.read_pulses(pulsein)
    except MemoryError as e:
        print("Memory error: ", e)
        continue
    red_led.value = True
    print("Heard", len(pulses), "Pulses:", pulses)
    command = None
    try:
        code = decoder.decode_bits(pulses, debug=False)
        if len(code) > 3:
            command = code[2]
        print("Decoded:", code)
    except adafruit_irremote.IRNECRepeatException:  # unusual short code!
        print("NEC repeat!")
        command = last_command
    except adafruit_irremote.IRDecodeException as e:  # failed to decode
        print("Failed to decode:", e)
    except MemoryError as e:
        print("Memory error: ", e)

    if command is None:
        continue
    last_command = command

    print("----------------------------")
    red_led.value = False

    if command == 8:  # IR button 1
        pixels.fill(RED)
    elif command == 136:  # 2
        pixels.fill(GREEN)
    elif command == 72:  # 3
        pixels.fill(WHITE)
    elif command == 40:  # 4
        pixels.fill(BLUE)
    elif command == 168:  # 5
        pixels.fill(PINK)
    elif command == 104:  # 6
        pixels.fill(YELLOW)
    elif command == 24:  # 7
        pixels.fill(PURPLE)
    elif command == 152:  # 8
        pixels.fill(TEAL)
    elif command == 88:  # 9
        pixels.fill(ORANGE)
    elif command == 48:
        pixels.fill(BLACK)  # 0/10+
