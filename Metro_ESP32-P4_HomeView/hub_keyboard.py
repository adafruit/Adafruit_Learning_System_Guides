# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-branches,too-many-statements
"""A USB keyboard on the Metro ESP32-P4's USB host (USB-A) port, for the Home Hub.
From the Metro ESP32-P4 demo's demo_tiles.py, plus Ctrl detection."""

import array
import time
import usb.core
import adafruit_usb_host_descriptors


# ---------- USB keyboard ----------
class Keyboard:
    """Reads a USB keyboard's key presses, the same way as the Metro ESP32-P4
    "USB host read data" example: find the device, set its configuration, then
    read its 8-byte reports (modifiers, reserved, up to six key codes).

    poll() returns the keys pressed since the last call: single characters, or
    names like "ENTER", "BACKSPACE", "TAB", "ESC", "LEFT", "RIGHT", "UP", "DOWN"
    and "F1" to "F12". Ctrl+Space comes through as "CTRL+SPACE" (the hub's command
    bar) and Shift+Tab as "SHIFT+TAB"; other Ctrl combinations are reported as
    the plain key. Keyboards can be
    plugged in and unplugged at any time."""

    POLL_MS = 20     # how long each poll() may wait for a report
    SCAN_EVERY = 2   # seconds between looks for a keyboard when there is none
    NAMES = {0x28: "ENTER", 0x58: "ENTER", 0x29: "ESC", 0x2A: "BACKSPACE", 0x4C: "BACKSPACE",
             0x2B: "TAB", 0x4F: "RIGHT", 0x50: "LEFT", 0x51: "DOWN", 0x52: "UP",
             0x4B: "PGUP", 0x4E: "PGDN", 0x4A: "HOME", 0x4D: "END",
             0x54: "/", 0x55: "*", 0x56: "-", 0x57: "+"}
    PLAIN = "abcdefghijklmnopqrstuvwxyz1234567890"      # key codes 0x04 to 0x27
    SHIFTED = "ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()"
    PUNCTUATION = " -=[]\\#;'`,./"                      # key codes 0x2C to 0x38
    PUNCTUATION_SHIFTED = " _+{}|~:\"~<>?"
    KEYPAD = "1234567890."                              # key codes 0x59 to 0x63

    def __init__(self):
        self.device = None
        self.name = None       # the keyboard's product name, while one is connected
        self.endpoint = None
        # One boot report. A bigger buffer is a bigger USB read, which by USB rules
        # doesn't finish until the keyboard has sent enough full 8-byte packets to
        # fill it - with a 20 ms timeout it never did (Mikey, 2026-11-25).
        self.report = array.array("B", [0] * 8)
        self.down = ()         # key codes held in the last report
        self.shift = self.caps = self.ctrl = False
        self.repeat_code, self.repeat_at = None, 0
        self.next_scan = 0
        self.debug_reads = 0
        self.timeouts = 0
        self.errors = 0        # read errors in a row
        self.error_total = 0
        self.failed = {}       # (vendor, product) -> when to try that device again

    @staticmethod
    def _has_xinput(device):
        """True if the device also has an XInput gamepad interface (class 0xFF,
        subclass 0x5D, protocol 0x01). Some wireless gamepad receivers, such as the
        8BitDo Pro 3 receiver, add a keyboard interface next to it. Those are left to
        the gamepad code: claiming the keyboard interface makes the receiver drop
        the pad."""
        config = adafruit_usb_host_descriptors.get_configuration_descriptor(device, 0)
        i = 0
        while i + 7 < len(config) and config[i]:
            if config[i + 1] == 4 and tuple(config[i + 5:i + 8]) == (0xFF, 0x5D, 0x01):
                return True
            i += config[i]
        return False

    def connect(self):
        """Look for a keyboard on the host port. True if one was found. A device
        that fails is reported once (with the step that failed) and left alone
        for a while, so the console isn't flooded every scan."""
        for device in usb.core.find(find_all=True):
            ident = (device.idVendor, device.idProduct)
            if self.failed.get(ident, 0) > time.monotonic():
                continue
            step = "descriptors"
            try:
                interface, endpoint = (
                    adafruit_usb_host_descriptors.find_boot_keyboard_endpoint(device))
                if endpoint is None or self._has_xinput(device):
                    continue
                # CircuitPython itself uses a USB keyboard for the REPL; take it over
                step = "detach"
                if device.is_kernel_driver_active(interface):
                    device.detach_kernel_driver(interface)
                step = "set_configuration"
                device.set_configuration()
                try:  # ask for plain 8-byte "boot" reports (most keyboards already do)
                    device.ctrl_transfer(0x21, 0x0B, 0, interface, None)
                except usb.core.USBError as e:
                    print("Keyboard: SET_PROTOCOL refused:", repr(e))
                try:  # SET_IDLE 0: report on every change (some keyboards stay quiet otherwise)
                    device.ctrl_transfer(0x21, 0x0A, 0, interface, None)
                except usb.core.USBError as e:
                    print("Keyboard: SET_IDLE refused:", repr(e))
                self.debug_reads = 3    # print the first raw reports from this keyboard
                step = "product name"
                try:
                    # some devices pad the name with NULs, which a label can't draw
                    self.name = (device.product or "USB keyboard").replace("\x00", "").strip()
                except usb.core.USBError:
                    self.name = "USB keyboard"
                self.device, self.endpoint = device, endpoint
                self.down, self.repeat_code = (), None
                self.timeouts = 0
                print(f"Keyboard: {self.name} ({ident[0]:04x}:{ident[1]:04x}),",
                      f"endpoint 0x{endpoint:02x}")
                return True
            except Exception as e:  # pylint: disable=broad-except
                if ident not in self.failed:   # say it once per device, then retry quietly
                    print(f"USB device {ident[0]:04x}:{ident[1]:04x} skipped at {step}: {e!r}"
                          "  (will keep trying)")
                self.failed[ident] = time.monotonic() + 5
        return False

    def translate(self, code):
        """A key code as a character or a key name; None for keys that aren't used."""
        key = self.NAMES.get(code)
        if 0x04 <= code <= 0x27:
            upper = self.shift != (self.caps and code <= 0x1D)  # caps lock: letters only
            key = (self.SHIFTED if upper else self.PLAIN)[code - 0x04]
        elif 0x2C <= code <= 0x38:
            key = (self.PUNCTUATION_SHIFTED if self.shift else self.PUNCTUATION)[code - 0x2C]
        elif 0x3A <= code <= 0x45:
            key = f"F{code - 0x39}"
        elif 0x59 <= code <= 0x63:
            key = self.KEYPAD[code - 0x59]
        return key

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
            count = 0  # nothing new; keys may still be held
            self.timeouts += 1
            if self.timeouts == 5000:   # ~100 s without a single report: say so once
                print(f"Keyboard: {self.timeouts} polls without a report (is it sending?)")
        except usb.core.USBError as e:
            # Behind a hub a read sometimes fails and the next one works, so only
            # give up after several in a row. Reconnecting (set_configuration) on
            # a single error loses the keyboard's reports.
            self.errors += 1
            self.error_total += 1
            if self.error_total % 500 == 0:
                print("Keyboard: read errors so far:", self.error_total)
            if self.errors < 5:
                return []
            print("Keyboard unplugged:", repr(e))
            self.device = self.name = None
            self.next_scan = now + self.SCAN_EVERY
            return []
        self.errors = 0
        if count and self.debug_reads:
            self.debug_reads -= 1
            print("Keyboard report:", count, "bytes:",
                  " ".join(f"{b:02X}" for b in self.report[:max(8, count)]))
        keys = []
        if count >= 8:
            self.shift = bool(self.report[0] & 0x22)  # left or right shift
            self.ctrl = bool(self.report[0] & 0x11)   # left or right ctrl
            pressed = tuple(code for code in self.report[2:8] if code > 3)
            for code in pressed:
                if code in self.down:
                    continue
                if code == 0x39:
                    self.caps = not self.caps
                key = self.translate(code)
                if key is None:
                    print(f"Keyboard: unknown key code 0x{code:02X}, "
                          f"modifiers 0x{self.report[0]:02X}")
                if key == " " and self.ctrl:
                    key = "CTRL+SPACE"
                elif key == "TAB" and self.shift:
                    key = "SHIFT+TAB"
                if key:
                    keys.append(key)
                    self.repeat_code, self.repeat_at = code, now + 0.5
            if self.repeat_code not in pressed:
                self.repeat_code = None
            self.down = pressed
        elif self.repeat_code is not None and now >= self.repeat_at:
            key = self.translate(self.repeat_code)  # held down: auto-repeat
            if key in ("BACKSPACE", "UP", "DOWN", "F1", "F2", "PGUP", "PGDN", "-", "+", "="):
                keys.append(key)
            self.repeat_at = now + 0.05
        return keys
