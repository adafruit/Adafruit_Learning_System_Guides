# SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-branches
"""A wired Xbox 360-style (XInput) gamepad on the Metro ESP32-P4's USB host port,
for the Home Hub. It works alongside hub_keyboard.py: poll() returns key names.
The pad's own buttons (d-pad, A, B, triggers) get their own names, "PAD_...", so
code.py can use them to move around the page without changing what the keyboard's
arrow keys do; the rest share the keyboard's names."""

import array
import time
import usb.core


class Gamepad:
    """Reads an XInput gamepad (interface class 0xFF, subclass 0x5D, protocol 0x01,
    e.g. 045e:028e) and turns its buttons into key names:

    d-pad / left stick -> "PAD_UP" "PAD_DOWN" "PAD_LEFT" "PAD_RIGHT",
    A -> "PAD_A", B -> "PAD_B", LT / RT -> "PAD_LT" / "PAD_RT",
    LB / RB -> "SHIFT+TAB" / "TAB", Start -> " " (play/pause),
    Back -> "CTRL+SPACE" (command bar).

    Report layout (checked on a 045e:028e pad on bene, 2026-11-30): byte 0 is 0x00
    for an input report, byte 2 has the d-pad, Start, Back and stick clicks, byte 3
    has LB, RB, Guide, A, B, X, Y, bytes 4 and 5 are the triggers (0-255), bytes
    6-13 are the sticks as signed 16-bit little-endian, up is positive."""

    POLL_MS = 10      # how long each poll() may wait for a report
    SCAN_EVERY = 2    # seconds between looks for a gamepad when there is none
    STICK_ON = 20000  # stick past this counts as a d-pad press
    STICK_OFF = 12000  # ...and must come back inside this to release
    TRIGGER_ON = 128

    # bit in (byte 2 | byte 3 << 8) -> key name
    BUTTONS = {0x0001: "PAD_UP", 0x0002: "PAD_DOWN", 0x0004: "PAD_LEFT", 0x0008: "PAD_RIGHT",
               0x0010: " ", 0x0020: "CTRL+SPACE",
               0x0100: "SHIFT+TAB", 0x0200: "TAB",
               0x1000: "PAD_A", 0x2000: "PAD_B"}
    LT, RT = 0x10000, 0x20000  # triggers, as extra bits past the 16 button bits
    TRIGGERS = {LT: "PAD_LT", RT: "PAD_RT"}
    # keys that repeat while held -> seconds between repeats (after a 0.5 s wait)
    REPEATS = {"PAD_UP": 0.25, "PAD_DOWN": 0.25, "PAD_LEFT": 0.25, "PAD_RIGHT": 0.25,
               "PAD_LT": 0.08, "PAD_RT": 0.08}

    def __init__(self):
        self.device = None
        self.name = None       # the pad's product name, while one is connected
        self.endpoint = None
        self.report = array.array("B", [0] * 32)
        self.down = 0          # bits held in the last report
        self.stick = 0         # d-pad bits the left stick is holding
        self.repeat_bit, self.repeat_at = None, 0
        self.next_scan = 0
        self.errors = 0        # read errors in a row
        self.failed = {}       # (vendor, product) -> when to try that device again

    @staticmethod
    def _xinput_endpoints(device):
        """The interrupt IN and OUT endpoints of the device's XInput interface. The IN
        endpoint is None if the device has no XInput interface; the OUT endpoint is None
        if the interface has none."""
        config = bytearray(255)
        count = device.ctrl_transfer(0x80, 6, 0x0200, 0, config)
        i, in_xinput = 0, False
        endpoint_in = endpoint_out = None
        while i + 1 < count and config[i]:
            length, kind = config[i], config[i + 1]
            if kind == 4:  # interface
                if endpoint_in is not None:
                    break  # only the first XInput interface
                in_xinput = tuple(config[i + 5:i + 8]) == (0xFF, 0x5D, 0x01)
            elif kind == 5 and in_xinput:  # endpoint
                address, attributes = config[i + 2], config[i + 3]
                if attributes & 0x03 == 3:
                    if address & 0x80:
                        endpoint_in = endpoint_in or address
                    else:
                        endpoint_out = endpoint_out or address
            i += length
        return endpoint_in, endpoint_out

    def connect(self):
        """Look for an XInput gamepad on the host port. True if one was found."""
        for device in usb.core.find(find_all=True):
            ident = (device.idVendor, device.idProduct)
            if self.failed.get(ident, 0) > time.monotonic():
                continue
            step = "descriptors"
            try:
                endpoint, endpoint_out = self._xinput_endpoints(device)
                if endpoint is None:
                    continue
                step = "set_configuration"
                device.set_configuration()
                # Player 1 light. Some pads send all-zero reports until they get one,
                # others do not take it, so a failure here is not fatal.
                if endpoint_out is not None:
                    try:
                        device.write(endpoint_out, bytes((0x01, 0x03, 0x06)), timeout=200)
                    except usb.core.USBError as e:
                        print(f"Gamepad: LED on endpoint 0x{endpoint_out:02x} failed: {e!r}")
                try:
                    self.name = (device.product or "Gamepad").replace("\x00", "").strip()
                except usb.core.USBError:
                    self.name = "Gamepad"
                self.device, self.endpoint = device, endpoint
                self.down = self.stick = 0
                self.repeat_bit, self.errors = None, 0
                print(f"Gamepad: {self.name} ({ident[0]:04x}:{ident[1]:04x}),",
                      f"endpoint 0x{endpoint:02x}")
                return True
            except Exception as e:  # pylint: disable=broad-except
                if ident not in self.failed:
                    print(f"Gamepad: {ident[0]:04x}:{ident[1]:04x} skipped at {step}: {e!r}")
                self.failed[ident] = time.monotonic() + 5
        return False

    def _axis(self, offset):
        value = self.report[offset] | self.report[offset + 1] << 8
        return value - 65536 if value > 32767 else value

    def _stick_bits(self):
        """Left stick as d-pad bits, with hysteresis so it doesn't chatter."""
        x, y = self._axis(6), self._axis(8)
        bits = 0
        for bit, value, sign in ((0x0004, x, -1), (0x0008, x, 1),
                                 (0x0002, y, -1), (0x0001, y, 1)):
            limit = self.STICK_OFF if self.stick & bit else self.STICK_ON
            if value * sign > limit:
                bits |= bit
        self.stick = bits
        return bits

    def _key(self, bit):
        return self.BUTTONS.get(bit) or self.TRIGGERS.get(bit)

    def poll(self):
        """Keys pressed since the last call, as a list (usually empty)."""
        now = time.monotonic()
        if self.device is None:
            if now >= self.next_scan:
                self.next_scan = now + self.SCAN_EVERY
                self.connect()
            return []
        try:
            count = self.device.read(self.endpoint, self.report, timeout=self.POLL_MS)
        except usb.core.USBTimeoutError:
            count = 0
        except usb.core.USBError as e:
            self.errors += 1
            if self.errors < 5:
                return []
            print("Gamepad unplugged:", repr(e))
            self.device = self.name = None
            self.next_scan = now + self.SCAN_EVERY
            return []
        self.errors = 0
        keys = []
        if count >= 14 and self.report[0] == 0x00:  # an input report
            held = self.report[2] | self.report[3] << 8
            held |= self._stick_bits()
            if self.report[4] >= self.TRIGGER_ON:
                held |= self.LT
            if self.report[5] >= self.TRIGGER_ON:
                held |= self.RT
            pressed = held & ~self.down
            bit = 1
            while bit <= pressed:
                if pressed & bit:
                    key = self._key(bit)
                    if key:
                        keys.append(key)
                        self.repeat_bit, self.repeat_at = bit, now + 0.5
                bit <<= 1
            if self.repeat_bit is not None and not held & self.repeat_bit:
                self.repeat_bit = None
            self.down = held
        if not keys and self.repeat_bit is not None and now >= self.repeat_at:
            key = self._key(self.repeat_bit)
            if key in self.REPEATS:
                keys.append(key)
            self.repeat_at = now + self.REPEATS.get(key, 0.05)
        return keys
