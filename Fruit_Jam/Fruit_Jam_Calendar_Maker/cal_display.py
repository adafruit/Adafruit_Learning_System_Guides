# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""The Calendar Maker's 320x240 DVI display.

``code.py`` makes the display before it imports the rest of the app. The framebuffer has to
be in the RP2350's internal RAM. The display also works with nothing
plugged into the DVI port, for instance for the web workflow display mirror at /cp/display/.
"""

import supervisor

W, H = 320, 240


def setup_display():
    """The 320x240 DVI display (as ``adafruit_fruitjam.peripherals.request_display_config``)."""
    d = supervisor.runtime.display
    if d is not None and (d.width, d.height) == (W, H):
        return d
    import board  # pylint: disable=import-outside-toplevel
    import framebufferio  # pylint: disable=import-outside-toplevel
    import picodvi  # pylint: disable=import-outside-toplevel

    # Release any display and its resources kept from an earlier run.
    if supervisor.runtime.display:
        supervisor.runtime.display.deinit()
    # The built-in display uses the DVI pins, so release it too.
    if board.DISPLAY:
        board.DISPLAY.deinit()
    fb = picodvi.Framebuffer(
        W,
        H,
        clk_dp=board.CKP,
        clk_dn=board.CKN,
        red_dp=board.D0P,
        red_dn=board.D0N,
        green_dp=board.D1P,
        green_dn=board.D1N,
        blue_dp=board.D2P,
        blue_dn=board.D2N,
        color_depth=16,
    )
    supervisor.runtime.display = framebufferio.FramebufferDisplay(fb)
    return supervisor.runtime.display
