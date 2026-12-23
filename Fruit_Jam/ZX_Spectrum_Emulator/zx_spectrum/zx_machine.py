# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel, attribute-defined-outside-init, too-many-lines
# pylint: disable=too-many-branches, too-many-locals, too-many-statements
# pylint: disable=too-many-return-statements, too-many-public-methods, too-many-nested-blocks
# pylint: disable=redefined-outer-name, reimported, unsubscriptable-object
# pylint: disable=unpacking-non-sequence, protected-access
"""
ZX Spectrum 48K on the z80 native module (z80.armv7emsp.mpy).

The natmod does the heavy parts in C: the CPU, the ULA ports (keyboard matrix, EAR, border /
beeper log, Kempston), the 50 Hz frame loop with its interrupt (z80.zx_run), and drawing the
256x192 screen plus border into a framebuffer (z80.zx_render). This file wires it to:
  - a display: a raw picodvi 320x240 16-bit (RGB565) framebuffer that zx_render writes every
    frame. DisplayMirror also wraps it in a FramebufferDisplay so the web workflow display
    mirror (/cp/display/, VNC) can show it (main(mirror_rows=0) turns that off);
  - keyboards: a USB HID keyboard read raw through usb.core (real key down/up, so games
    work), and "typed" input from the serial console / stdin / a script, where each
    character becomes a timed press of the right Spectrum keys (good for typing BASIC);
  - tapes: .TAP files. LOAD / SAVE go through ROM traps (LD-BYTES 0556h / SA-BYTES 04C2h),
    so loading is instant and needs no audio. SAVE appends to one save file (main(save_path):
    SAVED.TAP on the SD card or on CPSAVES, see code.py) and inserts it as the tape,
    so LOAD / VERIFY see a save at once; the save tape starts again from its first block when
    a LOAD runs off its end. The tape can be swapped while running (next tape / saves tape
    keys below); a short notice in the bottom border says what's inserted or saved;
  - sound: the beeper (port FE bits 4/3, logged per frame with T-states) becomes 960
    samples per frame in C (z80.zx_audio) and plays over HDMI through picodvi's AudioOut
    (supervisor.runtime.audio, or picodvi.AudioOut(fb)); see BeeperAudio;
  - a real cassette (main(live_tape=True)): a USB audio input decoded in C
    (zx_tape_in.py) feeds the same LD-BYTES trap. While the ROM waits for a
    block that hasn't come off the tape yet, the CPU is held at the trap and the border
    flashes (red/cyan = pilot, blue/yellow = data); BREAK gives up.
    SAVE can then also go to the cassette (zx_tape_out.py, headphone jack -> the
    recorder's MIC in): a trap at SA-CONTRL asks "1 = SAVED.TAP, 2 = tape deck" before the
    ROM's "Start tape, then press any key."; for the deck each SA-BYTES block is played in
    real time with the CPU held (border stripes, "Saving ... 34% 0:21 left" in the bottom
    border, NeoPixels filling red), then "Press STOP on the deck".

On the board: import zx_machine; zx_machine.main()  (see code.py)

Serial / stdin keys: characters are typed on the Spectrum keyboard. Letters are lower case
(K mode turns them into keywords: j = LOAD, p = PRINT ...), upper case adds CAPS SHIFT,
punctuation uses SYMBOL SHIFT (" = SYM+P etc.), Enter = ENTER, Backspace = DELETE, arrows
(ESC [ A-D) = CAPS+5-8, Tab = EXTEND MODE, Ctrl-C = BREAK, Ctrl+Up / Ctrl+Down (ESC [ 1;5A /
1;5B, if the terminal sends them) = command history, Home / End (ESC [ H / F, ESC O H / F,
ESC [ 1~ 7~ / 4~ 8~) = cursor to the start / end of the line being edited.

Ctrl-] is the host escape: q quit, s stats, d dump the screen as text, l type LOAD "" Enter,
t rewind the tape, n next tape, v saves tape (SAVED.TAP), r reset, m mute / unmute,
k USB key trace (first press: start; next: print + restart), h / j command history back /
forward, w keywords typed in full on / off.

Keywords typed in full (main(words=True), Ctrl-] w, F8): as on the 128K / +2 / +3 editor, the
cursor stays L, so letters are letters: type "print at 1,2;x" or "GO TO 10" letter by letter.
On ENTER the line is turned into tokens (tokenize()) before the ROM's syntax check. Spelled
keywords must not touch a name ("total" has no TO); strings and REM text are left alone.
The one-key keywords still work through EXTEND (Tab) and SYMBOL SHIFT.

Command history: each direct command (a line without a line number that ran) is kept, last
HISTORY_MAX of them. Back puts the previous one in the edit line, ready to change or ENTER;
forward goes the other way, and past the newest gives back the line you were typing.
Ctrl-] + a capital letter = SYMBOL SHIFT + that key, for the keywords that have no ASCII
character (Ctrl-] F = TO, G = THEN, D = STEP, A = STOP, S = NOT, Q = <=, W = <>, E = >=,
Y = AND, U = OR, I = AT). Ctrl-] + a digit = CAPS SHIFT + that digit (1 = EDIT: the line at
the > pointer into the edit line, 2 = CAPS LOCK, 3 = TRUE VIDEO, 4 = INV VIDEO, 9 = GRAPHICS).

USB keyboard: Shift = CAPS SHIFT, Ctrl / Alt = SYMBOL SHIFT, PC punctuation keys type their
symbol, arrows = CAPS+5-8 and Kempston, Backspace = DELETE, Esc = BREAK, Tab = EXTEND,
F1 stats, F2 LOAD "", F3 rewind tape, F4 mute / unmute, F5 dump screen text, F6 next tape,
F7 saves tape (SAVED.TAP), F8 keywords typed in full on / off, F10 quit, F12 reset,
Ctrl+Up / Ctrl+Down command history (Alt stays SYMBOL SHIFT with the arrows), Home / End
cursor to the start / end of the edit line (or INPUT line).
"""
import array
import gc
import os
import sys
import time

import z80

FRAME_T = 69888  # 48K: 224 T x 312 lines
FRAME_MS = 20
LD_BYTES = 0x0556  # ROM tape routines (trapped)
SA_BYTES = 0x04C2
SA_LD_RET = 0x053F  # common exit: border restore, EI, BREAK check, RET
LD_END = 0x0605  # end of the ROM loader (LD-BYTES .. LD-EDGE-1)
FONT = 0x3D00  # ROM character set, chars 20h-7Fh
ESC = 0x1D  # Ctrl-]
DECK = "<deck>"  # tape list entry for the live cassette input
WRAP_GAP_FRAMES = 25  # LD-BYTES calls further apart than this belong to a new LOAD
NOTICE_FRAMES = 150  # how long a notice stays in the bottom border (3 s)

# SAVE to the cassette deck (Spectrum.enable_deck_save; zx_tape_out.py). SA-CONTRL is
# where SAVE prints "Start tape, then press any key." and then calls SA-BYTES for the header and
# the data: trapped there, the machine asks where the save goes before that message.
SA_CONTRL = 0x0970
REPORT_D = 0x0552  # RST 8 / DEFB 0Ch in SA/LD-RET: "D BREAK - CONT repeats"
SAVE_GAP_FRAMES = (
    150  # SA-BYTES within 3 s of the last saved block: same SAVE, same place
)
SAVED_NOTICE_FRAMES = 3000  # "press STOP on the deck" stays up to 60 s (or until a key)
TRAP_SA_CONTRL = 6  # natmod trap slot
# Automatic GC is off while the deck output is open. The jack's audio DMA is refilled by a
# background task; any C call that runs longer than one DMA buffer (8192 bytes = 85 ms) runs it
# dry and the tape output pauses, which corrupts a block ("R Tape loading error" on LOAD).
# gc.collect() can take that long, so it runs before the output starts, after it closes, and in
# between only when a block has just finished (a pause in the silence is harmless) if the next
# block might not fit. gc.mem_free() also walks the heap, so it runs only then too; during a
# block, free memory is estimated from the allocation rate measured so far.
GC_LOW = 512 * 1024  # bytes free to keep, on top of what the next block needs
# Estimated free memory below GC_CRITICAL mid-block: collect anyway (a pause if it takes
# longer than the DMA buffer).
GC_CRITICAL = 128 * 1024
GC_RATE_GUESS = 128 * 1024  # bytes/s allocated, until measured
GC_CHECK_FRAMES = 25
MONITOR_WAV = "/sd/zx/monitor_save.wav"  # debug monitor_save: the input, recorded

# Command history (Spectrum.history_*): direct commands are recorded at MAIN-3, which the ROM
# reaches only for a typed line that passed its syntax check, and recalled by rewriting E_LINE.
MAIN_3 = 0x12CF  # LD HL,(E_LINE) after LINE-SCAN found no error
ED_ERROR = 0x107F  # EDITOR puts this at (ERR_SP) while it edits a line
HISTORY_MAX = 20  # commands kept (oldest dropped)
# system variables
S_FLAGS, S_TV_FLAG, S_ERR_SP, S_MODE = 0x5C3B, 0x5C3C, 0x5C3D, 0x5C41
S_E_LINE, S_K_CUR, S_CH_ADD, S_X_PTR = 0x5C59, 0x5C5B, 0x5C5D, 0x5C5F
S_WORKSP, S_STKBOT, S_STKEND, S_FLAGX = 0x5C61, 0x5C63, 0x5C65, 0x5C71

# Keywords typed in full (Spectrum.set_words, like the 128K / +2 / +3 editor): the cursor is held
# in L mode, so letters are letters, and the line is turned into tokens on ENTER before the
# ROM's syntax check (tokenize()).
OUT_C_1 = 0x18F3  # OUT-CURS picks K or L from FLAGS bit 2 (LD HL,FLAGS)
MAIN_2_SCAN = (
    0x12B4  # MAIN-2: CALL LINE-SCAN, right after CALL EDITOR returned on ENTER
)
MAIN_4_K = 0x138E  # after a report: RES 3,(FLAGS) (K mode for the first key); JP MAIN-2
TKN_TABLE = (
    0x0095  # ROM keyword table: "?" then RND .. COPY (A5h-FFh), bit 7 = last char
)
TOKEN_REM = 0xEA


def rom_keywords(rom):
    """{keyword without spaces, upper case: token} from the ROM's TKN-TABLE, e.g. "GOTO": 0xEC,
    "OPEN#": 0xD3, "<=": 0xC7. None if the table isn't the 48K one."""
    words = {}
    a, code = TKN_TABLE, 0xA4  # the first entry ("?") is not a token
    w = bytearray()
    while code <= 0xFF and a < len(rom):
        c = rom[a]
        a += 1
        w.append(c & 0x7F)
        if c & 0x80:
            if code >= 0xA5:
                words[bytes(w).decode().replace(" ", "")] = code
            code += 1
            w = bytearray()
    if words.get("COPY") != 0xFF or words.get("RND") != 0xA5:
        return None
    return words


def _is_letter(c):
    return 0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A


def tokenize(line, words):
    """Turn keywords spelled out in a BASIC line (bytes) into tokens, as the 128K editor does:
    'print at 1,2;"hi"' -> PRINT AT 1,2;"hi" (two tokens). A keyword is a whole run of letters,
    any case (plus a trailing $ for INKEY$ etc.), not part of a name (a run of letters and digits
    that starts with a letter: "total" has no TO, "1TO" does). GO TO / GO SUB / DEF FN may have
    spaces inside or none, OPEN # / CLOSE # take the #. <= >= <> become their tokens. Strings and
    everything after REM stay as typed; tokens already in the line are kept. Spaces next to a
    keyword are dropped (the ROM prints its own), so the line lists as if typed with 48K keys.
    Colour controls (10h-17h + parameters) and hidden numbers (0Eh + 5 bytes) are copied.
    """
    out = []  # list: MicroPython's bytearray has no pop()
    i, n = 0, len(line)
    quote = False
    name = False  # the last byte out continues a name (letters / digits)
    while i < n:
        c = line[i]
        if quote:
            out.append(c)
            quote = c != 0x22
            i += 1
            continue
        code = None
        k = i + 1
        if c >= 0xA5:
            code = c
        elif (
            c in (0x3C, 0x3E)
            and i + 1 < n
            and line[i + 1] in (0x3D, 0x3E)
            and not (c == 0x3E and line[i + 1] == 0x3E)
        ):
            code = words.get(chr(c) + chr(line[i + 1]))  # <= >= <>
            k = i + 2
        elif _is_letter(c) and not name:
            j = i
            while j < n and _is_letter(line[j]):
                j += 1
            w = bytes(line[i:j]).decode().upper()
            k = j
            if j < n and line[j] == 0x24 and w + "$" in words:
                code, k = words[w + "$"], j + 1
            elif w in ("GO", "DEF", "OPEN", "CLOSE"):
                m = j
                while m < n and line[m] == 0x20:
                    m += 1
                if w in ("OPEN", "CLOSE"):
                    if m < n and line[m] == 0x23:
                        code, k = words.get(w + "#"), m + 1
                else:
                    e = m
                    while e < n and _is_letter(line[e]):
                        e += 1
                    code = words.get(w + bytes(line[m:e]).decode().upper())
                    if code is not None:
                        k = e
            else:
                code = words.get(w)
            if code is None:
                out += line[i:j]
                name = True
                i = j
                continue
        if code is not None:
            while out and out[-1] == 0x20:
                out.pop()
            out.append(code)
            while k < n and line[k] == 0x20:
                k += 1
            name = False
            i = k
            if code == TOKEN_REM:
                out += line[i:]
                break
            continue
        if c == 0x0E:  # hidden number: 0Eh + 5 bytes
            out += line[i : i + 6]
            i += 6
            name = False
            continue
        if 0x10 <= c <= 0x17:  # INK .. OVER: 1 parameter; AT, TAB: 2
            p = 3 if c >= 0x16 else 2
            out += line[i : i + p]
            i += p
            name = False
            continue
        out.append(c)
        if c == 0x22:
            quote = True
        name = _is_letter(c) or (name and 0x30 <= c <= 0x39)
        i += 1
    return bytes(out)


# Keyboard matrix: name -> (half-row, bit). Half-row r is selected by A(8+r) = 0.
_ROWS = (
    "CAPS z x c v",
    "a s d f g",
    "q w e r t",
    "1 2 3 4 5",
    "0 9 8 7 6",
    "p o i u y",
    "ENTER l k j h",
    "SPACE SYM m n b",
)
KEYPOS = {}
for _r, _names in enumerate(_ROWS):
    for _b, _n in enumerate(_names.split()):
        KEYPOS[_n] = (_r, _b)

# Characters typed with SYMBOL SHIFT (48K red legends, L mode).
SYM_CHARS = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "&": "6",
    "'": "7",
    "(": "8",
    ")": "9",
    "_": "0",
    "<": "r",
    ">": "t",
    ";": "o",
    '"': "p",
    "^": "h",
    "-": "j",
    "+": "k",
    "=": "l",
    ":": "z",
    "?": "c",
    "/": "v",
    "*": "b",
    ",": "n",
    ".": "m",
}


def char_keys(ch):
    """Spectrum keys to press for one typed character (a tuple of KEYPOS names), or None."""
    if "a" <= ch <= "z" or "0" <= ch <= "9":
        return (ch,)
    if "A" <= ch <= "Z":
        return ("CAPS", ch.lower())
    if ch == " ":
        return ("SPACE",)
    if ch in "\r\n":
        return ("ENTER",)
    if ch in "\x08\x7f":
        return ("CAPS", "0")  # DELETE
    if ch == "\t":
        return ("CAPS", "SYM")  # EXTEND MODE
    if ch == "\x03":
        return ("CAPS", "SPACE")  # BREAK
    if ch == "\xa3":
        return ("SYM", "x")  # pound sign
    k = SYM_CHARS.get(ch)
    if k:
        return ("SYM", k)
    return None


ARROWS = {
    "A": ("CAPS", "7"),
    "B": ("CAPS", "6"),
    "C": ("CAPS", "8"),
    "D": ("CAPS", "5"),
}


def keys_to_rows(names, rows=None):
    """AND the given keys into an 8-byte matrix (0 bits = pressed)."""
    if rows is None:
        rows = bytearray(b"\x1f" * 8)
    for n in names:
        r, b = KEYPOS[n]
        rows[r] &= ~(1 << b)
    return rows


def _now_ms():
    return time.monotonic_ns() // 1000000


_BAND_PATTERNS = {}


def _band_patterns(deep):
    """The 8 pixels of each of the 256 glyph-row bytes, bright white on black (notices)."""
    pats = _BAND_PATTERNS.get(deep)
    if pats is None:
        ink = 0xFFFF if deep else 0xFF
        pats = [
            array.array(
                "H" if deep else "B",
                [ink if bits & (0x80 >> b) else 0 for b in range(8)],
            )
            for bits in range(256)
        ]
        _BAND_PATTERNS[deep] = pats
    return pats


def _mem_free():
    try:
        return gc.mem_free()
    except AttributeError:  # CPython
        return 1 << 30


# ------------------------------------------------------------------ typed input


class Typer:
    """Turns a queue of typed characters into key presses over frames.

    The ROM scans the keyboard once per frame (50 Hz). A key must be seen pressed in a scan to
    register, and the ROM only counts the same key again after it has been released for 5
    scans (KSTATE countdown), so repeated keys get a longer gap.
    The ROM also holds only one decoded key (LAST-K) until the editor takes it, and the editor
    can be busy for many frames (re-listing after ENTER, scrolling). ready() (if given) says
    whether the previous key was consumed: we wait for it, up to MAX_WAIT frames, before the
    next press, so fast typing doesn't drop keys. Games that don't use the ROM editor just see
    the MAX_WAIT delay at worst.
    """

    PRESS = 2  # frames held
    GAP = 2  # frames released before a different key
    SAME_GAP = 6  # frames released before the same key again
    MAX_WAIT = 50  # frames to wait for ready()

    # Queue entries are key-name tuples, or (HIST, step): an editor step done in Python by
    # action(step) in its turn (in order with the keys around it): -1 / +1 command history,
    # HOME / END cursor to the start / end of the line. action returns False while the editor
    # can't take it yet (retried up to MAX_WAIT frames, then dropped).
    # A tuple ending in SOLO is pressed alone: set_keys leaves the USB keyboard out of those
    # frames (the history redraw key, while Ctrl is still held for Ctrl+Up).
    HIST = "hist"
    SOLO = "solo"
    HOME = "home"
    END = "end"

    def __init__(self, ready=None, action=None):
        self.queue = []  # list of key-name tuples
        self.cur = None
        self.solo = False  # cur is a SOLO press
        self.left = 0
        self.phase = 0  # 0 idle, 1 pressing, 2 releasing
        self.ready = ready
        self.action = action
        self.wait = 0
        self.pending = ""  # incomplete escape sequence from the last type() call
        self.last = None  # main key of the last press
        self.since = 0  # frames released since then

    def type(self, text):
        text = self.pending + text
        self.pending = ""
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "\x1b":
                if i + 1 == len(text):
                    self.pending = text[i:]  # ESC: wait for what follows
                    return
                if text[i + 1] == "[":
                    # CSI: ESC [ parameters (digits ;) final letter
                    j = i + 2
                    while j < len(text) and ("0" <= text[j] <= "9" or text[j] == ";"):
                        j += 1
                    if j == len(text):
                        self.pending = text[i:]  # wait for the rest
                        return
                    params, final = text[i + 2 : j], text[j]
                    if params == "" and final in ARROWS:
                        self.queue.append(ARROWS[final])
                    elif params == "1;5" and final in "AB":  # Ctrl+Up / Ctrl+Down
                        self.queue.append((self.HIST, -1 if final == "A" else 1))
                    elif final in "HF" and (
                        params in ("", "1") or params.startswith("1;")
                    ):
                        # Home / End (xterm; "1;5H" etc. with modifiers)
                        self.queue.append(
                            (self.HIST, self.HOME if final == "H" else self.END)
                        )
                    elif final == "~" and params.split(";")[0] in ("1", "7", "4", "8"):
                        # Home / End (vt220: 1~ 4~, rxvt: 7~ 8~)
                        home = params.split(";")[0] in ("1", "7")
                        self.queue.append((self.HIST, self.HOME if home else self.END))
                    i = j + 1  # other sequences: ignored
                    continue
                if text[i + 1] == "O":
                    # SS3: ESC O letter (application cursor mode: arrows, Home, End)
                    if i + 2 == len(text):
                        self.pending = text[i:]
                        return
                    final = text[i + 2]
                    if final in ARROWS:
                        self.queue.append(ARROWS[final])
                    elif final in "HF":
                        self.queue.append(
                            (self.HIST, self.HOME if final == "H" else self.END)
                        )
                    i += 3
                    continue
            k = char_keys(ch)
            if k:
                self.queue.append(k)
            i += 1

    def busy(self):
        return self.phase != 0 or bool(self.queue)

    def frame(self):
        """Advance one frame; returns the key names to hold during the next frame."""
        if self.phase == 1:
            self.left -= 1
            if self.left > 0:
                return self.cur
            self.phase = 2
            self.left = self.GAP
            self.last = _main_key(self.cur)
            self.since = 0
            self.cur = None
            self.solo = False
        if self.phase == 2:
            self.left -= 1
            if self.left > 0:
                self.since += 1
                return ()
            self.phase = 0
        if self.queue and self.queue[0][0] == self.HIST:
            step = self.queue.pop(0)[1]
            if (
                self.action is not None
                and not self.action(step)
                and self.wait < self.MAX_WAIT
            ):
                self.queue.insert(0, (self.HIST, step))  # not yet: try next frame
                self.wait += 1
            else:
                self.wait = 0
            self.since += 1
            return ()
        if self.queue:
            # The same key again needs SAME_GAP - 1 released frames, counted from its release
            # (not decided at release time: over serial the next char often comes later).
            if _main_key(self.queue[0]) == self.last and self.since < self.SAME_GAP - 1:
                self.since += 1
                return ()
            if (
                self.ready is not None
                and not self.ready()
                and self.wait < self.MAX_WAIT
            ):
                self.wait += 1
                self.since += 1
                return ()
            self.wait = 0
            self.cur = self.queue.pop(0)
            self.solo = self.cur[-1] == self.SOLO
            if self.solo:
                self.cur = self.cur[:-1]
            self.phase = 1
            self.left = self.PRESS
            return self.cur
        self.since += 1
        return ()


def _main_key(keys):
    for k in keys:
        if k not in ("CAPS", "SYM"):
            return k
    return keys[-1]


# ------------------------------------------------------------------ USB HID keyboard (board)

# HID usage -> Spectrum keys. Letters 04-1D, digits 1E-27 (1..9, 0).
_HID = {}
for _i in range(26):
    _HID[0x04 + _i] = (chr(ord("a") + _i),)
for _i, _c in enumerate("1234567890"):
    _HID[0x1E + _i] = (_c,)
_HID.update(
    {
        0x28: ("ENTER",),
        0x58: ("ENTER",),
        0x2C: ("SPACE",),
        0x2A: ("CAPS", "0"),
        0x29: ("CAPS", "SPACE"),
        0x2B: ("CAPS", "SYM"),
        0x4F: ("CAPS", "8"),
        0x50: ("CAPS", "5"),
        0x51: ("CAPS", "6"),
        0x52: ("CAPS", "7"),
    }
)
# PC punctuation keys: (unshifted, shifted) Spectrum symbol keys. Shift is not passed as CAPS.
_HID_PUNCT = {
    0x2D: (("SYM", "j"), ("SYM", "0")),  # - _
    0x2E: (("SYM", "l"), ("SYM", "k")),  # = +
    0x33: (("SYM", "o"), ("SYM", "z")),  # ; :
    0x34: (("SYM", "7"), ("SYM", "p")),  # ' "
    0x36: (("SYM", "n"), ("SYM", "r")),  # , <
    0x37: (("SYM", "m"), ("SYM", "t")),  # . >
    0x38: (("SYM", "v"), ("SYM", "c")),  # / ?
    0x55: (("SYM", "b"), ("SYM", "b")),  # keypad *
    0x56: (("SYM", "j"), ("SYM", "j")),  # keypad -
    0x57: (("SYM", "k"), ("SYM", "k")),  # keypad +
    0x54: (("SYM", "v"), ("SYM", "v")),  # keypad /
}
_KEMPSTON = {0x4F: 0x01, 0x50: 0x02, 0x51: 0x04, 0x52: 0x08}  # right left down up
HID_F1, HID_F2, HID_F3, HID_F4, HID_F5, HID_F10, HID_F12 = (
    0x3A,
    0x3B,
    0x3C,
    0x3D,
    0x3E,
    0x43,
    0x45,
)
HID_F6, HID_F7, HID_F8 = 0x3F, 0x40, 0x41
# Ctrl+Up / Ctrl+Down (not HID usages: fkeys only)
HID_HIST_BACK, HID_HIST_FWD = 0x152, 0x151
_HID_HIST = {0x52: HID_HIST_BACK, 0x51: HID_HIST_FWD}
HID_HOME, HID_END = 0x4A, 0x4D  # go to fkeys too (editor cursor, any modifiers)
_HID_CTRL = 0x11  # left / right Ctrl in the modifier byte


class HidKeyboard:
    """A USB keyboard on the Fruit Jam's host port, read raw through usb.core.

    CircuitPython's own console keyboard driver is detached from the interface while we run,
    and re-attached by close(), so the REPL gets the keyboard back.
    Handles boot keyboards (8-byte reports) and report-protocol composite keyboards such as a
    CircuitPython usb_hid device (report ID + 8 bytes).
    """

    # Every new key-down is an event shown to the ROM for at least PRESS frames, in order, so a
    # quick tap isn't lost when its press and release reports arrive within one frame (reports
    # are only read between frames). The same Spectrum key twice in a row gets SAME_GAP frames
    # released in between (the ROM ignores a key until it's been up ~5 scans: p then " is
    # P then SYM+P). After its event a key that is still held stays down (games, auto-repeat).
    PRESS = 2  # same frame counting as Typer
    GAP = 2
    SAME_GAP = 6
    MAX_EVENTS = 32

    def __init__(self, dev, iface, ep, report_id):
        import array

        self.dev, self.iface, self.ep, self.report_id = dev, iface, ep, report_id
        self.vidpid = (dev.idVendor, dev.idProduct)
        self.alive = True  # False after a read error (unplugged): see KeyboardWatch
        self.buf = array.array("B", [0] * 64)
        self.kempston = 0
        self.down = ()  # HID usages currently held
        self.mods = 0
        self.fkeys = []  # newly pressed function keys, for the machine
        self.n_reports = 0
        self.events = []  # queued (usage, key names) presses
        self.cur = None  # the event being shown
        self.left = 0  # frames left to show it
        self.last = None  # the previous event
        self.released = 99  # frames since it was released
        self.trace = None  # list: (frame, "r"/"e", data) for Ctrl-] k (debugging)
        self.nframe = 0
        self.dma = None  # see use_dma_buffer()
        self.n_recovered = 0  # reports read() dropped that we found in the buffer
        self.errors = 0  # consecutive read errors

    def use_dma_buffer(self, mv, esize):
        """Read reports into mv (a memoryview of >= 64 bytes in SRAM, with esize-byte
        elements), saving its contents before each read and restoring them after.

        Why: when usb.core's read() times out just as a report arrives, it returns 0 and the
        report is lost, and the frame loop's reads are short (whatever is left of the 20 ms
        frame). With an SRAM buffer, PIO-USB writes the report straight into it, so a marker
        byte shows that it arrived anyway. The picodvi framebuffer is SRAM we own: its last
        32 pixels (bottom-right border) hold the report while a read is pending."""
        import array

        self.dma = mv
        self.esize = esize
        self.saved = memoryview(array.array("H" if esize == 2 else "B", [0] * len(mv)))
        # marker: report-ID keyboards never send ID 0; boot keyboards send 0 in byte 1
        self.mark_i, self.mark_v = (0, 0) if self.report_id else (1, 0xEE)

    def _dma_get(self, i):
        if self.esize == 1:
            return self.dma[i]
        v = self.dma[i >> 1]
        return (v >> 8) if i & 1 else (v & 0xFF)

    def _dma_set(self, i, b):
        if self.esize == 1:
            self.dma[i] = b
        else:
            v = self.dma[i >> 1]
            self.dma[i >> 1] = ((v & 0xFF) | (b << 8)) if i & 1 else ((v & 0xFF00) | b)

    @classmethod
    def find(cls, log=print):
        try:
            import usb.core
            import adafruit_usb_host_descriptors as uhd
        except ImportError:
            return None
        for dev in usb.core.find(find_all=True):
            # descriptor reads can fail on odd devices
            try:
                found = _find_kbd_interface(dev, uhd)
            except Exception as e:  # pylint: disable=broad-except
                log("usb %04x:%04x: %s" % (dev.idVendor, dev.idProduct, e))
                continue
            if found is None:
                continue
            iface, ep, rid = found
            try:
                if dev.is_kernel_driver_active(iface):
                    dev.detach_kernel_driver(iface)
                dev.set_configuration()
                dev = _resync_endpoint(dev, ep)
            except Exception as e:  # pylint: disable=broad-except
                log("usb keyboard setup failed: %s" % e)
                continue
            if dev is None:
                log("usb keyboard vanished during setup")
                continue
            log(
                "USB keyboard %04x:%04x interface %d endpoint %02x report id %d"
                % (dev.idVendor, dev.idProduct, iface, ep, rid)
            )
            return cls(dev, iface, ep, rid)
        return None

    def close(self):
        try:
            self.dev.attach_kernel_driver(self.iface)
        except Exception:  # pylint: disable=broad-except
            pass

    def present(self):
        """False once the device address is gone or now holds a different device."""
        if not self.alive:
            return False
        # USBError: address no longer mounted
        try:
            return (self.dev.idVendor, self.dev.idProduct) == self.vidpid
        except Exception:  # pylint: disable=broad-except
            return False

    def release_all(self):
        self.kempston = 0
        self.down = ()
        self.mods = 0
        self.events = []
        self.cur = None
        self.released = 99

    def poll(self, timeout_ms):
        """Wait up to timeout_ms for one report; True if one was processed."""
        if not self.alive:
            return False
        d = self.dma
        if d is not None:
            self.saved[:] = d
            self._dma_set(self.mark_i, self.mark_v)
        try:
            n = self.dev.read(
                self.ep,
                self.buf if d is None else d,
                timeout=max(1, timeout_ms),
                raise_on_timeout=False,
            )
            self.errors = 0
        except Exception:  # pylint: disable=broad-except
            # USBError when unplugged etc.
            if d is not None:
                d[:] = self.saved
            # The device is gone (or another device now has its address). Stop reading;
            # KeyboardWatch drops it and looks for a keyboard again. A device that's still
            # there gets a few tries: a late completion of an abandoned read can leave the
            # endpoint busy for one call.
            self.errors += 1
            if self.errors >= 3 or not self.present():
                self.alive = False
                self.release_all()
            return False
        b = self.buf
        if d is not None:
            if not n and self._dma_get(self.mark_i) != self.mark_v:
                n = 64  # read() timed out but the report did arrive
                self.n_recovered += 1
            if n:
                for i in range(9):
                    b[i] = self._dma_get(i)
            d[:] = self.saved
        if not n:
            return False
        if self.report_id:
            if b[0] != self.report_id or n < 9:
                return True
            self._report(b[1], b[3:9])
        else:
            if n < 8 or b[1] == 0xEE:  # 0xEE: our marker, nothing was written
                return True
            self._report(b[0], b[2:8])
        return True

    def _report(self, mods, keys):
        self.n_reports += 1
        down = tuple(k for k in keys if k > 3)
        if self.trace is not None:
            keys_hex = " ".join("%02x" % k for k in down)
            self.trace.append((self.nframe, "r", "%02x %s" % (mods, keys_hex)))
            # trace is set to a list from outside (Ctrl-] k); pylint only sees None
            del self.trace[:-200]  # pylint: disable=unsupported-delete-operation
        for k in down:
            if k in self.down:
                continue
            if 0x3A <= k <= 0x45:
                self.fkeys.append(k)
                continue
            if k in _HID_HIST and mods & _HID_CTRL:
                self.fkeys.append(_HID_HIST[k])
                continue
            if k in (HID_HOME, HID_END):
                self.fkeys.append(k)
                continue
            names = _hid_key_names(k, mods)
            if names and len(self.events) < self.MAX_EVENTS:
                self.events.append((k, names))
        self.down = down
        self.mods = mods
        kemp = 0
        for k in down:
            kemp |= _KEMPSTON.get(k, 0)
        self.kempston = kemp

    def frame(self):
        """Advance one frame; returns the 8 matrix rows to use for it."""
        self.nframe += 1
        if self.cur is not None:
            self.left -= 1
            if self.left <= 0:
                self.last, self.cur, self.released = self.cur, None, 0
        if self.cur is None:
            if self.events:
                nxt = self.events[0]
                same = self.last is not None and _main_key(nxt[1]) == _main_key(
                    self.last[1]
                )
                if self.released >= (self.SAME_GAP if same else self.GAP) - 1:
                    self.cur = self.events.pop(0)
                    self.left = self.PRESS
                    if self.trace is not None:
                        self.trace.append((self.nframe, "e", " ".join(self.cur[1])))
            if self.cur is None:
                self.released += 1
        names = []
        pending = [e[0] for e in self.events]
        if self.cur is not None:
            names.extend(self.cur[1])
            pending.append(self.cur[0])
        held = False
        punct = False
        for k in self.down:
            if k in _HID_PUNCT:
                punct = True
            if k in pending:
                continue
            if k in _HID_HIST and self.mods & _HID_CTRL:
                continue  # Ctrl+Up / Down: history, not keys
            m = _hid_key_names(k, self.mods)
            if m:
                names.extend(m)
                held = True
        # Shift / Ctrl / Alt on their own (CAPS, SYM as game keys, or CAPS+SYM by hand), but
        # not while events are being shown: they carry their own modifiers, and a modifier
        # pressed for the next key would change the current one.
        if held or (self.cur is None and not self.events):
            if self.mods & 0x22 and not punct:
                names.append("CAPS")
            if self.mods & 0x55:
                names.append("SYM")
        return keys_to_rows(names)


def _hid_key_names(k, mods):
    """Spectrum keys for HID usage k with modifier byte mods, or None if unmapped."""
    shift = mods & 0x22
    p = _HID_PUNCT.get(k)
    if p:
        names = p[1] if shift else p[0]  # the symbol itself: Shift is not CAPS here
    else:
        names = _HID.get(k)
        if names is None:
            return None
        if shift:
            names = names + ("CAPS",)
    if mods & 0x55 and "SYM" not in names:  # Ctrl / Alt (left/right) = SYMBOL SHIFT
        names = names + ("SYM",)
    return names


def _resync_endpoint(dev, ep):
    """Make the host's data toggle for IN endpoint ep match the device's again.

    Neither side's toggle is known when we claim the keyboard, and when they differ the host
    throws away the first report (the first key pressed is lost). This sets both to DATA0:
    - host: close the endpoint so the next read opens it afresh at DATA0. usb.core only
      closes endpoints in Device.deinit(), and only ones that Device has used, hence the
      short read first and a new Device object (same VID:PID, bus, hub ports);
    - device: CLEAR_FEATURE(ENDPOINT_HALT) on the endpoint, which always resets its toggle
      to DATA0 (USB 2.0 spec 9.4.5), halted or not.
    Returns the new Device, configured, or None if it can't be found again."""
    import array
    import usb.core

    key = (dev.idVendor, dev.idProduct, dev.bus, dev.port_numbers)
    try:
        dev.read(ep, array.array("B", [0] * 64), timeout=1, raise_on_timeout=False)
    except Exception:  # pylint: disable=broad-except
        pass
    dev.deinit()
    for d in usb.core.find(find_all=True):
        if (d.idVendor, d.idProduct, d.bus, d.port_numbers) == key:
            d.set_configuration()
            # CLEAR_FEATURE(ENDPOINT_HALT)
            d.ctrl_transfer(0x02, 0x01, 0, ep, None, 200)
            return d
    return None


def _find_kbd_interface(dev, uhd):
    """(interface, IN endpoint, report id) of a keyboard on dev, or None."""
    cfg = uhd.get_configuration_descriptor(dev, 0)
    i = 0
    cur = None  # (iface, class, subclass, protocol)
    hid_len = 0
    while i < len(cfg):
        ln, typ = cfg[i], cfg[i + 1]
        if ln == 0:
            break
        if typ == 0x04:
            cur = (cfg[i + 2], cfg[i + 5], cfg[i + 6], cfg[i + 7])
            hid_len = 0
        elif typ == 0x21 and cur is not None and ln >= 9:
            hid_len = cfg[i + 7] | (cfg[i + 8] << 8)
        elif typ == 0x05 and cur is not None and (cfg[i + 2] & 0x80) and cur[1] == 3:
            iface, _cls, sub, proto = cur
            if sub == 1 and proto == 1:
                return iface, cfg[i + 2], 0
            if proto == 0 and hid_len:
                rid = _keyboard_report_id(
                    uhd.get_report_descriptor(dev, iface, hid_len)
                )
                if rid is not None:
                    return iface, cfg[i + 2], rid
            cur = None
        i += ln
    return None


def _keyboard_report_id(desc):
    """Report ID of the Generic Desktop / Keyboard collection in a HID report descriptor
    (0 if it has none), or None if there is no keyboard."""
    i = 0
    page = None
    kbd = False
    while i < len(desc):
        item = desc[i]
        size = (0, 1, 2, 4)[item & 3]
        tag = item & 0xFC
        val = 0
        for k in range(size):
            if i + 1 + k < len(desc):
                val |= desc[i + 1 + k] << (8 * k)
        if tag == 0x04:
            page = val
        elif tag == 0x08 and page == 1 and val == 6:
            kbd = True
        elif tag == 0x84 and kbd:
            return val
        elif tag == 0xC0 and kbd:
            return 0
        i += 1 + size
    return 0 if kbd else None


def _usb_signature():
    """(vid, pid) of every mounted USB host device. Cheap: no USB transfers."""
    try:
        import usb.core

        return tuple(
            sorted((d.idVendor, d.idProduct) for d in usb.core.find(find_all=True))
        )
    except Exception:  # pylint: disable=broad-except  # a device vanishing mid-scan
        return None


class KeyboardWatch:
    """Keeps zx.hid pointing at a working USB keyboard while the machine runs (hot-plug).

    A keyboard unplugged after start (or swapped for another one) leaves a dead usb.core
    handle. Once a second: drop the claimed keyboard if it's gone, and when none is claimed,
    look for one, but only walk descriptors when the list of devices changed.
    """

    CHECK_MS = 1000

    def __init__(self, zx, log=print, dma=None):
        self.zx, self.log = zx, log
        self.dma = dma  # (memoryview, element size) for HidKeyboard.use_dma_buffer
        self.sig = None
        self.next_ms = 0
        # Lost usb.core.Device objects stay referenced: their finaliser closes the endpoints
        # they opened *by device address*, which a newly plugged device may now be using.
        self.graveyard = []
        # busy(): True while a USB audio stream (the live tape) runs. No bus scans then: a
        # scan makes a usb.core.Device for each device, and releasing the one for the audio
        # adapter stops its stream. Hot-plug resumes when the stream stops.
        self.busy = None

    def service(self, now):
        if now < self.next_ms:
            return
        self.next_ms = now + self.CHECK_MS
        h = self.zx.hid
        if h is not None:
            if h.present():
                return
            self.log("USB keyboard %04x:%04x lost" % h.vidpid)
            h.release_all()
            self.graveyard.append(h.dev)
            self.zx.hid = None
            self.sig = None  # rescan now, even if the same model came back
        if self.busy is not None and self.busy():
            return
        sig = _usb_signature()
        if sig is None or sig == self.sig:
            return
        self.sig = sig
        self.zx.hid = HidKeyboard.find(self.log)
        if self.zx.hid is not None and self.dma is not None:
            self.zx.hid.use_dma_buffer(*self.dma)

    def close(self):
        if self.zx.hid is not None and self.zx.hid.present():
            self.zx.hid.close()


# ------------------------------------------------------------------ tape


def read_tap(path):
    """List of TAP blocks (flag + data + checksum bytes, without the length prefix)."""
    with open(path, "rb") as f:
        d = f.read()
    blocks = []
    i = 0
    while i + 2 <= len(d):
        n = d[i] | (d[i + 1] << 8)
        blocks.append(d[i + 2 : i + 2 + n])
        i += 2 + n
    return blocks


def existing(paths):
    """The paths in paths that exist."""
    found = []
    for p in paths:
        try:
            os.stat(p)
            found.append(p)
        except OSError:
            pass
    return found


def find_tapes(listed, folders):
    """The existing paths in listed, then the other .tap files in each folder (sorted, any case
    of the extension; hidden files such as macOS "._" copies are skipped; missing folders are
    fine). folders: one path or a list."""
    if isinstance(folders, str):
        folders = (folders,)
    found = existing(listed)
    seen = [p.lower() for p in found]  # FAT is case-insensitive
    for folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for n in names:
            if n.startswith(".") or not n.lower().endswith(".tap"):
                continue
            p = folder.rstrip("/") + "/" + n
            if p.lower() not in seen:
                found.append(p)
                seen.append(p.lower())
    return found


def storage_name(path):
    """Where a file is, for messages: CPSAVES (the /saves partition), SD card, or its folder."""
    p = path.lower()
    if p.startswith("/saves/"):
        return "CPSAVES"
    if p.startswith("/sd/"):
        return "SD card"
    return path.rsplit("/", 1)[0] or "/"


def tap_name(block):
    """Printable description of a TAP block."""
    if len(block) == 19 and block[0] == 0:
        kind = (
            ("Program", "Number array", "Character array", "Bytes")[block[1] & 3]
            if block[1] < 4
            else "?"
        )
        name = "".join(chr(c) if 32 <= c < 127 else "?" for c in block[2:12])
        return "header %s: %s" % (kind, name)
    return "data flag %02X, %d bytes" % (
        block[0] if block else 0,
        max(0, len(block) - 2),
    )


# ------------------------------------------------------------------ the machine


class Spectrum:
    def __init__(self, rom, fb=None, width=320, height=240, log=print):
        self.log = log
        self.mem = bytearray(65536)
        self.state = bytearray(z80.STATE_SIZE)
        self.mem[0 : len(rom)] = rom
        self.rom_len = len(rom)
        self.fb = fb
        self.width, self.height = width, height
        self.typer = Typer(ready=self._typer_ready, action=self.editor_step)
        self.hid = None
        self.mirror = None  # DisplayMirror on the board, for the web workflow mirror
        self.audio = None  # BeeperAudio on the board (HDMI sound)
        self.extra_keys = ()  # held for BREAK etc.
        self.extra_frames = 0
        self.tape = []
        self.tape_pos = 0
        self.tape_path = None  # the inserted tape: a .tap path, or DECK
        self.save_path = None  # SAVE appends here (None: saves go nowhere)
        self.save_inserts = (
            True  # a SAVE inserts the save tape, positioned at that save
        )
        self.tape_list = None  # tapes for next_tape(): a list, or a callable giving one
        self.deck = None  # the live TapeIn, put aside while a file is inserted
        self.tape_wrapped = False  # the save tape went round once in this LOAD
        self.ld_frame = -1000  # frame of the last LD-BYTES call
        self.ld_wait = None  # registers of a LOAD that ran off the end of the tape
        self.save_name = None  # name in the last saved header
        self.notice_band = None  # text drawn into the bottom border (notice())
        self.notice_left = 0
        self.live = None  # TapeIn: blocks from a real cassette
        self.tape_wait = False  # held at LD-BYTES until the live tape has a block
        self.live_quiet = 0  # frames the live tape input has heard no tape signal
        self.live_unasked = 0  # frames since LD-BYTES last asked for a block
        self.hold = None  # called each frame instead of running the CPU while set
        # (SAVE prompts, a block playing to the deck); True = hold
        self.prompt = False  # hold is a prompt waiting for keys (Typer may type)
        self.tape_out_open = (
            None  # makes a zx_tape_out.TapeOut: SAVE can go to the deck
        )
        self.tape_out = None  # the open TapeOut while saving to the deck
        self.gc_info = None  # GC bookkeeping while the deck output is open (GC_LOW)
        self.save_dest = None  # this SAVE goes to "file" / "deck" (None: not asked yet)
        self.save_last = -1000  # frame the last saved block ended
        self.deck_save = None  # progress of a save to the deck (dict)
        self.notice_until_key = (
            0  # 1: a key dismisses the notice (2: after all keys up)
        )
        self.lights = None  # zx_tape_in.Lights (NeoPixels), if any
        self.monitor_save = (
            False  # debug: keep the cassette input open during a deck save
        )
        # (loopback cable jack -> adapter: decodes the save)
        self.rows = None
        self.font = {}
        for c in range(96):
            self.font[bytes(rom[FONT + 8 * c : FONT + 8 * c + 8])] = chr(32 + c)
        # Command history needs the 48K ROM's MAIN-3 and EDITOR where we expect them.
        self.history_on = (
            rom[MAIN_3 : MAIN_3 + 6] == b"\x2a\x59\x5c\x22\x5d\x5c"
            and rom[0x0F30:0x0F33] == b"\x21\x7f\x10"
        )
        self.history = []  # recorded direct commands (bytes as in E_LINE), oldest first
        self.history_pos = 0  # entry in the edit line; len(history) = the draft
        self.history_draft = b""  # the line being typed when history was first entered
        # Keywords typed in full needs OUT-CURS, MAIN-2 and the keyword table of the 48K ROM.
        self.keywords = None
        if (
            rom[OUT_C_1 : OUT_C_1 + 3] == b"\x21\x3b\x5c"
            and rom[MAIN_2_SCAN : MAIN_2_SCAN + 3] == b"\xcd\x17\x1b"
            and rom[MAIN_4_K - 4 : MAIN_4_K + 3] == b"\xfd\xcb\x01\x9e\xc3\xac\x12"
        ):
            self.keywords = rom_keywords(rom)
        self.words = False  # keywords typed in full (set_words)
        self.reset()

    # -- setup
    def reset(self):
        s = self.state
        z80.init(s)
        z80.config(s, z80.CFG_ZX, 1)
        z80.config(s, z80.CFG_ROM_TOP, 0x4000)
        z80.config(s, z80.CFG_FRAME_LEN, FRAME_T)
        z80.config(s, z80.CFG_STOP_ON_HALT, 0)
        z80.set_trap(s, 0, LD_BYTES)
        z80.set_trap(s, 1, SA_BYTES)
        z80.set_trap(s, 2, MAIN_3 if self.history_on else -1)
        self._words_traps()
        z80.set_trap(
            s, TRAP_SA_CONTRL, SA_CONTRL if self.tape_out_open is not None else -1
        )
        self.hold = None
        self.prompt = False
        self.save_dest = None
        self.notice_left = 0
        self._close_tape_out()
        self.history_pos = len(self.history)
        self.history_draft = b""
        self.mem[0x4000:0x10000] = bytearray(0xC000)
        self.frames = 0
        self.t_emu = self.t_render = self.t_idle = 0
        self.t_misc = self.t_late = self.n_behind = 0
        self.stat_frames = 0
        self.stat_start = _now_ms()

    def _typer_ready(self):
        return self.prompt or self.rom_waiting_for_key()

    def rom_waiting_for_key(self):
        """True when the ROM editor sits idle in its key wait loop with no unread key.
        FLAGS (5C3Bh) bit 5 = a new key the editor hasn't taken yet. That alone isn't enough:
        a key pressed while the ROM is still busy (e.g. auto-listing after ENTER) can be
        taken and thrown away, so also require the frame to have ended in the editor's key wait:
        WAIT-KEY / INPUT-AD (15D4h-15EEh), or CALL-SUB / CALL-JUMP / KEY-INPUT (15F7h-1600h,
        162Ch, 10A8h-10B4h) called from it.
        CALL-SUB and CALL-JUMP are shared with printing (RST 10h -> PRINT-A-2 15F2h), so there
        WAIT-KEY's return address (15E1h, after CALL INPUT-AD) must be on the stack: otherwise
        a frame that ends while the ROM prints the auto-listing after ENTER looks idle, and the
        next key is dropped by CHAN-OPEN K (CHAN-K 1634h: RES 5,(FLAGS)) in MAIN-2.
        CHAN-OPEN itself (1601h-162Bh) is never idle.
        """
        m = self.mem
        if m[0x5C3B] & 0x20:
            return False
        pc = z80.get_reg(self.state, z80.PC)
        if 0x15D4 <= pc <= 0x15EE:
            return True
        if 0x15F7 <= pc <= 0x1600 or pc == 0x162C or 0x10A8 <= pc <= 0x10B4:
            sp = z80.get_reg(self.state, z80.SP)
            for k in range(0, 6, 2):
                a = (sp + k) & 0xFFFF
                if m[a] | (m[(a + 1) & 0xFFFF] << 8) == 0x15E1:
                    return True
        return False

    # -- keywords typed in full
    def _words_traps(self):
        on = self.words
        z80.set_trap(self.state, 3, OUT_C_1 if on else -1)
        z80.set_trap(self.state, 4, MAIN_2_SCAN if on else -1)
        z80.set_trap(self.state, 5, MAIN_4_K if on else -1)

    def set_words(self, on):
        """Keywords typed in full (True) or with the 48K's one-key keywords (False). Returns the
        new setting (False if the ROM isn't one this works with)."""
        on = bool(on) and self.keywords is not None
        self.words = on
        self._words_traps()
        self._sync_cursor()
        return on

    def _sync_cursor(self):
        """After a mode switch: the keyboard reads K or L from FLAGS bit 3, which the ROM only
        sets when it draws the cursor. Set it now for the line being edited (with keywords in
        full: always L; else as OUT-CURS would: K at a statement start), and have the editor
        redraw the line, so the cursor letter changes too (not while a report shows: ED-COPY
        would print the line next to it; that line is empty anyway). Not at INPUT."""
        m = self.mem
        if m[S_FLAGX] & 0x20 or m[S_MODE]:
            return
        if self.words or not self._k_at_cursor():
            m[S_FLAGS] |= 0x08
        else:
            m[S_FLAGS] &= ~0x08
        if not m[S_TV_FLAG] & 0x20 and self.editor_idle():
            m[S_TV_FLAG] |= 0x08  # KEY-INPUT calls ED-COPY

    def _k_at_cursor(self):
        """True if the 48K editor would show K at the cursor (OUT-LINE / OUT-CHAR 1937h):
        digits, spaces and controls leave the mode as it was; THEN and ':' outside quotes give
        K; anything else L. The line starts in K."""
        m = self.mem
        a, cur = self._word(S_E_LINE), self._word(S_K_CUR)
        k, quote = True, False
        while a < cur:
            c = m[a]
            if c == 0x0E:
                a += 6
                continue
            if 0x10 <= c <= 0x17:
                a += 3 if c >= 0x16 else 2
                continue
            a += 1
            if c < 0x21 or 0x30 <= c <= 0x39:
                continue
            k = c == 0xCB or (c == 0x3A and not quote)
            if c == 0x22:
                quote = not quote
        return k

    def toggle_words(self):
        on = self.set_words(not self.words)
        if self.keywords is None:
            msg = "Keywords in full: needs the 48K ROM"
        else:
            msg = "Keywords: typed in full" if on else "Keywords: one key (K mode)"
        self.notice(msg)

    def type_load(self):
        """Type LOAD "" and ENTER (F2 / Ctrl-] l) in the current keyword mode."""
        self.typer.type('LOAD ""\r' if self.words else 'j""\r')

    def _words_cursor(self):
        """Trap at OUT-C-1: the cursor is about to be chosen from FLAGS bit 2 (set by the text
        before it: K at the start of a statement). Set it, so it's L (or C with CAPS LOCK) and the
        keyboard (FLAGS bit 3, copied from it here) gives letters."""
        self.mem[S_FLAGS] |= 0x04

    def _words_enter(self):
        """Trap at MAIN-2's CALL LINE-SCAN: the editor returned the line on ENTER. Turn spelled
        out keywords into tokens before the syntax check sees it."""
        m = self.mem
        e = self._word(S_E_LINE)
        end = self._word(S_WORKSP) - 2
        if not e <= end < self._word(S_STKEND) or m[end] != 0x0D:
            return
        line = bytes(m[e:end])
        new = tokenize(line, self.keywords)
        if new != line:
            self.set_edit_line(new)

    # -- command history
    def _word(self, a):
        return self.mem[a] | (self.mem[a + 1] << 8)

    def _set_word(self, a, v):
        self.mem[a] = v & 0xFF
        self.mem[a + 1] = (v >> 8) & 0xFF

    def _line_at(self, a, stop):
        """The line at a up to its ENTER (0Dh), without the hidden 5-byte numbers (0Eh + 5)
        that the syntax check puts after each number. None if no ENTER before stop."""
        m = self.mem
        out = bytearray()
        while a < stop:
            c = m[a]
            if c == 0x0D:
                return bytes(out)
            if c == 0x0E:
                a += 6
                continue
            out.append(c)
            a += 1
        return None

    def _history_record(self):
        """Trap at MAIN-3: E_LINE holds a line that passed the syntax check. Keep it if it's a
        direct command (no line number) and not the same as the newest entry."""
        line = self._line_at(self._word(S_E_LINE), self._word(S_STKEND))
        if line is not None:
            body = line.lstrip(b" ")
            if body and not 0x30 <= body[0] <= 0x39:
                h = self.history
                if not h or h[-1] != line:
                    h.append(line)
                    del h[:-HISTORY_MAX]
        self.history_pos = len(self.history)
        self.history_draft = b""

    def editor_idle(self):
        """True when the ROM editor waits for a key on the command line (not INPUT, not a
        program or game) and no typed or USB key is still on its way to it."""
        m = self.mem
        if m[S_FLAGX] & 0x20 or self._word(self._word(S_ERR_SP)) != ED_ERROR:
            return False
        h = self.hid
        if h is not None and (h.cur is not None or h.events):
            return False
        return self.rom_waiting_for_key()

    def editor_step(self, step):
        """Typer action: a command history step (-1 / +1) or Typer.HOME / Typer.END."""
        if step in (Typer.HOME, Typer.END):
            return self.cursor_to_edge(step == Typer.END)
        return self.history_step(step)

    def cursor_to_edge(self, end):
        """Home / End: put the editor's cursor (K_CUR) at the start of the line being edited or
        on its ENTER (0Dh, where ED-RIGHT stops). That line is E_LINE, or WORKSP at INPUT (FLAGX
        bit 5), as SET-DE picks. The editor redraws it through TV_FLAG bit 3 (KEY-INPUT calls
        ED-COPY), which also sets the K / L cursor for the new place; no key is pressed, so E and
        G modes stay. Returns False while the editor isn't waiting for a key (Typer retries).
        """
        m = self.mem
        if self._word(self._word(S_ERR_SP)) != ED_ERROR:
            return False  # not in EDITOR (program running, game)
        h = self.hid
        if h is not None and (h.cur is not None or h.events):
            return False
        if not self.rom_waiting_for_key():
            return False
        if m[S_TV_FLAG] & 0x20:
            return True  # a report shows: the line is empty
        if m[S_FLAGX] & 0x20:
            start, stop = self._word(S_WORKSP), self._word(S_STKBOT)
        else:
            start, stop = self._word(S_E_LINE), self._word(S_WORKSP)
        a = start
        while a < stop and m[a] != 0x0D:
            a += 6 if m[a] == 0x0E else 1  # skip hidden numbers (0Eh + 5 bytes)
        if a >= stop:
            return True  # no ENTER: not a layout we know, leave it
        self._set_word(S_K_CUR, a if end else start)
        m[S_TV_FLAG] |= 0x08  # KEY-INPUT calls ED-COPY
        return True

    def history_step(self, step):
        """Put the previous (step -1) or next (+1) history entry in the edit line. Returns False
        if the editor isn't ready for it yet (Typer retries), True when done or not possible.
        """
        if not self.history_on:
            return True
        if not self.editor_idle():
            return False
        n = len(self.history)
        if n == 0:
            self.notice("History: empty")
            return True
        pos = self.history_pos
        if pos > n:
            pos = n
        new = pos + step
        if new < 0 or new > n:
            return True  # already at the oldest / at the draft
        if pos == n:
            line = self._line_at(self._word(S_E_LINE), self._word(S_WORKSP))
            self.history_draft = line or b""
        text = self.history[new] if new < n else self.history_draft
        if not self.set_edit_line(text):
            self.notice("History: no room")
            return True
        self.history_pos = new
        self.notice("History %d/%d" % (new + 1, n) if new < n else "History: new line")
        # The editor redraws on a key: CURSOR RIGHT (a no-op at the end of the line) also clears
        # a report still showing ("0 OK, 0:1"), which ED-COPY alone would print after.
        self.typer.queue.insert(0, ("CAPS", "8", Typer.SOLO))
        return True

    def set_edit_line(self, text):
        """Replace the editor's line (E_LINE .. its 0Dh 80h end) with text, cursor at its end,
        moving the workspace and calculator stack after it as the ROM's MAKE-ROOM / RECLAIM
        would. False (nothing changed) if the layout isn't as expected or memory is short.
        """
        m = self.mem
        e = self._word(S_E_LINE)
        end = self._word(S_WORKSP) - 2  # the line's 0Dh, then 80h
        stkend = self._word(S_STKEND)
        if not e <= end < stkend or m[end] != 0x0D or m[end + 1] != 0x80:
            return False
        d = len(text) - (end - e)
        if d > 0 and stkend + d + 80 > z80.get_reg(self.state, z80.SP):
            return False
        if d:
            m[end + d : stkend + d] = m[end:stkend]
            for v in (S_WORKSP, S_STKBOT, S_STKEND):
                self._set_word(v, self._word(v) + d)
            ch = self._word(S_CH_ADD)
            if ch >= end:
                self._set_word(S_CH_ADD, ch + d)
            elif ch > e:
                self._set_word(S_CH_ADD, e)
        m[e : e + len(text)] = text
        self._set_word(S_K_CUR, e + len(text))
        m[S_X_PTR + 1] = 0  # no syntax error marker
        m[S_MODE] = 0  # K / L mode (not E or G)
        return True

    def is_save_tape(self, path=None):
        p = self.tape_path if path is None else path
        return bool(p and self.save_path and p.lower() == self.save_path.lower())

    def insert_tape(self, path):
        """Insert a .tap file (read now, so a file changed since is seen again), or DECK for
        the live cassette input. The save tape may not exist yet: then it's empty."""
        if path == DECK:
            return self._use_deck()
        try:
            tape = read_tap(path)
        except OSError:
            if not self.is_save_tape(path):
                raise
            tape = []
        self.tape = tape
        self.tape_pos = 0
        self.tape_path = path
        self.tape_wrapped = False
        self.log("tape %s: %d blocks" % (path, len(self.tape)))
        self._use_file()
        self._restart_load()
        return True

    def _use_file(self):
        """LOAD reads the inserted file: put the live cassette input aside (paused)."""
        live = self.live
        if live is None:
            return
        try:
            if live.active:
                live.pause()
        except Exception as e:  # pylint: disable=broad-except
            self.log("live tape: pause failed (%r)" % (e,))
        self.deck, self.live = live, None
        if self.tape_wait:
            # the ROM is held at LD-BYTES for the deck: serve it from the file instead (or,
            # with no block left, let the ROM's own loader run on from the trap)
            self.tape_wait = False
            self._ld_bytes()

    def _use_deck(self):
        if self.live is None:
            if self.deck is None:
                return False
            self.live, self.deck = self.deck, None
            self.live.blocks = []
            self.live_quiet = self.live_unasked = 0
        self.tape = []
        self.tape_pos = 0
        self.tape_path = DECK
        self.log("tape: cassette deck (LOAD opens the input)")
        self._restart_load()
        return True

    def _restart_load(self):
        """A LOAD that ran off the end of the old tape sits in the ROM's own loader, waiting
        for tape edges that never come. After a new tape or a rewind, start it again at
        LD-BYTES with the registers it had, so it reads the new tape without a BREAK."""
        w, self.ld_wait = self.ld_wait, None
        if w is None:
            return
        s = self.state
        if not LD_BYTES <= z80.get_reg(s, z80.PC) < LD_END:
            return  # the LOAD is over (BREAK)
        for reg, v in zip((z80.A, z80.F, z80.IX, z80.DE, z80.SP), w):
            z80.set_reg(s, reg, v)
        z80.set_reg(s, z80.PC, LD_BYTES)
        self.ld_frame = -1000
        self.log("tape: LOAD restarted on the new tape")
        self._ld_bytes()  # no block: the ROM loader goes on from LD-BYTES

    def tape_choices(self):
        """What next_tape() steps through: the tape list (asked again each time, so files
        copied on since start show up), the save file, and the cassette deck if there is one.
        """
        lst = self.tape_list
        if callable(lst):
            try:
                lst = lst()
            except OSError as e:
                self.log("tape list: %s" % e)
                lst = ()
        out = []
        seen = []
        for p in list(lst or ()) + ([self.save_path] if self.save_path else []):
            if p.lower() not in seen:
                out.append(p)
                seen.append(p.lower())
        if self.live is not None or self.deck is not None:
            out.append(DECK)
        return out

    def tape_label(self):
        p = self.tape_path
        if p is None:
            return "no tape"
        if p == DECK:
            return "cassette deck"
        name = p.rsplit("/", 1)[-1]
        if self.is_save_tape():
            name += " on " + storage_name(p)
        return "%s (%d blocks)" % (name, len(self.tape))

    def next_tape(self, step=1):
        """Insert the next tape of tape_choices() (wraps round)."""
        ch = self.tape_choices()
        if not ch:
            self.notice("No tapes")
            return
        cur = self.tape_path.lower() if self.tape_path else None
        lows = [p.lower() for p in ch]
        i = lows.index(cur) if cur in lows else -1
        for _ in range(len(ch)):
            i = (i + step) % len(ch)
            try:
                if self.insert_tape(ch[i]):
                    break
            except OSError as e:
                self.log("tape %s: %s" % (ch[i], e))
        self.notice("Tape %d/%d: %s" % (i + 1, len(ch), self.tape_label()))

    def insert_saves_tape(self):
        if not self.save_path:
            self.notice("No SD card or CPSAVES: no saves")
            return
        self.insert_tape(self.save_path)
        self.notice("Saves: " + self.tape_label())

    def rewind(self):
        self.tape_pos = 0
        self.tape_wrapped = False
        if self.live is not None:
            self.live.blocks = []
        self.notice("Rewound: " + self.tape_label())
        self._restart_load()

    # -- notices: one or two lines of text in the bottom border, redrawn after each render
    def notice(self, text, frames=NOTICE_FRAMES, until_key=False, quiet=False):
        """Show text ("\\n" splits it into two lines) for `frames`. until_key: the next key
        pressed (once every key has been let go) takes it away. quiet: don't log it."""
        if not quiet:
            self.log(text.replace("\n", " / "))
        self.notice_until_key = 2 if until_key else 0
        if self.fb is None:
            return
        try:
            self.notice_band = self._text_band(text)
            self.notice_left = frames
        except (MemoryError, ValueError, TypeError) as e:
            self.log("notice: %r" % (e,))

    def _fb_depth(self):
        d = getattr(self.fb, "color_depth", 0)
        if not d:
            d = 16 if len(self.fb) >= self.width * self.height * 2 else 8
        return d

    def _notice_row(self, rows=8):
        top = (self.height - 192) // 2
        bottom = self.height - 192 - top
        return (
            top + 192 + (bottom - rows) // 2 if bottom >= rows else self.height - rows
        )

    def _text_band(self, text):
        """8 rows x width pixels (18 for two lines): text in the ROM font, bright white on
        black, each line centred."""
        w = self.width
        deep = self._fb_depth() == 16
        pats = _band_patterns(deep)
        lines = text.split("\n")[:2]
        band = array.array(
            "H" if deep else "B", bytes((2 if deep else 1) * w * (10 * len(lines) - 2))
        )
        mv = memoryview(band)
        m = self.mem
        for k, line in enumerate(lines):
            line = line[: w // 8]
            x0 = (w - 8 * len(line)) // 2 + 10 * k * w
            for i, ch in enumerate(line):
                c = ord(ch)
                if c < 32 or c > 127:
                    c = 63
                g = FONT + 8 * (c - 32)
                base = x0 + 8 * i
                for r in range(8):
                    bits = m[g + r]
                    if bits:
                        # a whole glyph row (8 pixels) at once
                        mv[base : base + 8] = pats[bits]
                    base += w
        if deep and isinstance(self.fb, (bytearray, bytes)):
            band = bytes(band)  # a bytearray framebuffer (little-endian RGB565)
        return band

    def draw_notice(self):
        if self.notice_left <= 0 or self.fb is None:
            return
        self.notice_left -= 1
        band = self.notice_band
        rows = len(band) // self.width
        if isinstance(band, bytes):
            rows //= 2
        off = self._notice_row(rows) * self.width
        if isinstance(band, bytes):
            off *= 2
        mv = memoryview(self.fb)
        mv[off : off + len(band)] = band
        if self.notice_left == 0:
            self.notice_band = None

    # -- tape traps
    def _ld_bytes(self):
        self.ld_wait = None
        if self.live is not None:
            self.live_unasked = 0
            if not self.live.blocks:
                self.tape_wait = True  # hold the CPU here until the tape has a block
                return True
            blk, _ = self.live.blocks.pop(0)
            self._ld_block(blk, "live tape")
            return True
        if self.frames - self.ld_frame > WRAP_GAP_FRAMES:
            self.tape_wrapped = False  # a new LOAD
        self.ld_frame = self.frames
        if self.tape_pos >= len(self.tape):
            # The save tape goes back to its start once per LOAD, so LOAD "name" finds any
            # save wherever the tape is. Other tapes stop at the end like a cassette.
            if not (self.tape and self.is_save_tape() and not self.tape_wrapped):
                s = self.state  # no tape: let the ROM wait for edges (BREAK to stop)
                self.ld_wait = tuple(
                    z80.get_reg(s, r) for r in (z80.A, z80.F, z80.IX, z80.DE, z80.SP)
                )
                return False
            self.tape_wrapped = True
            self.tape_pos = 0
            self.log("tape: end of the save tape, back to its start")
        blk = self.tape[self.tape_pos]
        self.tape_pos += 1
        self._ld_block(blk, "block %d" % (self.tape_pos - 1))
        return True

    def _ld_block(self, blk, what):
        s, m = self.state, self.mem
        a = z80.get_reg(s, z80.A)
        load = z80.get_reg(s, z80.F) & 1
        ix = z80.get_reg(s, z80.IX)
        de = z80.get_reg(s, z80.DE)
        ok = False
        if blk and blk[0] == a:
            data = blk[1:-1]
            n = min(de, len(data))
            x = 0
            for c in blk:
                x ^= c
            if load:
                for k in range(n):
                    addr = (ix + k) & 0xFFFF
                    if addr >= 0x4000:
                        m[addr] = data[k]
                ok = n == de and x == 0
            else:
                ok = (
                    n == de
                    and x == 0
                    and all(m[(ix + k) & 0xFFFF] == data[k] for k in range(n))
                )
            ix = (ix + n) & 0xFFFF
            de -= n
        self.log(
            "tape: %s (%s) %s" % (what, tap_name(blk), "ok" if ok else "FAILED/skipped")
        )
        z80.set_reg(s, z80.IX, ix)
        z80.set_reg(s, z80.DE, de)
        self._tape_return(ok)

    def _live_wait_frame(self):
        """One frame while held at LD-BYTES for the live tape. Returns True while still
        waiting (the CPU doesn't run this frame)."""
        if self.live.blocks:
            self.tape_wait = False
            blk, _ = self.live.blocks.pop(0)
            self._ld_block(blk, "live tape")
            return False
        r = self.rows
        if r is not None and (r[0] & 1) == 0 and (r[7] & 1) == 0:
            # BREAK (CAPS + SPACE): let the ROM run its own loader, which sees BREAK
            self.tape_wait = False
            self.log("tape: BREAK while waiting for the live tape")
            return False
        st = self.live.state()
        f = self.frames
        if st == "data":
            c = 1 if f & 1 else 6  # blue / yellow
        elif st in ("pilot", "sync"):
            c = 2 if f & 2 else 5  # red / cyan
        else:
            c = (self.mem[0x5C48] >> 3) & 7
        z80.set_reg(self.state, z80.FE, c)
        return True

    def _tape_return(self, ok):
        """Leave a trapped LD-BYTES / SA-BYTES the way SA/LD-RET (053Fh) does: border back to
        BORDCR, EI, carry = success, RET. Its BREAK check is skipped: with an instant load the
        key that started SAVE (often SPACE) is still held and would read as BREAK."""
        s, m = self.state, self.mem
        z80.set_reg(s, z80.FE, (m[0x5C48] >> 3) & 7)
        f = z80.get_reg(s, z80.F)
        z80.set_reg(s, z80.F, (f | 1) if ok else (f & 0xFE))
        z80.set_reg(s, z80.IFF1, 1)
        z80.set_reg(s, z80.IFF2, 1)
        sp = z80.get_reg(s, z80.SP)
        z80.set_reg(s, z80.PC, m[sp] | (m[(sp + 1) & 0xFFFF] << 8))
        z80.set_reg(s, z80.SP, (sp + 2) & 0xFFFF)

    def _sa_block(self):
        """The block SA-BYTES was asked to save: flag (A) + DE bytes at IX + checksum."""
        s, m = self.state, self.mem
        ix = z80.get_reg(s, z80.IX)
        de = z80.get_reg(s, z80.DE)
        blk = bytearray([z80.get_reg(s, z80.A)])
        for k in range(de):
            blk.append(m[(ix + k) & 0xFFFF])
        x = 0
        for c in blk:
            x ^= c
        blk.append(x)
        return blk

    def _sa_done(self):
        """SA-BYTES finished: IX past the data, DE 0, back to the caller with carry set."""
        s = self.state
        z80.set_reg(
            s, z80.IX, (z80.get_reg(s, z80.IX) + z80.get_reg(s, z80.DE)) & 0xFFFF
        )
        z80.set_reg(s, z80.DE, 0)
        self._tape_return(True)
        self.save_last = self.frames

    # -- SAVE to the cassette deck
    def enable_deck_save(self, open_out):
        """open_out() makes a zx_tape_out.TapeOut (the headphone jack, raises if it can't).
        SAVE then asks: the save file or the deck (while the deck is the tape, or set aside).
        """
        self.tape_out_open = open_out
        z80.set_trap(
            self.state, TRAP_SA_CONTRL, SA_CONTRL if open_out is not None else -1
        )

    def deck_save_possible(self):
        return self.tape_out_open is not None and (
            self.live is not None or self.deck is not None
        )

    def _key(self, name):
        r, b = KEYPOS[name]
        rows = self.rows
        return rows is not None and not (rows[r] >> b) & 1

    def _no_keys(self):
        rows = self.rows
        return rows is None or all((v & 0x1F) == 0x1F for v in rows)

    def _breaking(self):
        return self._key("CAPS") and self._key("SPACE")

    def _rows_now(self):
        return bytes(self.rows) if self.rows is not None else b"\x1f" * 8

    def _new_key(self, prev, name=None):
        """A key pressed now that wasn't in `prev` (the matrix of the last frame): `name`, or
        any key if None. For prompts: a key already held when the prompt came up (the ENTER
        of SAVE "...") doesn't count, and a quick key typed right after it isn't lost.
        """
        rows = self._rows_now()
        if name is None:
            return any(~rows[i] & prev[i] & 0x1F for i in range(8))
        r, b = KEYPOS[name]
        return not (rows[r] >> b) & 1 and (prev[r] >> b) & 1

    def _new_break(self, prev):
        return self._breaking() and (
            self._new_key(prev, "CAPS") or self._new_key(prev, "SPACE")
        )

    def _sa_contrl(self):
        """SAVE is about to print "Start tape, then press any key.": ask where it goes."""
        self.save_dest = None
        if not self.deck_save_possible():
            return
        self._ask_dest(False)

    def _ask_dest(self, in_sa_bytes):
        """Hold the CPU until the save's destination is picked. in_sa_bytes: asked by a
        SA-BYTES with no SAVE before it (a program saving a block itself): the block is
        saved from here (the trap's own ROM code must not run)."""
        if not self.save_path:
            self._choose("deck", in_sa_bytes)
            return
        name = self.save_path.rsplit("/", 1)[-1]
        self.notice("SAVE to:  1 = %s   2 = tape deck\nBREAK = cancel" % name, 1 << 30)
        st = {"prev": self._rows_now()}  # the ENTER of SAVE "..." may be held

        def frame():
            prev, st["prev"] = st["prev"], self._rows_now()
            if self._new_key(prev, "1"):
                return self._choose("file", in_sa_bytes)
            if self._new_key(prev, "2"):
                return self._choose("deck", in_sa_bytes)
            if self._new_break(prev):
                return self._save_cancelled()
            return True

        self.hold = frame
        self.prompt = True

    def _save_cancelled(self, text="SAVE cancelled", **kw):
        """BREAK at a SAVE prompt or while saving: report D, as BREAK during a real save gives.
        Held until the keys are let go first: a BREAK still down would clear the report at once.
        Returns True (the caller's hold returns it: still holding)."""
        self.notice(text, **kw)
        self.prompt = False
        self.save_dest = None

        def frame():
            if not self._no_keys():
                return True
            self.hold = None
            z80.set_reg(self.state, z80.PC, REPORT_D)
            return False

        self.hold = frame
        return True

    def _choose(self, dest, in_sa_bytes):
        """The destination is picked. Returns what the hold returns (True: keep holding)."""
        self.save_dest = dest
        self.save_last = None  # no block saved yet: the choice holds until one is
        if dest == "deck":
            if not self._open_tape_out():
                if not self.save_path:
                    return self._save_cancelled()
                self.save_dest = dest = "file"
        if dest == "file":
            self.notice("Saving to " + self.save_path.rsplit("/", 1)[-1], 100)
            if in_sa_bytes:
                self.prompt = False
                self.hold = None
                self._sa_bytes()
                return False
        else:
            self.notice(
                "Press RECORD on the deck, then any key\nBREAK = cancel", 1 << 30
            )
        # From SAVE: wait for the key that picked it to be let go, so it doesn't count as the
        # ROM's "press any key", then the ROM goes on. From SA-BYTES: our own "any key".
        st = {"prev": self._rows_now()}

        def frame():
            prev, st["prev"] = st["prev"], self._rows_now()
            if not in_sa_bytes:
                if not self._no_keys():
                    return True
                self.prompt = False
                self.hold = None  # the ROM's own "press any key" from here
                return False
            if self._new_break(prev):
                self._close_tape_out()
                return self._save_cancelled()
            if self._new_key(prev):
                self.prompt = False
                self.hold = None
                self._sa_bytes()
                return self.hold is not None
            return True

        self.hold = frame
        self.prompt = True
        return True

    def _open_tape_out(self):
        if self.tape_out is not None:
            return True
        self.notice("Starting the tape output...", 1 << 30)
        t = _now_ms()
        gc.collect()
        t_gc = _now_ms() - t
        t = _now_ms()
        try:
            self.tape_out = self.tape_out_open()
            self.log(
                "tape out: open in %d ms (gc.collect before it: %d ms)"
                % (_now_ms() - t, t_gc)
            )
        except Exception as e:  # pylint: disable=broad-except
            self.log("tape out: %r" % (e,))
            self.notice("Tape deck output failed:\n%s" % (str(e) or repr(e))[:40], 250)
            self.tape_out = None
            return False
        live = self.live
        if live is not None and self.monitor_save:
            if not getattr(live, "active", True):
                live.resume()
            live.blocks = []
            try:
                # 25 s, raw, no decoding
                live.raw = array.array("h", bytes(2 * 48000 * 25))
                live.raw_n = 0
            except MemoryError:
                live.raw = None
            self.log(
                "tape out: monitoring the save on the cassette input (raw %s)"
                % ("25 s" if live.raw is not None else "off")
            )
        elif live is not None and getattr(live, "active", False):
            live.pause()  # its stream and decoding aren't needed while saving
        self._gc_pause()  # last: what's allocated above isn't the save's rate
        return True

    def _close_tape_out(self):
        out = getattr(self, "tape_out", None)
        self.tape_out = None
        self.deck_save = None
        live = getattr(self, "live", None)
        if (
            out is not None
            and live is not None
            and getattr(live, "raw", None) is not None
        ):
            raw, n = live.raw, live.raw_n
            live.raw = None
            try:
                import zx_tape_in

                ref, holes = zx_tape_in.find_holes(raw, n)
                self.log(
                    "tape out monitor: %.1f s recorded, level p-p %d, %d holes: %s"
                    % (n / 48000, ref, len(holes), holes)
                )
                # for checking on a PC: pauses in the output add time
                # to a pilot, drops in this input lose it
                import zxtape

                with open(MONITOR_WAV, "wb") as f:
                    f.write(zxtape.wav_header(n))
                    f.write(memoryview(raw)[:n])
                self.log("tape out monitor: wrote " + MONITOR_WAV)
            except Exception as e:  # pylint: disable=broad-except
                self.log("tape out monitor: %r" % (e,))
            raw = None
        if out is not None:
            self.log(out.stats())
            try:
                out.close()
            except Exception as e:  # pylint: disable=broad-except
                self.log("tape out: close %r" % (e,))
            self._gc_resume()

    # -- GC while the deck output is open (see GC_LOW)
    def _gc_pause(self):
        self.gc_was_on = gc.isenabled()
        gc.disable()
        free = _mem_free()
        now = _now_ms()
        self.gc_info = {
            "free0": free,
            "t0": now,
            "free": free,
            "t": now,
            "min": free,
            "rate": GC_RATE_GUESS,
            "forced": [],
            "auto": self.gc_was_on,
        }
        self.log("tape out: auto GC off, %d KB free" % (free // 1024))

    def _gc_estimate(self, now):
        info = self.gc_info
        return info["free"] - info["rate"] * (now - info["t"]) // 1000

    def _gc_resume(self):
        info = getattr(self, "gc_info", None)
        self.gc_info = None
        if info is None:
            return
        t = _now_ms()
        gc.collect()
        if info["auto"]:
            gc.enable()
        self.log(
            "tape out: auto GC %s; free went %d KB -> lowest %d KB; collects while "
            "saving (ms, quiet): %s; final collect %d ms"
            % (
                "on again" if info["auto"] else "stays off",
                info["free0"] // 1024,
                info["min"] // 1024,
                info["forced"],
                _now_ms() - t,
            )
        )

    def _gc_check(self, p):
        """Every GC_CHECK_FRAMES while the output is open: no heap walk, just the estimate."""
        info = self.gc_info
        if info is None:
            return
        now = _now_ms()
        if self._gc_estimate(now) >= GC_CRITICAL:
            return
        out = self.tape_out
        quiet = out.state(p) == "idle" and not out.pending and out.gen is None
        self._gc_collect(now, quiet)

    def _gc_between_blocks(self, next_s=0):
        """A block has just gone out and the next isn't queued yet (silence for at least the
        output's lead): measure free memory, and collect if the next block (next_s seconds)
        might not fit. Both stall here, harmlessly."""
        info = self.gc_info
        if info is None:
            return
        now = _now_ms()
        free = _mem_free()
        if now > info["t0"] + 1000:
            used = info["free0"] - free + sum(info.get("freed", ()))
            info["rate"] = max(used * 1000 // (now - info["t0"]), 1024)
        info["free"], info["t"] = free, now
        info["min"] = min(info["min"], free)
        need = GC_LOW + 2 * info["rate"] * next_s
        if free < need:
            self._gc_collect(
                now, True, "%d KB needed for the next %.0f s" % (need // 1024, next_s)
            )

    def _gc_collect(self, now, quiet, why=""):
        info = self.gc_info
        before = _mem_free()
        gc.collect()
        t = _now_ms()
        free = _mem_free()
        info.setdefault("freed", []).append(free - before)
        info["forced"].append((t - now, quiet))
        info["free"], info["t"] = free, _now_ms()
        self.log(
            "tape out: gc.collect %d ms (%s%s), %d KB free after"
            % (
                t - now,
                "quiet" if quiet else "MID-BLOCK: the tape may pause",
                ", " + why if why else "",
                free // 1024,
            )
        )

    def _tape_out_service(self):
        """Once a frame while the tape output is open: keep its ring written ahead, show the
        progress, and close it when the SAVE is over."""
        out = self.tape_out
        if out is None:
            return 0
        p = out.service()
        ds = self.deck_save
        if (
            self.hold is None
            and ds is not None
            and p > ds["block_end"]
            and self.save_last is not None
            and self.frames - self.save_last > SAVE_GAP_FRAMES
        ):
            # the SAVE is over (or the data block never came: BREAK after the header)
            self._close_tape_out()
            if not ds["done"]:
                self.notice(
                    "SAVE to tape ended early\nPress STOP on the deck",
                    SAVED_NOTICE_FRAMES,
                    until_key=True,
                )
            if self.save_dest == "deck":
                self.save_dest = None
            return p
        if ds is not None and not ds["done"] and self.frames % 25 == 0:
            self._deck_progress(p)
        if self.frames % GC_CHECK_FRAMES == 12:
            self._gc_check(p)
        return p

    def _deck_progress(self, p):
        ds = self.deck_save
        rate = self.tape_out.rate
        total = max(1, ds["end"] - ds["start"])
        pct = min(99, max(0, (p - ds["start"]) * 100 // total))
        left = max(0, (ds["end"] - p) // rate)
        self.notice(
            'Saving "%s" to tape  %d%%\n%d:%02d left - keep recording'
            % (ds["name"], pct, left // 60, left % 60),
            1 << 30,
            quiet=True,
        )
        if self.lights is not None:
            try:
                self.lights.progress(pct / 100)
            except Exception:  # pylint: disable=broad-except
                pass

    def _deck_block(self):
        """SA-BYTES with the deck chosen: play the block, holding the CPU until it's out."""
        out = self.tape_out
        if out is None and not self._open_tape_out():
            self.save_dest = None
            z80.set_reg(self.state, z80.PC, REPORT_D)
            return
        out = self.tape_out
        blk = bytes(self._sa_block())
        start, end = out.queue(blk)
        header = len(blk) == 19 and blk[0] == 0
        ds = self.deck_save
        rate = out.rate
        if ds is None or ds["done"]:
            ds = self.deck_save = {"start": start, "name": "block", "done": False}
        if header:
            ds["name"] = "".join(
                chr(c) if 32 <= c < 127 else "?" for c in blk[2:12]
            ).rstrip()
            # the data block follows the ROM's 1 s pause; its length is in the header
            data = end + out.hw.readahead + rate // 10 + rate + out.lead
            ds["end"] = data + out.estimate(blk[12] | (blk[13] << 8))
        else:
            ds["end"] = end
        margin = out.hw.readahead + rate // 10  # out of the DAC by then
        ds["block_end"] = end + margin
        ds["header"] = header
        self.log(
            "tape out: %s queued at %.2f s, %.1f s long"
            % (tap_name(blk), start / rate, (end - start) / rate)
        )
        self._deck_progress(out.pos())
        st = {"armed": False}

        def frame():
            if self.tape_out is None:
                self.hold = None
                return False
            p = self.tape_out.pos()
            if not st["armed"]:
                st["armed"] = not self._breaking()
            elif self._breaking():
                self._close_tape_out()
                return self._save_cancelled(
                    "SAVE to tape stopped (BREAK)\nPress STOP on the deck",
                    frames=SAVED_NOTICE_FRAMES,
                    until_key=True,
                )
            # border stripes like a real SAVE: red / cyan on the pilot, blue / yellow on data
            what = self.tape_out.state(p)
            f = self.frames
            if what == "data":
                c = 1 if f & 1 else 6
            elif what == "pilot":
                c = 2 if f & 2 else 5
            else:
                c = (self.mem[0x5C48] >> 3) & 7
            z80.set_reg(self.state, z80.FE, c)
            # later if it had to move
            ds["block_end"] = self.tape_out.end_of(blk) + margin
            if p < ds["block_end"]:
                return True
            self.hold = None
            self._sa_done()
            # silence now until the next block (queued at least the output's lead from now)
            self._gc_between_blocks(
                (ds["end"] - p) / self.tape_out.rate if ds["header"] else 0
            )
            if not ds["header"]:
                ds["done"] = True
                self.notice(
                    'Saved "%s" to tape\nPress STOP on the deck' % ds["name"],
                    SAVED_NOTICE_FRAMES,
                    until_key=True,
                )
                if self.lights is not None:
                    try:
                        self.lights.saved()
                    except Exception:  # pylint: disable=broad-except
                        pass
            return False

        self.hold = frame

    def _sa_bytes(self):
        s = self.state
        if self.deck_save_possible() or self.tape_out is not None:
            if (
                self.save_dest is not None
                and self.save_last is not None
                and self.frames - self.save_last > SAVE_GAP_FRAMES
            ):
                self.save_dest = None  # an old SAVE's choice: ask again
            if self.save_dest is None:
                self._ask_dest(True)
                return True
            if self.save_dest == "deck":
                self._deck_block()
                return True
        if not self.save_path:
            if z80.get_reg(s, z80.A) == 0:
                self.notice("No SD card or CPSAVES: not saved")
            return False  # no save file: the ROM "saves" to nowhere
        ix = z80.get_reg(s, z80.IX)
        de = z80.get_reg(s, z80.DE)
        blk = self._sa_block()
        try:
            with open(self.save_path, "ab") as f:
                f.write(bytes([len(blk) & 0xFF, len(blk) >> 8]))
                f.write(blk)
            self.log("tape: saved %s to %s" % (tap_name(bytes(blk)), self.save_path))
        except OSError as e:
            self.notice("SAVE failed: %s" % e)
        else:
            self._saved(bytes(blk))
        z80.set_reg(s, z80.IX, (ix + de) & 0xFFFF)
        z80.set_reg(s, z80.DE, 0)
        self._tape_return(True)
        self.save_last = self.frames
        return True

    def _saved(self, blk):
        """After a block went to the save file: keep the save tape in step with the file."""
        header = len(blk) == 19 and blk[0] == 0
        if self.is_save_tape():
            self.tape.append(blk)
        elif self.save_inserts:
            try:
                self.insert_tape(self.save_path)  # the file already holds blk
            except OSError as e:
                self.log("tape: can't insert the save tape: %s" % e)
                return
        else:
            return
        where = storage_name(self.save_path)
        if header:
            # positioned at this save, like rewinding to it: LOAD "" / VERIFY "" read it next
            self.tape_pos = len(self.tape) - 1
            self.tape_wrapped = False
            self.save_name = "".join(
                chr(c) if 32 <= c < 127 else "?" for c in blk[2:12]
            ).rstrip()
            self.notice('Saving "%s" to %s' % (self.save_name, where))
        elif self.save_name is not None:
            self.notice('Saved "%s" to %s' % (self.save_name, where))
            self.save_name = None
        else:
            self.notice("Saved %d bytes to %s" % (max(0, len(blk) - 2), where))

    # -- one frame
    def run_frame(self):
        """Emulate until the current frame is complete (handles traps on the way)."""
        s, m = self.state, self.mem
        if self.tape_out is not None:
            self._tape_out_service()
        if self.hold is not None and self.hold():
            self.frames += 1
            return
        if self.tape_wait and self._live_wait_frame():
            self.frames += 1
            return
        while True:
            r = z80.zx_run(s, m, FRAME_T * 2)
            if r == z80.STOP_FRAME:
                self.frames += 1
                return
            if r == z80.STOP_TRAP_PC:
                pc = z80.get_reg(s, z80.PC)
                if pc == LD_BYTES:
                    self._ld_bytes()
                    if self.tape_wait:
                        self.frames += 1  # held at the trap for the rest of the frame
                        return
                elif pc == SA_BYTES:
                    self._sa_bytes()
                    if self.hold is not None:
                        self.frames += (
                            1  # held: a prompt, or the block playing to the deck
                        )
                        return
                elif pc == SA_CONTRL:
                    self._sa_contrl()
                    if self.hold is not None:
                        self.frames += 1
                        return
                elif pc == MAIN_3:
                    self._history_record()
                elif pc == OUT_C_1:
                    self._words_cursor()
                elif pc == MAIN_4_K:
                    self.mem[S_FLAGS] |= 0x08  # the key after a report: L mode, not K
                elif pc == MAIN_2_SCAN:
                    self._words_enter()

    def set_keys(self):
        """Combine typed keys, held extras and the USB keyboard into the matrix."""
        names = self.typer.frame()
        if self.extra_frames > 0:
            self.extra_frames -= 1
            names = tuple(names) + tuple(self.extra_keys)
        rows = keys_to_rows(names)
        kemp = 0
        if self.hid is not None:
            h = self.hid.frame()
            if not self.typer.solo:
                for i in range(8):
                    rows[i] &= h[i]
                kemp = self.hid.kempston
        self.rows = rows
        if self.notice_until_key and self.notice_left:
            if self.notice_until_key == 2:
                if self._no_keys():
                    self.notice_until_key = 1
            elif not self._no_keys():
                self.notice_until_key = 0
                self.notice_left = 0
                self.notice_band = None
        z80.zx_keys(self.state, rows)
        z80.config(self.state, z80.CFG_KEMPSTON, kemp)

    def render(self):
        if self.fb is not None:
            z80.zx_render(
                self.state,
                self.mem,
                self.fb,
                self.width,
                self.height,
                (self.frames >> 4) & 1,
            )
            if self.notice_left:
                self.draw_notice()

    def press(self, names, frames=4):
        self.extra_keys = names
        self.extra_frames = frames

    # -- screen as text (Ctrl-] d / F5)
    def screen_text(self):
        """The 24 x 32 character screen decoded against the ROM font ('~' = unknown cell,
        inverse video matched too). Trailing spaces stripped."""
        m = self.mem
        lines = []
        cell = bytearray(8)
        inv = bytearray(8)
        for row in range(24):
            base = 0x4000 + ((row & 0x18) << 8) + ((row & 7) << 5)
            out = []
            for col in range(32):
                a = base + col
                for k in range(8):
                    v = m[a + (k << 8)]
                    cell[k] = v
                    inv[k] = v ^ 0xFF
                ch = self.font.get(bytes(cell))
                if ch is None:
                    ch = self.font.get(bytes(inv), "~")
                out.append(ch)
            lines.append("".join(out).rstrip())
        return "\n".join(lines)

    def stats(self):
        now = _now_ms()
        n = max(1, self.stat_frames)
        el = max(1, now - self.stat_start)
        tot = (z80.get_reg(self.state, z80.TOTAL_T_HI) << 32) | z80.get_reg(
            self.state, z80.TOTAL_T_LO
        )
        txt = (
            "%d frames in %d ms = %.1f fps; per frame: emulate %.1f ms, render %.1f ms, "
            "idle %.1f ms; total %d T"
            % (
                n,
                el,
                n * 1000 / el,
                self.t_emu / n,
                self.t_render / n,
                self.t_idle / n,
                tot,
            )
        )
        txt += "; input %.1f ms, wait ends %.1f ms late, %d frames started late" % (
            self.t_misc / n,
            self.t_late / n,
            self.n_behind,
        )
        if self.mirror is not None:
            txt += "; " + self.mirror.stats()
        if self.audio is not None:
            txt += "; " + self.audio.stats()
        if self.live is not None:
            txt += (
                "; "
                + self.live.stats()
                + (" (LD-BYTES waiting)" if self.tape_wait else "")
            )
        if self.tape_out is not None:
            txt += "; " + self.tape_out.stats()
        if self.hid is not None:
            txt += "; USB keyboard %04x:%04x reports %d (recovered %d)" % (
                self.hid.vidpid + (self.hid.n_reports, self.hid.n_recovered)
            )
        else:
            txt += "; no USB keyboard"
        self.t_emu = self.t_render = self.t_idle = 0
        self.t_misc = self.t_late = self.n_behind = 0
        self.stat_frames = 0
        self.stat_start = now
        return txt


# ------------------------------------------------------------------ board front end


def make_framebuffer(width=320, height=240, depth=8):
    """Replace the HDMI display with a raw picodvi framebuffer that zx_render writes into."""
    import board
    import picodvi
    import supervisor

    # Release any display and its resources kept from an earlier run.
    if supervisor.runtime.display:
        supervisor.runtime.display.deinit()
    # The built-in display uses the DVI pins, so release it too.
    if board.DISPLAY:
        board.DISPLAY.deinit()
    return picodvi.Framebuffer(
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


def restore_console_display(fb):
    """Give HDMI back to the CircuitPython console (320x240 16-bit, the settings.toml mode)."""
    try:
        import board
        import framebufferio
        import picodvi
        import supervisor

        fb.deinit()
        f = picodvi.Framebuffer(
            320,
            240,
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
        supervisor.runtime.display = framebufferio.FramebufferDisplay(f)
    except Exception as e:  # pylint: disable=broad-except
        print("display restore failed:", e)


def restore_display(display):
    """Give the (boot) FramebufferDisplay that showed the Spectrum back to the console."""
    try:
        import displayio

        display.root_group = displayio.CIRCUITPYTHON_TERMINAL
        display.auto_refresh = True
    except Exception as e:  # pylint: disable=broad-except
        print("display restore failed:", e)


class DisplayMirror:
    """Makes the Spectrum screen visible to the web workflow display mirror (/cp/display/ and
    VNC on CIRCUITPY_WEB_VNC_PORT).

    The mirror streams only the first displayio display, and sends only the areas a displayio
    refresh reports as written. A raw picodvi.Framebuffer has neither.

    How: the same framebuffer is wrapped in a FramebufferDisplay with auto_refresh off, whose
    root group is a 320x240 RGB565 Bitmap behind an RGB565 ColorConverter.
    zx_render still draws every frame straight into the framebuffer. Then, each
    frame, one band of `rows` rows is copied from the framebuffer into the Bitmap and
    refreshed: displayio writes the identical rows back to HDMI and marks them dirty, and the
    mirror reads them from the framebuffer. So the mirror gets the whole screen every
    height/rows frames (8 frames = 6 fps at 30 rows) at an even cost per frame (about 5 ms for
    a 30-row band), and HDMI keeps a steady 50 Hz. A whole screen in one frame would take
    about 40 ms and make HDMI stutter.

    Bands in unchanged parts are skipped: at the start of each cycle the screen memory of each
    third (2 KB pixels + 256 B attributes) is compared with the last cycle's copy, without
    allocating (memoryview == bytearray). A border color change (last FE value) and every
    `full_every`-th cycle send all bands, a FLASH phase change the thirds that have a FLASH
    attribute. Mid-frame border changes that end on the same color are caught only by the
    periodic full cycle. 16-bit framebuffers only (with 8-bit, displayio takes a slow
    per-pixel path)."""

    def __init__(self, fb, width, height, rows=30, display=None):
        import displayio
        import framebufferio

        self.width, self.height, self.rows = width, height, rows
        self.nbands = (height + rows - 1) // rows
        self.band = 0
        self.todo = [True] * self.nbands
        self.full_every = 6  # cycles between full ones (~1 s at 30 rows)
        self.cycles = 0
        self.border = self.flash = -1
        self.prev = [bytearray(0x800) for _ in range(3)] + [
            bytearray(256) for _ in range(3)
        ]
        self.primed = False
        top = (height - 192) // 2  # paper thirds in Bitmap rows
        self.third_rows = [(top + 64 * k, top + 64 * (k + 1)) for k in range(3)]
        # since the last stats line: bands sent, bands skipped, ms copying / refreshing / planning
        self.n = self.skipped = self.t_copy = self.t = self.t_plan = 0
        self.deferred = 0  # frames the main loop skipped the mirror (sound + late)
        if display is None:
            display = framebufferio.FramebufferDisplay(fb, auto_refresh=False)
        display.auto_refresh = False
        self.display = display
        self.bitmap = displayio.Bitmap(width, height, 65536)
        cc = displayio.ColorConverter(input_colorspace=displayio.Colorspace.RGB565)
        g = displayio.Group()
        g.append(displayio.TileGrid(self.bitmap, pixel_shader=cc))
        self.display.root_group = g
        # 16-bit elements: row y is [y * width:(y + 1) * width]
        self.mfb = memoryview(fb)
        self.mbmp = memoryview(self.bitmap)
        # The first refresh covers the whole new group: do it now, while both are black.
        self.mbmp[:] = self.mfb[:]
        self.display.refresh()

    @classmethod
    def create(cls, fb, width, height, rows, display=None):
        """A mirror for fb, or None (rows <= 0, not 16-bit, or no framebufferio). display: the
        FramebufferDisplay already showing fb (the boot display), else a new one is made.
        """
        if fb is None or rows <= 0:
            return None
        try:
            if getattr(fb, "color_depth", None) != 16:
                print("web display mirror: needs a 16-bit framebuffer")
                return None
            return cls(fb, width, height, rows, display)
        except (
            ImportError,
            MemoryError,
            ValueError,
            RuntimeError,
            TypeError,
            AttributeError,
        ) as e:
            print("web display mirror unavailable:", e)
            return None

    def _plan(self, zx):
        """Pick the bands to send this cycle."""
        mm = memoryview(zx.mem)
        border = z80.get_reg(zx.state, z80.FE) & 7
        flash = (zx.frames >> 4) & 1
        self.cycles += 1
        full = (
            border != self.border or self.cycles >= self.full_every or not self.primed
        )
        flashed = flash != self.flash
        self.border, self.flash = border, flash
        if full:
            self.cycles = 0
        changed = []
        prev = self.prev
        for k in range(3):
            pix = mm[0x4000 + k * 0x800 : 0x4800 + k * 0x800]
            att = mm[0x5800 + k * 256 : 0x5900 + k * 256]
            if not self.primed or pix != prev[k] or att != prev[3 + k]:
                prev[k][:] = pix
                prev[3 + k][:] = att
                changed.append(self.third_rows[k])
            elif flashed and max(att) >= 0x80:  # some cell in this third has FLASH
                changed.append(self.third_rows[k])
        self.primed = True
        rows = self.rows
        for b in range(self.nbands):
            if full:
                self.todo[b] = True
                continue
            y1, y2 = b * rows, b * rows + rows
            self.todo[b] = False
            for t1, t2 in changed:
                if y1 < t2 and t1 < y2:
                    self.todo[b] = True
                    break

    def frame(self, zx):
        """Call after zx.render() has drawn this frame into the framebuffer."""
        t0 = _now_ms()
        if self.band == 0:
            self._plan(zx)
            t1 = _now_ms()
            self.t_plan += t1 - t0
            t0 = t1
        b = self.band
        self.band = b + 1 if b + 1 < self.nbands else 0
        if not self.todo[b]:
            self.skipped += 1
            return
        w = self.width
        y1 = b * self.rows
        y2 = min(self.height, y1 + self.rows)
        self.mbmp[y1 * w : y2 * w] = self.mfb[y1 * w : y2 * w]
        t1 = _now_ms()
        self.bitmap.dirty(0, y1, w, y2)
        self.display.refresh()
        self.t_copy += t1 - t0
        self.t += _now_ms() - t1
        self.n += 1

    def stats(self):
        n = max(1, self.n)
        txt = (
            "mirror: %d bands sent, %d skipped, %d deferred, copy %.1f ms + refresh %.1f ms "
            "per band, planning %d ms"
            % (
                self.n,
                self.skipped,
                self.deferred,
                self.t_copy / n,
                self.t / n,
                self.t_plan,
            )
        )
        self.n = self.skipped = self.t_copy = self.t = self.t_plan = self.deferred = 0
        return txt

    def restore_console(self):
        """Give HDMI back to the console: the same FramebufferDisplay, showing the terminal."""
        try:
            import displayio

            self.display.root_group = displayio.CIRCUITPYTHON_TERMINAL
            self.display.auto_refresh = True
        except Exception as e:  # pylint: disable=broad-except
            print("display restore failed:", e)


class BeeperAudio:
    """Streams the beeper to an audio output (picodvi.AudioOut over HDMI on the Fruit Jam).

    The output plays a looping audiocore.RawSample over a ring of `frames` x 20 ms of 16-bit
    mono samples; nothing reports where playback is, so it's computed from the clock:
    position = (now - start) x rate. The DVI audio clock and time.monotonic_ns both come
    from the board's crystal, so they don't drift apart. Each emulated frame, zx_audio writes
    its rate/50 samples (960 at 48 kHz) at the write position, which stays `lead` frames
    ahead of playback. picodvi reads ahead of what's playing (~36 ms at 48 kHz), so the lead
    must stay above that. If the loop falls behind (a
    stall, or emulation slower than 50 fps) and the lead drops under `min_lead` frames, the
    write position jumps forward (a gap; counted in `resyncs`). The jump leaves room for the
    frames the main loop is about to run back-to-back to catch up (`behind_ms`), so the
    catch-up doesn't overrun the ring and force a second jump back over queued sound. A
    lead that is off target while everything queued is silence is re-centred (`recentres`:
    can't be heard). After each frame, the rest of the ring up to the playback position gets
    the decaying tail of the last level, so a late frame plays a fade instead of old audio.
    Latency is ~lead x 20 ms (80 ms by default).

    CPU cost: picodvi encodes the samples into DVI packets in software, in background tasks,
    whenever a sample is playing (even silence), about 7 ms of every 20 ms frame at 48 kHz.
    So after `idle_frames` silent frames (zx_audio's peak = 0) the sample is stopped; picodvi
    then sends its own pre-encoded silence for nearly nothing. The next sound restarts it,
    `lead` frames ahead."""

    def __init__(
        self,
        out,
        state,
        rate=48000,
        frames=12,
        lead=4,
        min_lead=2.25,
        volume=12000,
        idle_frames=25,
        fill_frames=2,
        clock_ns=None,
        sample_type=None,
    ):
        import array

        if clock_ns is None:
            clock_ns = time.monotonic_ns
        if sample_type is None:
            import audiocore

            def sample_type(buf, rate):
                return audiocore.RawSample(buf, channel_count=1, sample_rate=rate)

        self.out, self.state, self.rate = out, state, rate
        self.n = rate // 50  # samples per 20 ms frame
        self.size = self.n * frames
        self.lead = lead * self.n
        self.min_lead = int(min_lead * self.n)
        self.max_lead = self.size - self.n - self.n // 2
        self.idle_frames = idle_frames
        self.fill = fill_frames * self.n
        self.clock_ns = clock_ns
        self.buf = array.array("h", bytes(2 * self.size))
        self.resyncs = 0
        self.recentres = 0
        self.starts = 0
        self.last_lead = 0
        self.t_ms = 0  # time in frame() since the last stats line
        self.frames = 0
        self.sound_frames = 0  # frames played since the last stats line
        self.volume = volume
        self.muted = False
        self.quiet = 0  # silent frames in a row
        self.playing = False
        self.t0 = 0
        self.wp = 0  # absolute sample index of the next write
        z80.config(state, z80.CFG_AUDIO_VOL, volume)
        z80.zx_audio_reset(state)
        self.sample = sample_type(self.buf, rate)

    def _start(self):
        # The ring is all zeros here: before the first start, and after a stop, because
        # `idle_frames` silent frames (decay ended at exactly 0) cover more than the ring.
        self.out.play(self.sample, loop=True)
        self.t0 = self.clock_ns()
        self.playing = True
        self.starts += 1

    def frame(self, behind_ms=0):
        """Call once per emulated frame, after run_frame(). behind_ms: how late this frame
        started against the 20 ms schedule (the main loop will run that many ms of frames
        back-to-back to catch up)."""
        t = self.clock_ns()
        if not self.playing:
            # Render where a start would put this frame (`lead` frames in), to keep the filter
            # going and see from the peak whether the frame made a sound. Silent = all zeros.
            z80.zx_audio(self.state, self.buf, self.lead, self.n, 0)
            if z80.get_reg(self.state, z80.AUD_PEAK) == 0:
                self.frames += 1
                self.t_ms += (self.clock_ns() - t) / 1000000
                return
            self._start()
            self.wp = self.lead + self.n
            self.last_lead = self.lead
            self.quiet = 0
        else:
            played = (t - self.t0) * self.rate // 1000000000
            lead = self.wp - played
            if lead < self.min_lead:
                new = self.lead - behind_ms * self.rate // 1000
                if new < self.min_lead + self.n // 2:
                    new = self.min_lead + self.n // 2
                self.wp = played + new
                lead = new
                self.resyncs += 1
            elif lead > self.max_lead:
                self.wp = played + self.lead
                lead = self.lead
                self.resyncs += 1
            elif (
                abs(lead - self.lead) > self.n // 2
                and behind_ms < FRAME_MS
                and self.quiet > lead // self.n + 1
            ):
                # all that's queued is silence: move back to the target lead unheard
                self.wp = played + self.lead
                lead = self.lead
                self.recentres += 1
            self.last_lead = lead
            # After the frame, `fill_frames` of the decaying last level: what plays if the next
            # frames come late, instead of what the ring held a revolution ago. Never up to
            # the playback position (that part may already be staged).
            fill = self.size - lead - self.n - self.n // 4
            if fill > self.fill:
                fill = self.fill
            if fill < 0:
                fill = 0
            z80.zx_audio(self.state, self.buf, self.wp % self.size, self.n, fill)
            self.wp += self.n
            if z80.get_reg(self.state, z80.AUD_PEAK) == 0:
                self.quiet += 1
                if self.quiet >= self.idle_frames:
                    self.out.stop()
                    self.playing = False
            else:
                self.quiet = 0
        self.sound_frames += 1
        self.frames += 1
        self.t_ms += (self.clock_ns() - t) / 1000000

    def set_volume(self, volume):
        self.volume = volume
        z80.config(self.state, z80.CFG_AUDIO_VOL, 0 if self.muted else volume)

    def toggle_mute(self):
        self.muted = not self.muted
        z80.config(self.state, z80.CFG_AUDIO_VOL, 0 if self.muted else self.volume)
        return self.muted

    def stats(self):
        n = max(1, self.frames)
        txt = (
            "audio: %d Hz, playing %d of %d frames, lead %.1f frames, %d starts, %d resyncs, "
            "%d recentres, %.2f ms per frame"
            % (
                self.rate,
                self.sound_frames,
                self.frames,
                self.last_lead / self.n,
                self.starts,
                self.resyncs,
                self.recentres,
                self.t_ms / n,
            )
        )
        self.t_ms = 0
        self.frames = self.sound_frames = 0
        return txt

    def close(self):
        try:
            self.out.stop()
        except Exception:  # pylint: disable=broad-except
            pass
        self.playing = False


class SerialInput:
    """Raw bytes from the USB serial console (usb_cdc.console; sys.stdin would turn CR into
    LF), plus anything else arriving on sys.stdin when no USB keyboard is claimed."""

    def __init__(self):
        try:
            import usb_cdc

            self.cdc = usb_cdc.console
        except ImportError:
            self.cdc = None
        try:
            import supervisor

            self.sup = supervisor
        except ImportError:
            self.sup = None

    def read(self):
        out = b""
        c = self.cdc
        if c is not None and c.in_waiting:
            out = c.read(c.in_waiting)
        if self.sup is not None and self.sup.runtime.serial_bytes_available:
            # Other console sources (BLE, web, an unclaimed USB keyboard) come via stdin.
            s = sys.stdin.read(self.sup.runtime.serial_bytes_available)
            out += s.replace("\n", "\r").encode()
        return out


def main(
    rom_path="/zx/48.rom",
    tape=None,
    save_path=None,
    use_hid=True,
    width=320,
    height=240,
    fb=None,
    mirror_rows=30,
    live_tape=False,
    display=None,
    audio=None,
    volume=12000,
    audio_rate=48000,
    tapes=None,
    save_inserts=True,
    words=False,
    tape_out=True,
    monitor_save=False,
):
    """tape: the .tap inserted at start (None: the save tape, or the deck with live_tape).
    save_path: SAVE appends there (e.g. /saves/zx/SAVED.TAP on CPSAVES, /sd/zx/SAVED.TAP);
    None = saves go nowhere. save_inserts: a SAVE inserts the save tape (LOAD it at once).
    words: start with keywords typed in full (F8 / Ctrl-] w toggle it).
    tapes: the .tap paths F6 / Ctrl-] n step through (a list, or a callable asked on each
    press, e.g. lambda: find_tapes(...)); the save file and the deck are added to it.
    fb: a picodvi.Framebuffer (16- or 8-bit, width x height). Get it from
    zx_display.open_hdmi() at the top of code.py, before importing this module: after a hard
    reset there isn't enough SRAM to create one later.
    display: the FramebufferDisplay showing fb when it's the boot display (from open_hdmi);
    it's reused for the web mirror and given back to the console on exit.
    audio: an audio output for the beeper (supervisor.runtime.audio / picodvi.AudioOut from
    open_hdmi), None = silent. volume: peak amplitude of a full beeper swing (0-32767).
    audio_rate: 32000, 44100 or 48000 (the rates picodvi sends).
    mirror_rows: rows of the web workflow display mirror updated per frame (30 = the whole
    screen every 8 frames, 0 = off; see DisplayMirror).
    live_tape: load from a real cassette through a USB audio input (needs
    zx_tape_in.py, zxdec.py, zxtape.py, _zxtape.armv7emsp.mpy). True opens it here; better
    pass a zx_tape_in.TapeIn opened early in code.py (its SRAM, see TapeIn). While the input
    streams it paces the frame loop (blocking USBIn.record of 960 samples = one 20 ms frame);
    it streams only while loading (_live_tape_open_close).
    tape_out: with live_tape, SAVE asks whether to write the save file or the cassette deck
    (zx_tape_out.py: headphone jack -> the recorder's MIC in). The deck: press
    RECORD, then a key; the block plays in real time with the CPU held at SA-BYTES, the border
    striped as on a real SAVE and the progress in the bottom border, until "press STOP".
    monitor_save: debug, with a loopback cable (headphone jack -> USB audio adapter): the input
    stays open during a deck save and decodes it ("tape in: ... ok" on the console); LOAD ""
    right after loads the save back."""
    if fb is None:
        fb = make_framebuffer(width, height, 8)
    with open(rom_path, "rb") as f:
        rom = f.read()
    zx = Spectrum(rom, fb, width, height)
    if hasattr(z80, "buf_addr"):
        # SRAM is 0x2xxxxxxx, PSRAM 0x11xxxxxx (PSRAM shares the XIP cache with flash code)
        print(
            "memory: z80 code %x, mem %x, state %x, framebuffer %x (%d-bit)"
            % (
                z80.code_addr(),
                z80.buf_addr(zx.mem),
                z80.buf_addr(zx.state),
                z80.buf_addr(fb) if fb is not None else 0,
                getattr(fb, "color_depth", 0),
            )
        )
    zx.mirror = DisplayMirror.create(fb, width, height, mirror_rows, display)
    if zx.mirror is not None:
        print("web display mirror: %d rows per frame" % mirror_rows)
    zx.save_path = save_path
    zx.save_inserts = save_inserts
    zx.tape_list = tapes
    if tape:
        try:
            zx.insert_tape(tape)
        except OSError as e:
            print("tape %s: %s" % (tape, e))
    elif save_path and not live_tape:
        zx.insert_tape(save_path)
    if save_path:
        print(
            'SAVE "name" appends to %s (%s); F7 / Ctrl-] v inserts it, F6 / Ctrl-] n '
            "next tape" % (save_path, storage_name(save_path))
        )
    else:
        print("SAVE: no SD card or CPSAVES, saves go nowhere")
    if audio is not None:
        try:
            zx.audio = BeeperAudio(audio, zx.state, rate=audio_rate, volume=volume)
            if hasattr(z80, "buf_addr"):
                print("memory: audio ring %x" % z80.buf_addr(zx.audio.buf))
            print("sound: beeper on HDMI, %d Hz (Ctrl-] m / F4 mutes)" % audio_rate)
        except Exception as e:  # pylint: disable=broad-except
            print("sound unavailable:", e)
    lights = None
    watch = None
    if use_hid:
        dma = None
        depth = getattr(fb, "color_depth", 0)
        if depth in (8, 16):
            # the framebuffer's last 64 bytes: SRAM for usb.core reads (see use_dma_buffer)
            es = depth // 8
            mv = memoryview(fb)
            dma = (mv[len(mv) - 64 // es :], es)
        watch = KeyboardWatch(zx, dma=dma)
    if watch is not None:
        watch.service(_now_ms())  # claims a keyboard now; later ones are picked up too
    if zx.hid is None:
        print("no USB keyboard claimed yet: type on the serial console")
    if live_tape:
        # After the keyboard scan, and with its garbage collected first: see TapeIn.
        import zx_tape_in

        if live_tape is True:
            gc.collect()
            try:
                zx.live = zx_tape_in.TapeIn.open()
            except MemoryError as e:  # see TapeIn: open it early in code.py instead
                print("live tape: no SRAM for the USB audio input (%s)" % e)
        else:
            zx.live = live_tape  # opened (and paused) early by code.py: SRAM
            try:
                zx.live.resume()
            except Exception as e:  # pylint: disable=broad-except
                print("live tape: USB audio input failed (%r)" % (e,))
                zx.live = None
        if zx.live is None:
            print("live tape: no USB audio input; using the .tap file traps")
        else:
            zx.tape_path = DECK
            zx.tape = []
            print(
                'live tape: type LOAD "" (Ctrl-] l or F2), then press PLAY on the deck'
            )
            try:
                lights = zx_tape_in.Lights()
            except Exception as e:  # pylint: disable=broad-except
                print("live tape: no NeoPixels (%s)" % e)
            zx.lights = lights
            zx.monitor_save = monitor_save
            if watch is not None:
                watch.busy = lambda: zx.live is not None and zx.live.active
            if tape_out:
                _enable_tape_out(zx)
    print(
        'ZX Spectrum 48K. Ctrl-] q quit, s stats, d screen text, l LOAD "", t rewind tape, '
        "n next tape, v saves tape, r reset, h / j command history, w keywords in full on/off, "
        "A-Z = SYMBOL SHIFT + key"
    )
    if words and not zx.set_words(True):
        print("keywords in full: needs the 48K ROM")
    print("keywords: " + ("typed in full" if zx.words else "one key (K mode)"))
    zx.notice("Tape: " + zx.tape_label())
    inp = SerialInput()
    esc = False
    next_ms = _now_ms()
    try:
        while True:
            try:
                t0 = _now_ms()
                zx.set_keys()
                zx.run_frame()
                if zx.audio is not None:
                    zx.audio.frame(t0 - next_ms if t0 > next_ms else 0)
                t1 = _now_ms()
                zx.render()
                if zx.mirror is not None:
                    if zx.audio is not None and zx.audio.playing:
                        # The mirror pauses while sound plays and catches up when it's quiet.
                        # Its band copy and the web stream it feeds would starve picodvi's audio
                        # refill (only ~13 ms encoded ahead) and cause dropouts.
                        zx.mirror.deferred += 1
                    else:
                        zx.mirror.frame(zx)
                t2 = _now_ms()
                zx.t_emu += t1 - t0
                zx.t_render += t2 - t1
                zx.stat_frames += 1
                # input
                data = inp.read()
                quit_ = False
                for c in data:
                    if esc:
                        esc = False
                        quit_ = _escape(zx, chr(c)) or quit_
                    elif c == ESC:
                        esc = True
                    else:
                        zx.typer.type(chr(c))
                if watch is not None:
                    watch.service(t2)
                if zx.hid is not None and zx.hid.fkeys:
                    keys, zx.hid.fkeys = zx.hid.fkeys, []
                    for k in keys:
                        quit_ = _fkey(zx, k) or quit_
                if quit_:
                    break
                if zx.live is not None:
                    _live_tape_open_close(zx)
                if zx.live is not None and zx.live.active:
                    # live tape: the audio input paces the frames (960 samples = 20 ms)
                    t3 = _now_ms()
                    zx.t_misc += t3 - t2
                    if zx.hid is not None and zx.hid.alive:
                        zx.hid.poll(1)
                    try:
                        tq = time.monotonic_ns()
                        new = zx.live.poll(960)
                        if time.monotonic_ns() - tq < 1500000:
                            zx.n_behind += (
                                1  # audio was already buffered: behind, drain more
                            )
                            new += zx.live.poll(480)
                        if lights is not None:
                            for _blk, ok in new:
                                lights.block(ok)
                    except Exception as e:  # pylint: disable=broad-except
                        print(
                            "live tape: USB audio error %r; back to the .tap file traps"
                            % (e,)
                        )
                        zx.live.close()
                        zx.live = None
                        zx.tape_wait = False
                    if (
                        lights is not None
                        and zx.frames & 3 == 0
                        and zx.live is not None
                    ):
                        lights.update(zx.live.state())
                    now = _now_ms()
                    next_ms = now
                    zx.t_idle += now - t3
                    continue
                # pace to 50 Hz; the wait doubles as the USB keyboard read
                next_ms += FRAME_MS
                now = _now_ms()
                if next_ms < now - 100:
                    next_ms = now  # far behind: don't try to catch up
                t3 = now
                zx.t_misc += t3 - t2
                if now >= next_ms:
                    zx.n_behind += 1
                    if zx.hid is not None and zx.hid.alive:
                        zx.hid.poll(1)  # behind schedule: still read one report
                        now = _now_ms()
                while now < next_ms:
                    if zx.hid is not None and zx.hid.alive:
                        zx.hid.poll(next_ms - now)
                    else:
                        time.sleep((next_ms - now) / 1000)
                    now = _now_ms()
                zx.t_idle += now - t3
                if now > next_ms:
                    zx.t_late += now - next_ms
            except KeyboardInterrupt:
                zx.press(("CAPS", "SPACE"), 10)  # Ctrl-C = BREAK
    finally:
        zx._close_tape_out()  # a SAVE to the deck still playing
        if zx.live is None and zx.deck is not None:
            zx.live, zx.deck = zx.deck, None  # set aside for a file tape: close it too
        if zx.live is not None:
            print(zx.live.stats())
            zx.live.close()
        if watch is not None:
            watch.close()
        if zx.audio is not None:
            zx.audio.close()
        if zx.mirror is not None:
            zx.mirror.restore_console()
        elif display is not None:
            restore_display(display)
        else:
            restore_console_display(fb)
        print("ZX Spectrum stopped after %d frames" % zx.frames)


def _enable_tape_out(zx):
    """SAVE can go to the cassette deck: Fruit Jam headphone jack -> the recorder's MIC in
    (zx_tape_out.py; the DAC, I2S and its SRAM are taken only while saving)."""
    try:
        import adafruit_tlv320  # pylint: disable=unused-import
        import zx_tape_out
    except ImportError as e:
        print("tape out: unavailable (%s); SAVE goes to the save file" % e)
        return

    def open_out():
        return zx_tape_out.TapeOut(zx_tape_out.JackOut(log=zx.log), log=zx.log)

    zx.enable_deck_save(open_out)
    print(
        "tape out: SAVE asks for the save file (1) or the tape deck (2); the deck records "
        "from the headphone jack"
    )


LIVE_QUIET_FRAMES = 250  # live tape input pauses after 5 s with no tape signal ...
LIVE_QUIET_SOUND_FRAMES = (
    50  # ... 1 s if the beeper is playing (the game has started) ...
)
LIVE_UNASKED_FRAMES = 3000  # ... or 60 s without LD-BYTES asking for a block


def _live_tape_open_close(zx):
    """The live tape input streams only while a load can use it (called once per frame).

    It pauses (TapeIn.pause(): no USB isochronous stream, no decoding, frames paced by the
    timer again) when the ROM isn't waiting at LD-BYTES and the tape has been silent for
    LIVE_QUIET_FRAMES (LIVE_QUIET_SOUND_FRAMES while the beeper plays), or LD-BYTES hasn't
    asked for LIVE_UNASKED_FRAMES. It reopens when LD-BYTES waits for a block. Why:
    - a game's beeper sound (picodvi.AudioOut, ~7-9 ms per frame of CPU at 48 kHz) and the
      tape input (USB + decode, and blocking frame pacing) together don't fit in 20 ms, and
      the sound gets choppy;
    - while the stream runs, no usb.core.Device may be garbage-collected (see
      TapeIn.start()), so KeyboardWatch can't scan for a hot-plugged keyboard.
    Like a real Spectrum, a block played while nothing is LOADing is missed: once paused,
    blocks are only heard after LOAD (blocks heard while open are queued)."""
    live = zx.live
    if zx.monitor_save and zx.tape_out is not None:
        return  # debug: the input stays open while saving to the deck
    if not live.active:
        if not zx.tape_wait:
            return
        try:
            live.resume()  # gc.collect() first: no stray usb.core.Device mid-stream
        except Exception as e:  # pylint: disable=broad-except
            print(
                "live tape: can't reopen the USB audio input (%r); back to the .tap file "
                "traps" % (e,)
            )
            zx.live = None
            zx.tape_wait = False
            return
        zx.live_quiet = zx.live_unasked = 0
        print("live tape: input open (LD-BYTES is waiting)")
        return
    if zx.tape_wait:
        zx.live_quiet = zx.live_unasked = 0
        return
    zx.live_unasked += 1
    zx.live_quiet = zx.live_quiet + 1 if live.state() == "idle" else 0
    quiet = LIVE_QUIET_FRAMES
    if zx.audio is not None and zx.audio.playing:
        quiet = LIVE_QUIET_SOUND_FRAMES
    if zx.live_quiet >= quiet or zx.live_unasked >= LIVE_UNASKED_FRAMES:
        live.pause()
        print(
            "live tape: input paused (%s); the next LOAD opens it again"
            % (
                "tape silent %.0f s" % (zx.live_quiet / 50)
                if zx.live_quiet >= quiet
                else "no LOAD for %d s" % (zx.live_unasked // 50)
            )
        )


def _escape(zx, c):
    if "A" <= c <= "Z":
        zx.typer.queue.append(("SYM", c.lower()))
        return False
    if "0" <= c <= "9":
        zx.typer.queue.append(("CAPS", c))  # 1 = EDIT, 2 = CAPS LOCK, 9 = GRAPHICS ...
        return False
    if c == "q":
        return True
    if c == "s":
        print(zx.stats())
    elif c == "d":
        print("---- screen")
        print(zx.screen_text())
        print("----")
    elif c == "l":
        zx.type_load()
    elif c == "t":
        zx.rewind()
    elif c == "n":
        zx.next_tape()
    elif c == "v":
        zx.insert_saves_tape()
    elif c == "r":
        zx.reset()
        print("reset")
    elif c == "w":
        zx.toggle_words()
    elif c in "hj":
        zx.typer.queue.append((Typer.HIST, -1 if c == "h" else 1))
    elif c == "m" and zx.audio is not None:
        print("sound muted" if zx.audio.toggle_mute() else "sound on")
    elif c == "k" and zx.hid is not None:
        # USB keyboard trace: start recording, or print and clear what was recorded
        if zx.hid.trace is None:
            zx.hid.trace = []
            print("key trace on")
        else:
            for f, kind, d in zx.hid.trace:
                print("%6d %s %s" % (f, kind, d))
            print("key trace end")
            zx.hid.trace = []
    return False


def _fkey(zx, k):
    if k == HID_F10:
        return True
    if k == HID_F1:
        print(zx.stats())
    elif k == HID_F2:
        zx.type_load()
    elif k == HID_F3:
        zx.rewind()
    elif k == HID_F6:
        zx.next_tape()
    elif k == HID_F7:
        zx.insert_saves_tape()
    elif k == HID_F4 and zx.audio is not None:
        print("sound muted" if zx.audio.toggle_mute() else "sound on")
    elif k == HID_F5:
        print(zx.screen_text())
    elif k == HID_F8:
        zx.toggle_words()
    elif k == HID_F12:
        zx.reset()
    elif k in (HID_HIST_BACK, HID_HIST_FWD):
        zx.typer.queue.append((Typer.HIST, -1 if k == HID_HIST_BACK else 1))
    elif k in (HID_HOME, HID_END):
        zx.typer.queue.append((Typer.HIST, Typer.HOME if k == HID_HOME else Typer.END))
    return False
