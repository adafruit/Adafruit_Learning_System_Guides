# SPDX-FileCopyrightText: 2018 Limor Fried for Adafruit Industries
#
# SPDX-License-Identifier: MIT

# Simple NEC remote decode-and-type keyboard example
# When used with the Adafruit NEC remote will act like a keyboard and
# type out keypresses.

import time
import adafruit_irremote
from adafruit_hid.keyboard import Keyboard
from adafruit_hid.keycode import Keycode
from adafruit_hid.keyboard_layout_us import KeyboardLayoutUS
import adafruit_dotstar
import pulseio
import board
import usb_hid

led = adafruit_dotstar.DotStar(board.APA102_SCK, board.APA102_MOSI, 1)

# The keyboard object!
time.sleep(1)  # Sleep for a bit to avoid a race condition on some systems
keyboard = Keyboard(usb_hid.devices)
keyboard_layout = KeyboardLayoutUS(keyboard)  # We're in the US :)

# our infrared pulse decoder helpers
pulsein = pulseio.PulseIn(board.REMOTEIN, maxlen=120, idle_state=True)
decoder = adafruit_irremote.GenericDecode()
# size must match what you are decoding! for NEC use 4
received_code = bytearray(4)


# Make a list of lists with the IR code expected and our keypress out's
infrared_to_key = (
    ([0, 253, 64, 191], (Keycode.LEFT_CONTROL, Keycode.UP_ARROW)),  # Vol+
    ([0, 253, 0, 255],  (Keycode.LEFT_CONTROL, Keycode.DOWN_ARROW)), # Vol-
    ([0, 253, 128, 127],(Keycode.SPACE,)),
    ([0, 253, 144, 111],(Keycode.ENTER,)),        # Enter / Save
    ([0, 253, 112, 143],(Keycode.DELETE,)),       # Backwards arrow
    ([0, 253, 96, 159], (Keycode.ESCAPE,)),       # Setup
    ([0, 253, 176, 79], (Keycode.DOWN_ARROW,)),
    ([0, 253, 16, 239], (Keycode.LEFT_ARROW,)),
    ([0, 253, 160, 95], (Keycode.UP_ARROW,)),
    ([0, 253, 80, 175], (Keycode.RIGHT_ARROW,)),
    ([0, 253, 48, 207], (Keycode.ZERO,)),
    ([0, 253, 8, 247],  (Keycode.ONE,)),
    ([0, 253, 136, 119],(Keycode.TWO,)),
    ([0, 253, 72, 183], (Keycode.THREE,)),
    ([0, 253, 40, 215], (Keycode.FOUR,)),
    ([0, 253, 168, 87], (Keycode.FIVE,)),
    ([0, 253, 104, 151],(Keycode.SIX,)),
    ([0, 253, 24, 231], (Keycode.SEVEN,)),
    ([0, 253, 152, 103],(Keycode.EIGHT,)),
    ([0, 253, 88, 167], (Keycode.NINE,)),

)

print("Ready for NEC remote input!")

while True:
    led[0] = (0, 0, 0)   # LED off
    pulses = decoder.read_pulses(pulsein)
    #print("\tHeard", len(pulses), "Pulses:", pulses)
    try:
        code = decoder.decode_bits(pulses)
        print("Decoded:", code)
        # Reads 4-byte code transmitted by NEC remotes and
        # sends a matching key command
        for pairs in infrared_to_key:
            if pairs[0] == code:
                led[0] = (0, 100, 0)                   # flash green
                print("Matched IR code to keypresses: ", pairs[1])
                keyboard.press(*pairs[1])
                keyboard.release_all()
    except adafruit_irremote.IRNECRepeatException:     # unusual short code!
        print("NEC repeat!")
    except adafruit_irremote.IRDecodeException as e:   # failed to decode
        led[0] = (100, 0, 0)                           # flash red
        print("Failed to decode: ", e.args)
    print("----------------------------")
