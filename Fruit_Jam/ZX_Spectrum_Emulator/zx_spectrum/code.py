# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel, wrong-import-position, redefined-outer-name
# pylint: disable=too-many-branches, too-many-locals, too-many-statements, unsubscriptable-object
"""ZX Spectrum 48K emulator for the Adafruit Fruit Jam.

A Sinclair ZX Spectrum 48K on the Fruit Jam's HDMI output, with beeper sound over HDMI, a USB
keyboard on the USB host port, and tapes. The Z80 CPU, the ULA and the screen drawing are the
native module z80.armv7emsp.mpy; its C source and build script are in turbo_source_files/.

Tapes: at start a menu lists the .tap files in /zx (title.tap is included), /sd/zx and
/saves/zx, plus "Tape deck" when a USB audio input is plugged in. Up/Down (or w/s, k/j),
PgUp/PgDn, Home/End or 1-9 move, Enter loads, E opens the tape editor (view, rename, delete,
reorder, extract, save, T = copy to a cassette deck through the headphone jack).
  - a .tap file: LOAD "" (F2) reads it at once, through the ROM's tape routines.
  - Tape deck: a real cassette player into a USB audio adapter on the USB host port.
    LOAD "" (F2), then PLAY on the deck. SAVE then asks "1 = SAVED.TAP, 2 = tape deck"; the
    deck records from the headphone jack into its MIC in (press RECORD, then any key).
SAVE "name" appends to SAVED.TAP on the SD card (/sd/zx) when one is in, else on CPSAVES
(/saves/zx: the small flash partition CircuitPython mounts at /saves; Python can write it, the
computer sees it read-only). A SAVE inserts SAVED.TAP as the tape, so LOAD "name" / VERIFY
work at once. F6 steps through the tapes, F7 inserts SAVED.TAP.

USB keyboard: Shift = CAPS SHIFT, Ctrl / Alt = SYMBOL SHIFT, Esc = BREAK, Tab = EXTEND MODE,
F2 LOAD "", F8 keywords typed in full on / off, F10 quit, F12 reset. The full key list is at
the top of zx_machine.py. The serial console types on the Spectrum keyboard too; Ctrl-] q
quits, Ctrl-] l types LOAD "".

The Sinclair 48K ROM (zx/48.rom) is (c) 1982 Sinclair Research Ltd., now owned by Amstrad
plc. It is included unaltered, for use with emulators. Amstrad have kindly given
their permission for the redistribution of their copyrighted material but retain that
copyright. It must not be sold or charged for.

Credits: the Z80 core is superzazu/z80 by Nicolas Allemand (MIT,
https://github.com/superzazu/z80), with patches listed in turbo_source_files.
"""

import gc
import os
import sys
import time

import supervisor

# HDMI first: zx_display.open_hdmi() reuses the boot display (320x240 RGB565 with
# CIRCUITPY_DISPLAY_WIDTH=320 / CIRCUITPY_DISPLAY_COLOR_DEPTH=16 in settings.toml) and its
# supervisor.runtime.audio for the beeper. Otherwise it creates a framebuffer and a
# picodvi.AudioOut, which must happen before the native module and the 64 KB Z80 memory are
# loaded: picodvi allocates from SRAM outside the GC heap, and after a hard reset there isn't
# enough left later.
import zx_display

# Internal SRAM budget: the cassette input needs a USB isochronous ring (4-16 KB) + 5 KB of
# internal SRAM. A 16-bit 320x240 framebuffer (153.6 KB) + picodvi.AudioOut (~50 KB, HDMI
# sound) + the z80 native module can leave less than that. So: try 16-bit; if the tape input
# doesn't fit, swap to an 8-bit RGB332 framebuffer (76.8 KB less; colours slightly off, white a
# bit yellow) and try again.
# AUDIO = False gives no sound (16-bit, no AudioOut). DEPTHS = (8,) skips the 16-bit try.
AUDIO = True
DEPTHS = (16, 8)
fb, display, audio = zx_display.open_hdmi(audio=AUDIO, depths=DEPTHS)

# The native module next, before zx_machine.py is compiled, so its code still lands in SRAM.
import z80  # pylint: disable=unused-import

# The cassette input next, before the menu, while there's still SRAM for its USB buffers.
DECK = True  # False: no cassette input, no "Tape deck" menu entry
DECK_WAIT_S = 4  # USB enumeration lags a hard reset
# With a 16-bit framebuffer, use at least an 8 KB USB ring (~83 ms of packets): a smaller one
# can drop packets during a long GC pause and fail a load.
RING_SIZES_16 = (16384, 8192)
tape_in = None
if DECK:
    try:
        import zx_tape_in
    except ImportError as e:
        print("tape deck: unavailable (%s)" % e)
    else:
        tape_in = zx_tape_in.TapeIn.open(wait_s=DECK_WAIT_S, start=False)
        if tape_in is None:
            print("tape deck: no USB audio input found")
if tape_in is not None:
    if fb is not None and fb.color_depth == 16:
        tape_in.iso_sizes = RING_SIZES_16
    try:
        tape_in.start()
    except MemoryError:
        if fb is not None and fb.color_depth == 16 and 8 in DEPTHS:
            # make room with an 8-bit framebuffer (also replaces a reused boot display)
            print("tape in: not enough SRAM next to a 16-bit framebuffer; using 8-bit")
            if audio is not None:
                audio.deinit()
            if supervisor.runtime.display:
                supervisor.runtime.display.deinit()
            try:
                fb.deinit()
            except Exception:  # pylint: disable=broad-except
                pass
            fb = audio = display = None
            fb, display, audio = zx_display.open_hdmi(audio=AUDIO, depths=(8,))
            tape_in.iso_sizes = zx_tape_in.ISO_SIZES
            try:
                tape_in.start()
            except MemoryError as e:
                print("tape in: still no SRAM (%s)" % e)
                tape_in = None
        else:
            tape_in = None
    if tape_in is None:
        print("tape deck: no SRAM for the cassette input")
    else:
        tape_in.pause()

import zx_machine

supervisor.runtime.autoreload = False  # copying files over USB must not kill a game

# Tapes for the menu: the ones in TAPES that exist come first, in this order (the first is the
# default), and may be anywhere; then every other .tap file in TAPE_DIRS, sorted by name (a
# folder that isn't there is skipped). F6 in the Spectrum steps through the same list.
TAPE_DIRS = ["/zx", "/sd/zx", "/saves/zx"]
TAPES = ["/zx/title.tap"]

# Where SAVE writes: SAVED.TAP in the first folder here that's on a mounted filesystem Python
# can write. Swap the order to prefer CPSAVES over the SD card.
SAVE_DIRS = ["/sd/zx", "/saves/zx"]
SAVE_NAME = "SAVED.TAP"

# Keywords typed in full, as on the 128K / +2 / +3 editor (type "print 1", not P then 1).
# F8 on the USB keyboard or Ctrl-] w on serial switches it while running.
WORDS = False

# Debug for SAVE to the deck, with a loopback cable (headphone jack -> USB audio adapter mic
# in, instead of the deck): the input stays open while saving and decodes the save; LOAD ""
# right after loads it back. Leave False for the real deck.
MONITOR_SAVE = False


def tape_list():
    return zx_machine.find_tapes(TAPES, TAPE_DIRS)


def pick_save_path(dirs):
    """SAVE_NAME in the first of dirs whose top folder is a separate mounted filesystem (not
    just a folder on CIRCUITPY, as /sd is with no card) that Python can write (opened for
    append, which creates an empty file the first time)."""
    try:
        root = os.statvfs("/")
    except OSError:
        root = None
    for d in dirs:
        mount = "/" + d.strip("/").split("/")[0]
        try:
            if os.statvfs(mount) == root:
                continue
        except OSError:
            continue
        try:
            os.mkdir(d)
        except OSError:
            pass
        path = d.rstrip("/") + "/" + SAVE_NAME
        try:
            with open(path, "ab"):
                pass
        except OSError as e:
            print("save: can't write %s (%s)" % (path, e))
            continue
        return path
    return None


ESC_ALONE_S = 0.25


def read_keys(pending):
    """Keys typed since the last call, as a list of names / characters.

    Reads sys.stdin, which gets both the serial console and the USB keyboard on the host port
    (CircuitPython turns the keyboard's arrow keys into ANSI sequences: Up = ESC [ A, ...).
    zx_machine hasn't claimed the keyboard yet, so the console driver still owns it."""
    n = supervisor.runtime.serial_bytes_available
    buf = pending[0] + (sys.stdin.read(n) if n else "")
    if buf == "\x1b":
        if len(pending) < 2:
            pending.append(0)
        now = time.monotonic()
        if not pending[1]:
            pending[1] = now
        elif now - pending[1] >= ESC_ALONE_S:
            pending[0] = ""
            pending[1] = 0
            return ["esc"]
    elif len(pending) > 1:
        pending[1] = 0
    keys = []
    i = 0
    while i < len(buf):
        c = buf[i]
        if c != "\x1b":
            keys.append(c)
            i += 1
            continue
        # ESC [ params final  or  ESC O final
        j = i + 1
        if j >= len(buf):
            break  # incomplete: wait for more
        if buf[j] in "[O":
            j += 1
            while j < len(buf) and buf[j] in "0123456789;":
                j += 1
            if j >= len(buf):
                break
            seq = buf[i + 1 : j + 1]
            keys.append(
                {
                    "[A": "up",
                    "[B": "down",
                    "[5~": "pgup",
                    "[6~": "pgdn",
                    "[H": "home",
                    "[F": "end",
                    "[1~": "home",
                    "[4~": "end",
                    "OA": "up",
                    "OB": "down",
                }.get(seq, seq)
            )
            i = j + 1
        else:
            keys.append("esc")
            i = j
    # An incomplete sequence waits for its next bytes (a serial terminal may send them one at
    # a time). A lone Esc is the Esc key once ESC_ALONE_S has passed with nothing after it.
    pending[0] = buf[i:]
    return keys


def deck_output():
    """For the tape editor's T (copy to the cassette deck): (a callable that opens a TapeOut on
    the headphone jack, a callable that makes the NeoPixel Lights), or None for either when
    the files for it aren't there. Only the jack is needed, not the USB audio input."""
    try:
        import adafruit_tlv320  # pylint: disable=unused-import
        import zx_tape_out
    except ImportError as e:
        print("tape editor: no copy to the deck (%s)" % e)
        return None, None

    def deck():
        return zx_tape_out.TapeOut(zx_tape_out.JackOut())

    def lights():
        import zx_tape_in

        return zx_tape_in.Lights()

    return deck, lights


def choose_tape(make_choices, display, fb, edit_dir=None):
    """Show the choices make_choices() returns, a list of (label, value), in a ListSelect on
    HDMI and return the value of the one picked with the keyboard. E on a tape opens the tape
    editor (tap_editor.py); the list is made again after it, as files may have changed.
    edit_dir: the folder the editor saves read-only tapes and extracts into (None: nowhere).

    Returns (value, display): display is the FramebufferDisplay used (made here if open_hdmi
    returned none), to be passed on to zx_machine.main so it isn't wrapped twice."""
    import displayio
    import terminalio
    from adafruit_display_text.bitmap_label import Label
    from displayio_listselect import ListSelect

    if display is None and fb is not None:
        import framebufferio

        display = framebufferio.FramebufferDisplay(fb, auto_refresh=False)

    rows = 13  # list lines that fit between title and help
    choices = make_choices()
    group = menu = names = None
    current = None

    def build(select=None):
        nonlocal group, menu, names
        names = []
        for n, _ in choices:
            names.append(n if len(n) <= 48 else n[:45] + "...")
        print("Load from (Up/Down or 1-9, Enter to pick, E to edit):")
        for k, n in enumerate(names):
            print("  %d. %s" % (k + 1, n))
        group = displayio.Group()
        title = Label(
            terminalio.FONT, text="ZX Spectrum - choose a tape", color=0xFFFF00
        )
        title.anchor_point = (0.5, 0)
        title.anchored_position = (160, 4)
        group.append(title)
        menu = ListSelect(
            items=names,
            x=8,
            y=24,
            color=0xFFFFFF,
            visible_items_count=rows if len(names) > rows else None,
        )
        for k, (_, v) in enumerate(choices):
            if select is not None and v == select:
                menu.selected_index = k
        group.append(menu)
        hint = Label(
            terminalio.FONT,
            text="Up/Down: move   Enter: load   E: edit",
            color=0x00FFFF,
        )
        hint.anchor_point = (0.5, 1)
        hint.anchored_position = (160, 236)
        group.append(hint)
        if display is not None:
            display.root_group = group

    def show():
        if display is not None:
            display.refresh()

    build()
    show()

    pending = [""]
    while True:
        last = len(names) - 1
        moved = False
        for k in read_keys(pending):
            sel = menu.selected_index
            if k in ("up", "w", "k"):
                sel = sel - 1 if sel > 0 else last  # wrap top -> bottom
            elif k in ("down", "s", "j"):
                sel = sel + 1 if sel < last else 0  # wrap bottom -> top
            elif k == "pgup":
                sel -= rows
            elif k == "pgdn":
                sel += rows
            elif k == "home":
                sel = 0
            elif k == "end":
                sel = last
            elif k in ("\n", "\r", " "):
                picked = choices[menu.selected_index][1]
                print("picked:", names[menu.selected_index])
                if display is not None:
                    display.root_group = displayio.CIRCUITPYTHON_TERMINAL
                return picked, display
            elif len(k) == 1 and "1" <= k <= "9" and int(k) - 1 <= last:
                sel = int(k) - 1
            elif k in ("e", "E"):
                current = choices[menu.selected_index][1]
                if current == DECK_ITEM:
                    print("tape editor: the tape deck isn't a file")
                    continue
                import tap_editor

                print("editing:", current)
                deck, lights = deck_output()
                try:
                    current = tap_editor.edit(
                        current,
                        display,
                        read_keys,
                        save_dir=edit_dir,
                        tapes=tape_list,
                        deck=deck,
                        lights=lights,
                    )
                except (OSError, MemoryError) as e:
                    print("tape editor: %r" % (e,))
                del tap_editor
                # free its code until it's used again
                sys.modules.pop("tap_editor", None)
                gc.collect()
                choices = make_choices()
                if not choices:
                    return None, display
                build(select=current)
                show()
                break
            sel = max(0, min(last, sel))
            if sel != menu.selected_index:
                menu.selected_index = sel
                moved = True
        if moved:
            show()
        time.sleep(0.02)


save = pick_save_path(SAVE_DIRS)
print(
    "SAVE goes to %s" % (save if save else "nowhere (no SD card, CPSAVES not writable)")
)

DECK_ITEM = "deck"  # the menu value of the tape deck entry


def menu_label(path):
    name = path.rsplit("/", 1)[-1]
    if save and path.lower() == save.lower():
        return "%s (your saves, %s)" % (name, zx_machine.storage_name(path))
    return name


def has_blocks(path):
    try:
        return os.stat(path)[6] > 0
    except OSError:
        return False


def make_choices():
    # the save file is listed once it holds something
    ch = [
        (menu_label(p), p)
        for p in tape_list()
        if not (save and p.lower() == save.lower()) or has_blocks(p)
    ]
    if tape_in is not None:
        ch.append(("Tape deck (cassette, USB audio in)", DECK_ITEM))
    return ch


choices = make_choices()
pick = choices[0][1] if choices else None
if len(choices) > 1:
    pick, display = choose_tape(
        make_choices, display, fb, edit_dir=save.rsplit("/", 1)[0] if save else None
    )
    gc.collect()

if pick == DECK_ITEM:
    # mirror_rows=0 turns off the web workflow display mirror: its screen copies (~10 ms each)
    # starve the USB audio stream.
    zx_machine.main(
        tape=None,
        save_path=save,
        fb=fb,
        display=display,
        audio=audio,
        live_tape=tape_in,
        mirror_rows=0,
        tapes=tape_list,
        words=WORDS,
        monitor_save=MONITOR_SAVE,
    )
else:
    if tape_in is not None:
        tape_in.close()  # frees its USB buffers
    gc.collect()
    zx_machine.main(
        tape=pick,
        save_path=save,
        fb=fb,
        display=display,
        audio=audio,
        tapes=tape_list,
        words=WORDS,
    )
