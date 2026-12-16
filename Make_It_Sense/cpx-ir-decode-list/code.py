# SPDX-FileCopyrightText: 2017 John Edgar Park for Adafruit Industries
#
# SPDX-License-Identifier: MIT

# Read Adafruit Remote Codes with Circuit Playground Express
#
# Simplified code based on https://learn.adafruit.com/remote-
# control-tree-ornament-with-circuit-playground-express?view=all
#
import adafruit_irremote
import board
import neopixel
import pulseio

pixels = neopixel.NeoPixel(board.NEOPIXEL, 10)

# Set up the reading of pulses on the IR receiver and the IR library
pulsein = pulseio.PulseIn(board.REMOTEIN, maxlen=120, idle_state=True)
decoder = adafruit_irremote.GenericDecode()

# Example works with the Adafruit mini IR remote #389
# The size below must match what you are decoding! For NEC use 4
received_code = bytearray(4)

# IR Remote Mapping (adafruit_irremote 5.0.0 and later)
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
# Use the third value in mappings above to identify each key in a list
keys = [48, 8, 136, 72, 40, 168, 104, 24, 152, 88, 48, 160,
        176, 80, 16, 144, 32, 96, 112, 0, 64, 128]

last_command = None

while True:
    try:
        pulses = decoder.read_pulses(pulsein)
    except MemoryError as e:
        print("Memory error: ", e)
        continue
    command = None
    try:
        code = decoder.decode_bits(pulses)
        if len(code) > 3:
            command = code[2]
        print("Decoded:", command)
    except adafruit_irremote.IRNECRepeatException:  # repeat command
        command = last_command
    except adafruit_irremote.IRDecodeException:  # failed to decode
        pass

    if command is None:
        continue
    last_command = command

    key_pressed = keys.index(command)
    if key_pressed <= 9:                  # if the keys 0-9 pressed
        pixels[key_pressed] = (0, 30, 0)  # make the neopixel green
    else:
        pixels.fill((0, 0, 0))  # clear on any non-numeric key
