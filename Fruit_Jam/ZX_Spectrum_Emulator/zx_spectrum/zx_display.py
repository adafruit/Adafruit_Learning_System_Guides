# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel, too-many-locals

"""
HDMI video + audio for the ZX Spectrum (zx_machine.py) on the Fruit Jam.
Import and call open_hdmi() at the very top of code.py, before zx_machine and the native
module: if it has to create a framebuffer, picodvi needs SRAM outside the GC heap, and after a
hard reset there isn't enough left later.

Preferred: the boot display. With CIRCUITPY_DISPLAY_WIDTH=320 and
CIRCUITPY_DISPLAY_COLOR_DEPTH=16 in settings.toml, the console display at startup is already
a 320x240 RGB565 picodvi framebuffer, and supervisor.runtime.audio is the AudioOut that
sends sound with it (its buffers are reserved at boot). zx_render draws straight into that
framebuffer; the FramebufferDisplay is kept (auto_refresh off) for the web display mirror
and to give HDMI back to the console on exit. Nothing is allocated.
Fallback (another boot mode, or the boot display was released): release the displays, create
a 320x240 framebuffer (16-bit, else 8-bit) and a picodvi.AudioOut for it (~50 KB SRAM).
"""

def open_hdmi(width=320, height=240, audio=True, depths=(16, 8)):
    """Returns (framebuffer, display or None, audio output or None).
    depths: colour depths to try for a new framebuffer, in order (8-bit RGB332 needs 76.8 KB
    less SRAM than 16-bit; code.py falls back to it to make room for the cassette
    input). The boot display is reused only if 16 is in depths."""
    import picodvi
    import supervisor

    rt = supervisor.runtime
    d = rt.display
    f = getattr(d, "framebuffer", None) if d is not None else None
    if (
        16 in depths
        and isinstance(f, picodvi.Framebuffer)
        and f.width == width
        and f.height == height
        and f.color_depth == 16
    ):
        d.auto_refresh = False  # displayio must not draw the console over it
        a = None
        if audio:
            a = getattr(rt, "audio", None)
            how = "supervisor.runtime.audio"
            if a is None:
                a = _audio_for(f)
                how = "picodvi.AudioOut"
            print(
                "display: boot framebuffer %dx%d 16-bit; audio: %s"
                % (width, height, how if a is not None else "none")
            )
        return f, d, a
    import board

    # Release any display and its resources kept from an earlier run.
    if supervisor.runtime.display:
        supervisor.runtime.display.deinit()
    # The built-in display uses the DVI pins, so release it too.
    if board.DISPLAY:
        board.DISPLAY.deinit()
    fb = None
    for depth in depths:
        try:
            fb = picodvi.Framebuffer(
                width,
                height,
                clk_dp=board.CKP,
                clk_dn=board.CKN,
                red_dp=board.D0P,
                red_dn=board.D0N,
                green_dp=board.D1P,
                green_dn=board.D1N,
                blue_dp=board.D2P,
                blue_dn=board.D2N,
                color_depth=depth,
            )
            print("display %dx%d, %d-bit" % (width, height, depth))
            break
        except MemoryError as e:
            print("display %d-bit failed: %s" % (depth, e))
    a = _audio_for(fb) if audio and fb is not None else None
    return fb, None, a


def _audio_for(fb):
    try:
        import picodvi

        return picodvi.AudioOut(fb)
    except (
        AttributeError,
        ImportError,
        MemoryError,
        ValueError,
        RuntimeError,
        NotImplementedError,
    ) as e:
        print("HDMI audio unavailable:", e)
        return None
