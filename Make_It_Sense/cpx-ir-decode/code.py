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

last_command = None

while True:
    try:
        pulses = decoder.read_pulses(pulsein)
    except MemoryError as e:
        print("Memory error: ", e)
        continue
    print("Heard", len(pulses), "Pulses:", pulses)
    command = None
    try:
        code = decoder.decode_bits(pulses)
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

    if command == 8:  # IR button 1
        pixels[1] = (0, 30, 0)
    elif command == 136:  # 2
        pixels[2] = (0, 30, 0)
    elif command == 72:  # 3
        pixels[3] = (0, 30, 0)
    elif command == 40:  # 4
        pixels[4] = (0, 30, 0)
    elif command == 168:  # 5
        pixels[5] = (0, 30, 0)
    elif command == 104:  # 6
        pixels[6] = (0, 30, 0)
    elif command == 24:  # 7
        pixels[7] = (0, 30, 0)
    elif command == 152:  # 8
        pixels[8] = (0, 30, 0)
    elif command == 88:  # 9
        pixels[9] = (0, 30, 0)
    elif command == 48:  # 0
        pixels[0] = (0, 30, 0)
    elif command in (144, 112):
        pixels.fill((0, 0, 0)) # clear on enter or back key
