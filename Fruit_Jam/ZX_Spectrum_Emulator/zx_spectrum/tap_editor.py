# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
Tape editor for the Fruit Jam's tape menu (code.py: E on a tape). Shows the entries of a
.TAP file (one per SAVE: header + data) and lets you view (BASIC listing, SCREEN$ picture,
hex), rename, delete, mark, reorder, extract to a new tape, add another tape's entries, undo,
save, and copy to a real cassette (T: the headphone jack -> the recorder's MIC in, played in
real time by zx_tape_out.py, as SAVE to the deck does in the emulator).

Saving writes NAME.new, then renames the old file to NAME.bak and the new one to NAME.
Tapes on CIRCUITPY are read-only to Python while USB is connected: S then asks for a name to
save under in the save folder (/sd/zx or /saves/zx, where SAVE writes).

Layout: Editor is a key-driven state machine that produces 20 rows of 53 characters with a
style each. DisplayScreen draws them with displayio.
"""
# pylint: disable=import-outside-toplevel, too-many-lines, too-many-public-methods
# pylint: disable=too-many-branches, too-many-locals, too-many-statements
# pylint: disable=too-many-return-statements, global-statement
import time

import tapfile

COLS = 53
ROWS = 20
LIST_TOP = 2
LIST_ROWS = 15  # rows 2..16
MSG_ROW = 17
UNDO_MAX = 40

# style: (foreground, background)
STYLES = {
    "norm": (0xFFFFFF, 0x000000),
    "dim": (0x9A9A9A, 0x000000),
    "title": (0x000000, 0x00C8C8),
    "cur": (0x000000, 0xFFFFFF),
    "mark": (0xFFFF00, 0x000000),
    "curmark": (0x000000, 0xFFFF00),
    "grab": (0xFFFFFF, 0xC00000),
    "bad": (0xFF6A6A, 0x000000),
    "msg": (0x7CFF7C, 0x000000),
    "err": (0xFF6A6A, 0x000000),
    "help": (0x00FFFF, 0x000000),
    "prompt": (0xFFFFFF, 0x0000B0),
}

HELP_LIST = (
    "Enter view  Space mark  r rename  d delete  m move",
    "x extract  + add tape  u undo  s save  q back  ? help",
)
HELP_GRAB = (
    "Moving: Up/Down/PgUp/PgDn/Home/End move the entry",
    "Enter, m or Esc: put it down",
)
HELP_VIEW = (
    "Up/Down/PgUp/PgDn scroll   Left/Right: prev/next",
    "q, Esc or Enter: back to the list",
)
HELP_PROMPT = ("Type, Backspace to correct", "Enter: OK   Esc: cancel")
HELP_LIST_DECK = (
    "Enter view  Space mark  r rename  d delete  m move",
    "x extract  + add  t deck  u undo  s save  q back  ?",
)
HELP_PICK = ("Up/Down choose   Enter: add its entries to the end", "Esc: cancel")
HELP_COPY = ("Copying to the cassette deck: keep it recording", "Esc: stop")

HELP_TEXT = """Each SAVE adds a header and a data block to the end
of the tape: one entry here. Saving the same name
again adds another copy. LOAD "name" loads the first
copy on the tape (marked "1st"), so after a restart
the oldest version is the one that loads.

Keys in the list:
 Up/Down PgUp/PgDn Home/End  move the cursor
 Enter or v   view: BASIC listing, picture, hex
 Space        mark / unmark (and step down)
 a            mark all / none
 o            mark the older copies of each name
 r            rename (10 characters at most)
 d or Del     delete the marked entries (or this one)
 m            pick up the entry, move it, Enter
 Shift+Up/Dn  move the entry one place
 x            extract marked (or this) to a new tape
 +            add another tape's entries at the end
 t            copy marked (or all) to cassette deck
 u / U        undo / redo
 s            save (the old file stays as NAME.bak)
 q or Esc     back to the tape menu
 Ctrl-P       print this screen on the serial port

Keep only the newest copy of each program:
 o (mark older copies), then d.
Keep an old version: rename it, e.g. heart_v1.
Read-only tapes (on CIRCUITPY): s saves a copy in
the save folder under a name you choose.""".split("\n")


def clip(s, n=COLS):
    return s[:n] if len(s) > n else s + " " * (n - len(s))


def basename(p):
    return p.rsplit("/", 1)[-1]


def dirname(p):
    d = p.rsplit("/", 1)[0]
    return d or "/"


def where(path):
    p = path.lower()
    if p.startswith("/saves/"):
        return "CPSAVES"
    if p.startswith("/sd/"):
        return "SD card"
    return dirname(path)


# ---------------------------------------------------------------- SCREEN$ pixels

_M4 = None


def screen_pixels(scr, out=None):
    """6912 bytes of Spectrum screen -> 256*192 palette indexes (0-15: colour + 8 if BRIGHT).
    FLASH is ignored. Works on four pixels at a time as a small int (no floats or big ints)
    and writes them with struct.pack_into: a bytearray slice assignment copies the rest of the
    buffer each time, which makes a screen take many seconds."""
    import struct

    pack = struct.pack_into
    global _M4
    if _M4 is None:
        _M4 = [0] * 16
        for n in range(16):
            v = 0
            for j in range(4):
                if n & (8 >> j):
                    v |= 1 << (8 * (3 - j))
            _M4[n] = v
    m4 = _M4
    full = 0x01010101
    if out is None:
        out = bytearray(256 * 192)
    o = 0
    for y in range(192):
        base = ((y & 0xC0) << 5) | ((y & 7) << 8) | ((y & 0x38) << 2)
        arow = 6144 + (y >> 3) * 32
        for xb in range(32):
            b = scr[base + xb]
            a = scr[arow + xb]
            br = 8 if a & 0x40 else 0
            ink = (a & 7) | br
            paper = ((a >> 3) & 7) | br
            hi = m4[b >> 4]
            lo = m4[b & 15]
            pack(
                ">II",
                out,
                o,
                hi * ink + (full ^ hi) * paper,
                lo * ink + (full ^ lo) * paper,
            )
            o += 8
    return out


def spectrum_rgb(i):
    lvl = 0xFF if i & 8 else 0xD7
    c = i & 7
    return (
        ((lvl if c & 2 else 0) << 16)
        | ((lvl if c & 4 else 0) << 8)
        | (lvl if c & 1 else 0)
    )


class Editor:
    def __init__(
        self,
        path,
        save_dir=None,
        tapes=None,
        screen=None,
        log=print,
        deck=None,
        lights=None,
    ):
        self.path = path
        self.deck = deck  # callable: a zx_tape_out.TapeOut on the headphone jack
        self.lights = lights  # callable: zx_tape_in.Lights (NeoPixels), or None
        self.copy = None  # the copy to the deck in progress (dict, see copy_start)
        self.save_dir = save_dir.rstrip("/") if save_dir else None
        self.tapes = tapes  # callable: tape paths for "+"
        self.screen = screen
        self.log = log
        self.entries, warns = tapfile.load(path)
        self.ro = not tapfile.writable(path)
        self.cur = 0
        self.top = 0
        self.marks = set()  # Entry objects (identity)
        self.undo_stack = []
        self.redo_stack = []
        self.dirty = False
        self.mode = "list"
        self.grab = False
        self.msg = ("Warning: " + "; ".join(warns)) if warns else ""
        self.msg_style = "err" if warns else "msg"
        self.prompt = None  # [label, text, maxlen, on_ok]
        self.confirm = None  # [text, {key: fn}]
        self.view = None  # dict, see _open_view
        self.pick = None  # [paths, cur, top]
        self.done = False
        self.log(
            "tape editor: %s, %d entries%s"
            % (path, len(self.entries), " (read-only)" if self.ro else "")
        )

    # -- undo
    def _push(self):
        self.undo_stack.append((list(self.entries), self.cur, self.dirty))
        if len(self.undo_stack) > UNDO_MAX:
            self.undo_stack.pop(0)
        self.redo_stack = []

    def _changed(self):
        self.dirty = True

    def undo(self):
        if not self.undo_stack:
            self.say("Nothing to undo")
            return
        self.redo_stack.append((list(self.entries), self.cur, self.dirty))
        self.entries, self.cur, self.dirty = self.undo_stack.pop()
        self.say("Undone")

    def redo(self):
        if not self.redo_stack:
            self.say("Nothing to redo")
            return
        self.undo_stack.append((list(self.entries), self.cur, self.dirty))
        self.entries, self.cur, self.dirty = self.redo_stack.pop()
        self.say("Redone")

    def say(self, text, style="msg"):
        self.msg = text
        self.msg_style = style
        if text:
            self.log("tape editor: " + text)

    # -- selection helpers
    def targets(self):
        """Marked entries in tape order, else the one under the cursor."""
        m = [e for e in self.entries if e in self.marks]
        if m:
            return m
        return self.entries[self.cur : self.cur + 1]

    def _clamp(self):
        n = len(self.entries)
        self.cur = max(0, min(self.cur, n - 1)) if n else 0
        if self.cur < self.top:
            self.top = self.cur
        elif self.cur >= self.top + LIST_ROWS:
            self.top = self.cur - LIST_ROWS + 1
        self.top = max(0, min(self.top, max(0, n - LIST_ROWS)))

    # -- keys
    def key(self, k):
        if k == "\x10":  # Ctrl-P, in any mode
            self.dump()
            return
        try:
            if self.prompt is not None:
                self._key_prompt(k)
            elif self.confirm is not None:
                self._key_confirm(k)
            elif self.mode == "view":
                self._key_view(k)
            elif self.mode == "pick":
                self._key_pick(k)
            elif self.mode == "copy":
                self._key_copy(k)
            else:
                self._key_list(k)
        except OSError as e:
            self.say("Error: %s" % (e,), "err")
        except MemoryError:
            self.say("Not enough memory for that", "err")

    def _nav(self, k, cur, n, page):
        if k == "up":
            return cur - 1
        if k == "down":
            return cur + 1
        if k == "pgup":
            return cur - page
        if k == "pgdn":
            return cur + page
        if k == "home":
            return 0
        if k == "end":
            return n - 1
        return None

    def _key_list(self, k):
        n = len(self.entries)
        if k == "\x10":
            self.dump()
            return
        if self.grab:
            new = self._nav(k, self.cur, n, LIST_ROWS)
            if new is not None:
                self._move_to(max(0, min(n - 1, new)))
            elif k in ("\n", "m", "esc", " "):
                self.grab = False
                self.say("Put down at %d" % (self.cur + 1))
            return
        new = self._nav(k, self.cur, n, LIST_ROWS)
        if new is not None:
            self.cur = new
            self._clamp()
            self.msg = ""
            return
        if k in ("q", "esc"):
            self.quit()
        elif k in ("?", "h"):
            self._open_help()
        elif not n:
            if k == "+":
                self.add_tape()
            elif k == "u":
                self.undo()
            elif k == "U":
                self.redo()
            elif k == "s":
                self.save()
            elif k == "t":
                self.say("The tape is empty: nothing to copy to the deck", "err")
            else:
                self.say("The tape is empty: + adds a tape, u undoes")
        elif k in ("\n", "v"):
            self._open_view(self.cur)
        elif k == " ":
            e = self.entries[self.cur]
            if e in self.marks:
                self.marks.discard(e)
            else:
                self.marks.add(e)
            self.cur = min(n - 1, self.cur + 1)
            self._clamp()
            self.msg = ""
        elif k == "a":
            if all(e in self.marks for e in self.entries):
                self.marks = set()
                self.say("Marks cleared")
            else:
                self.marks = set(self.entries)
                self.say("All %d marked" % n)
        elif k == "o":
            d = tapfile.dup_info(self.entries)
            self.marks = set(self.entries[i] for i, (kk, nn) in d.items() if kk < nn)
            self.say(
                "%d older copies marked (d deletes them)" % len(self.marks)
                if self.marks
                else "No name is on the tape more than once"
            )
        elif k == "r":
            self.rename()
        elif k in ("d", "[3~", "\x7f", "\x08"):
            self.delete()
        elif k == "m":
            self._push()
            self._changed()
            self.grab = True
            self.say("Moving %s" % self._label(self.entries[self.cur]))
        elif k in ("[1;2A", "[1;2B", "[1;5A", "[1;5B"):
            new = self.cur + (-1 if k.endswith("A") else 1)
            if 0 <= new < n:
                self._push()
                self._changed()
                self._move_to(new)
        elif k == "x":
            self.extract()
        elif k == "+":
            self.add_tape()
        elif k == "u":
            self.undo()
        elif k == "U":
            self.redo()
        elif k == "s":
            self.save()
        elif k == "t":
            self.copy_to_deck()

    def _label(self, e):
        return '"%s"' % e.name if e.header is not None else "the headerless block"

    def _move_to(self, new):
        if new == self.cur:
            return
        e = self.entries.pop(self.cur)
        self.entries.insert(new, e)
        self.cur = new
        self._clamp()

    # -- actions
    def rename(self):
        e = self.entries[self.cur]
        if e.header is None:
            self.say("A headerless block has no name", "err")
            return
        i = self.cur

        def ok(text):
            try:
                ne = e.renamed(text)
            except ValueError as err:
                self.say(str(err), "err")
                return False
            if ne.header == e.header:
                return True
            self._push()
            self.entries[i] = ne
            if e in self.marks:
                self.marks.discard(e)
                self.marks.add(ne)
            self._changed()
            self.say('Renamed "%s" to "%s"' % (e.name, ne.name))
            return True

        self.ask("New name: ", e.name, 10, ok)

    def delete(self):
        gone = self.targets()
        if not gone:
            return
        self._push()
        first = self.entries.index(gone[0])
        self.entries = [e for e in self.entries if e not in gone]
        for e in gone:
            self.marks.discard(e)
        self.cur = first
        self._clamp()
        self._changed()
        if len(gone) == 1:
            self.say("Deleted %s (u undoes)" % self._label(gone[0]))
        else:
            self.say("Deleted %d entries (u undoes)" % len(gone))

    def extract(self):
        if not self.save_dir:
            self.say("No SD card or CPSAVES to write to", "err")
            return
        ents = self.targets()
        named = [e for e in ents if e.header is not None]
        default = (
            tapfile.safe_filename(named[0].name if named else "headerless") + ".tap"
        )

        def ok(text):
            path = self._target_path(text)
            if path is None:
                return False
            if path.lower() == self.path.lower():
                self.say("That's this tape: use s to save it", "err")
                return False

            def write(append=False):
                if append:
                    old, _ = tapfile.load(path)
                    tapfile.write(path, old + ents)
                else:
                    tapfile.write(path, ents)
                self.say(
                    "%s %d entr%s to %s"
                    % (
                        "Added" if append else "Wrote",
                        len(ents),
                        "y" if len(ents) == 1 else "ies",
                        path,
                    )
                )

            if tapfile.exists(path):
                self.ask_confirm(
                    "%s exists: o overwrite, a add to end, Esc" % basename(path),
                    {"o": write, "a": lambda: write(True)},
                )
            else:
                write()
            return True

        what = "%d entries" % len(ents) if len(ents) > 1 else self._label(ents[0])
        self.ask("Extract %s to: " % what, default, 40, ok)

    def _target_path(self, text):
        name = text.strip()
        if not name or "/" in name:
            self.say("Give a file name (no folders)", "err")
            return None
        if not name.lower().endswith(".tap"):
            name += ".tap"
        return self.save_dir + "/" + name

    def save(self, then_quit=False):
        if self.ro:
            if not self.save_dir:
                self.say("Read-only, and no SD card or CPSAVES to save to", "err")
                return

            def ok(text):
                path = self._target_path(text)
                if path is None:
                    return False

                def write():
                    self._write(path)
                    self.path = path
                    self.ro = False
                    if then_quit:
                        self.done = True

                if tapfile.exists(path):
                    self.ask_confirm(
                        "%s exists: o overwrite (keeps .bak), Esc" % basename(path),
                        {"o": write},
                    )
                else:
                    write()
                return True

            self.ask(
                "Read-only. Save in %s as: " % where(self.save_dir + "/"),
                basename(self.path),
                40,
                ok,
            )
            return
        self._write(self.path)
        if then_quit:
            self.done = True

    def _write(self, path):
        had = tapfile.exists(path)
        n = tapfile.write(path, self.entries)
        self.dirty = False
        # every other state in the undo history now differs from the file
        self.undo_stack = [(e, c, True) for e, c, _ in self.undo_stack]
        self.redo_stack = [(e, c, True) for e, c, _ in self.redo_stack]
        old = " (old: %s.bak)" % basename(path) if had else ""
        self.say("Saved %d entries, %d bytes%s" % (len(self.entries), n, old))

    def add_tape(self):
        paths = []
        if self.tapes is not None:
            try:
                paths = [p for p in self.tapes() if p.lower() != self.path.lower()]
            except OSError as e:
                self.say("Tape list: %s" % e, "err")
                return
        if not paths:
            self.say("No other tapes to add", "err")
            return
        self.pick = [paths, 0, 0]
        self.mode = "pick"
        self.msg = ""

    def _key_pick(self, k):
        paths, cur, top = self.pick
        new = self._nav(k, cur, len(paths), LIST_ROWS)
        if new is not None:
            cur = max(0, min(len(paths) - 1, new))
            if cur < top:
                top = cur
            elif cur >= top + LIST_ROWS:
                top = cur - LIST_ROWS + 1
            self.pick = [paths, cur, top]
        elif k in ("esc", "q"):
            self.mode = "list"
            self.pick = None
            self.msg = ""
        elif k == "\n":
            p = paths[cur]
            ents, warns = tapfile.load(p)
            self._push()
            self.entries = self.entries + ents
            self.cur = len(self.entries) - len(ents) if ents else self.cur
            self._clamp()
            self._changed()
            self.mode = "list"
            self.pick = None
            self.say(
                "Added %d entries from %s%s"
                % (
                    len(ents),
                    basename(p),
                    " (" + "; ".join(warns) + ")" if warns else "",
                )
            )
        elif k == "\x10":
            self.dump()

    # -- copy to the cassette deck
    def copy_to_deck(self):
        """t: the marked entries (or the whole tape) to the deck, after RECORD and Enter."""
        if self.deck is None:
            self.say(
                "No cassette deck output (needs zx_tape_out.py and adafruit_tlv320)",
                "err",
            )
            return
        ents = [e for e in self.entries if e in self.marks]
        what = "%d marked" % len(ents) if ents else "all %d" % len(self.entries)
        if not ents:
            ents = list(self.entries)
        blocks = [b for e in ents for b in (e.header, e.data) if b is not None]
        import zx_tape_out

        t = int(zx_tape_out.copy_seconds(blocks) + 0.5)
        self.ask_confirm(
            "Copy %s to tape (%d:%02d): RECORD, then Enter" % (what, t // 60, t % 60),
            {"\n": lambda: self.copy_start(ents, blocks)},
        )

    def copy_start(self, ents, blocks):
        import gc
        import zx_tape_out

        self.say("Starting the tape output...")
        self.render()  # opening it takes about a second
        gc.collect()
        try:
            out = self.deck()
        except Exception as e:  # pylint: disable=broad-except
            self.say("Tape deck output failed: %s" % ((str(e) or repr(e))[:30],), "err")
            return
        owner = [e for e in ents for b in (e.header, e.data) if b is not None]
        job = zx_tape_out.Copy(out, blocks, log=self.log)
        lights = None
        if self.lights is not None:
            try:
                lights = self.lights()
            except Exception as e:  # pylint: disable=broad-except
                self.log("tape copy: no NeoPixels (%r)" % (e,))
        self.copy = {"job": job, "ents": ents, "owner": owner, "lights": lights, "t": 0}
        self.mode = "copy"
        self.marks = set()
        self.log(
            "tape copy: %d entries, %d blocks, %.1f s"
            % (len(ents), len(blocks), job.total_s())
        )
        self.tick()

    def tick(self):
        """Call often (every 20 ms or so). While copying to the deck: keep the output written
        ahead, move the cursor and the progress along. True when the screen changed."""
        c = self.copy
        if c is None:
            return False
        job = c["job"]
        p = job.service()
        if job.done(p):
            self.copy_end(True)
            return True
        now = time.monotonic()
        if now - c["t"] < 0.5:
            return False
        c["t"] = now
        i = min(job.current(p), len(c["owner"]) - 1)
        e = c["owner"][i]
        if e in self.entries:
            self.cur = self.entries.index(e)
            self._clamp()
        frac, left = job.progress(p)
        nm = e.name if e.header is not None else "headerless"
        self.msg = 'Copying %d/%d "%s"  %d%%  %d:%02d left' % (
            c["ents"].index(e) + 1,
            len(c["ents"]),
            nm,
            int(100 * frac),
            left // 60,
            left % 60,
        )
        self.msg_style = "msg"
        if c["lights"] is not None:
            try:
                c["lights"].progress(frac)
            except Exception:  # pylint: disable=broad-except
                pass
        return True

    def copy_end(self, finished):
        c = self.copy
        if c is None:
            return
        self.copy = None
        self.mode = "list"
        try:
            c["job"].close()
        finally:
            lights = c["lights"]
            if lights is not None:
                try:
                    if finished:
                        lights.saved()
                    lights.close()
                except Exception:  # pylint: disable=broad-except
                    pass
        n = len(c["ents"])
        if finished:
            self.say(
                "Copied %d entr%s to tape: press STOP on the deck"
                % (n, "y" if n == 1 else "ies")
            )
        else:
            self.say("Copy stopped: press STOP on the deck", "err")

    def _key_copy(self, k):
        if k in ("esc", "q"):
            self.copy_end(False)
        else:
            self.msg = "Copying to the deck: Esc stops"

    def quit(self):
        if not self.dirty:
            self.done = True
            return
        self.ask_confirm(
            "Not saved: s save, d discard, Esc stay",
            {
                "s": lambda: self.save(then_quit=True),
                "y": lambda: self.save(then_quit=True),
                "d": self._discard,
                "n": self._discard,
            },
        )

    def _discard(self):
        self.log("tape editor: changes discarded")
        self.done = True

    # -- prompt and confirm
    def ask(self, label, text, maxlen, on_ok):
        self.prompt = [label, text, maxlen, on_ok]
        self.log("tape editor: " + label + text)

    def _key_prompt(self, k):
        label, text, maxlen, on_ok = self.prompt
        if k == "esc":
            self.prompt = None
            self.say("Cancelled")
        elif k == "\n":
            self.prompt = None
            if not on_ok(text):
                self.prompt = [label, text, maxlen, on_ok]  # stay, the message says why
        elif k in ("\x08", "\x7f"):
            self.prompt[1] = text[:-1]
        elif len(k) == 1 and 32 <= ord(k) < 127:
            if len(text) < maxlen:
                self.prompt[1] = text + k
            else:
                self.say("At most %d characters" % maxlen, "err")
        elif k == "\x15":  # Ctrl-U: clear
            self.prompt[1] = ""

    def ask_confirm(self, text, actions):
        self.confirm = [text, actions]
        self.log("tape editor: " + text)

    def _key_confirm(self, k):
        _text, actions = self.confirm
        if k == "esc" or (k == "q" and "q" not in actions):
            self.confirm = None
            self.say("Cancelled")
        elif k in actions:
            self.confirm = None
            actions[k]()

    # -- view
    def _open_view(self, i):
        e = self.entries[i]
        lst = tapfile.listing(e)
        v = {"index": i, "top": 0, "picture": None, "lines": None, "hex": None}
        if lst is not None:
            lines, notes = lst
            out = []
            for num, text in lines:
                s = "%4d %s" % (num, text)
                while len(s) > COLS:
                    out.append(s[:COLS])
                    s = "     " + s[COLS:]
                out.append(s)
            out.extend("     (%s)" % n for n in notes)
            v["lines"] = out or ["(no lines)"]
            v["what"] = "%d lines" % len(lines)
        elif e.is_screen():
            v["picture"] = e.payload()
            v["what"] = "picture"
        elif e.data is None:
            v["lines"] = ["No data block after this header."]
            v["what"] = ""
        else:
            v["hex"] = e.payload()
            v["what"] = "hex"
        self.view = v
        self.mode = "view"
        self.msg = ""

    def _open_help(self):
        self.view = {
            "index": None,
            "top": 0,
            "picture": None,
            "lines": HELP_TEXT,
            "hex": None,
            "what": "",
        }
        self.mode = "view"

    def view_count(self):
        v = self.view
        if v["lines"] is not None:
            return len(v["lines"])
        if v["hex"] is not None:
            return (len(v["hex"]) + 11) // 12
        return 0

    def view_line(self, j):
        v = self.view
        if v["lines"] is not None:
            return v["lines"][j]
        d = v["hex"]
        chunk = d[j * 12 : j * 12 + 12]
        hx = " ".join("%02X" % c for c in chunk)
        asc = "".join(chr(c) if 32 <= c < 127 else "." for c in chunk)
        return "%04X %-35s %s" % (j * 12, hx, asc)

    def _key_view(self, k):
        v = self.view
        page = ROWS - 3
        n = self.view_count()
        new = self._nav(k, v["top"], n, page)
        if new is not None:
            v["top"] = max(0, min(max(0, n - page), new))
        elif k in ("q", "esc", "\n", "v"):
            self.mode = "list"
            self.view = None
        elif k in ("[C", "[D", "OC", "OD") and v["index"] is not None and self.entries:
            i = v["index"] + (1 if k.endswith("C") else -1)
            if 0 <= i < len(self.entries):
                self.cur = i
                self._clamp()
                self._open_view(i)
        elif k == "\x10":
            self.dump()

    # -- drawing
    def rows(self):
        """20 (text, style) rows for the screen, and the picture bytes (or None)."""
        out = []
        if self.mode == "view":
            return self._rows_view()
        title = " Tape editor: %s on %s" % (basename(self.path), where(self.path))
        flags = ("read-only " if self.ro else "") + ("*changed " if self.dirty else "")
        out.append((clip(title, COLS - len(flags)) + flags, "title"))
        if self.mode == "pick":
            paths, cur, top = self.pick
            out.append((clip("  Add which tape to the end?"), "dim"))
            for r in range(LIST_ROWS):
                j = top + r
                if j < len(paths):
                    p = paths[j]
                    out.append(
                        (
                            clip("  %s  (%s)" % (basename(p), where(p))),
                            "cur" if j == cur else "norm",
                        )
                    )
                else:
                    out.append((clip(""), "norm"))
            out.append(self._msg_row())
            out.extend((clip(h), "help") for h in HELP_PICK)
            return out, None
        out.append((clip("   #  Type Name        Bytes Notes"), "dim"))
        dups = tapfile.dup_info(self.entries)
        self.marks = (
            set(e for e in self.marks if e in self.entries)
            if self.marks
            else self.marks
        )
        n = len(self.entries)
        for r in range(LIST_ROWS):
            j = self.top + r
            if j >= n:
                text = "  (empty tape)" if (n == 0 and r == 0) else ""
                out.append((clip(text), "dim"))
                continue
            e = self.entries[j]
            marked = e in self.marks
            probs = e.problems()
            if probs:
                notes = "! " + probs[0]
            else:
                parts = []
                d = dups.get(j)
                if d:
                    parts.append(
                        "%d/%d%s"
                        % (
                            d[0],
                            d[1],
                            (
                                " 1st"
                                if d[0] == 1
                                else (" newest" if d[0] == d[1] else "")
                            ),
                        )
                    )
                inf = e.info()
                if inf:
                    parts.append(inf)
                notes = "  ".join(parts)
            name = e.name if e.header is not None else "-"
            text = "%s%3d %-4s %-10s %6d %s" % (
                "*" if marked else " ",
                j + 1,
                e.short_type(),
                name,
                e.size(),
                notes,
            )
            if j == self.cur:
                style = "grab" if self.grab else ("curmark" if marked else "cur")
            elif marked:
                style = "mark"
            elif probs:
                style = "bad"
            else:
                style = "norm"
            out.append((clip(text), style))
        out.append(self._msg_row())
        if self.prompt is not None:
            out.extend((clip(h), "help") for h in HELP_PROMPT)
        elif self.grab:
            out.extend((clip(h), "help") for h in HELP_GRAB)
        elif self.mode == "copy":
            out.extend((clip(h), "help") for h in HELP_COPY)
        else:
            out.extend(
                (clip(h), "help")
                for h in (HELP_LIST_DECK if self.deck is not None else HELP_LIST)
            )
        return out, None

    def _msg_row(self):
        if self.prompt is not None:
            label, text, _, _ = self.prompt
            s = label + text + "_"
            return clip(s[-COLS:] if len(s) > COLS else s), "prompt"
        if self.confirm is not None:
            return clip(self.confirm[0]), "prompt"
        nsel = len(self.marks)
        text = self.msg
        if not text and nsel:
            text = "%d marked: d delete, x extract, Space unmark" % nsel
        return clip(text), self.msg_style if self.msg else "msg"

    def _rows_view(self):
        v = self.view
        out = []
        if v["index"] is None:
            out.append((clip(" Tape editor help"), "title"))
        else:
            e = self.entries[v["index"]]
            nm = e.name if e.header is not None else "headerless"
            out.append(
                (
                    clip(
                        " %d/%d %s %s, %d bytes %s"
                        % (
                            v["index"] + 1,
                            len(self.entries),
                            e.short_type(),
                            nm,
                            e.size(),
                            ("- " + v["what"]) if v["what"] else "",
                        )
                    ),
                    "title",
                )
            )
        body = ROWS - 3  # rows 1..17; the picture covers rows 2..17
        if v["picture"] is not None:
            for _ in range(body):
                out.append((clip(""), "norm"))
        else:
            n = self.view_count()
            for r in range(body):
                j = v["top"] + r
                out.append((clip(self.view_line(j) if j < n else ""), "norm"))
        out.append(
            (
                clip(
                    HELP_VIEW[0]
                    if v["index"] is not None
                    else "Up/Down/PgUp/PgDn scroll"
                ),
                "help",
            )
        )
        out.append((clip(HELP_VIEW[1]), "help"))
        return out, v["picture"]

    def render(self):
        rows, pic = self.rows()
        if self.screen is not None:
            self.screen.update(rows, pic)

    def dump(self):
        rows, pic = self.rows()
        self.log("---- tape editor screen ----")
        for text, style in rows:
            self.log("|" + text + "|" + ("" if style == "norm" else " " + style))
        if pic is not None:
            self.log("(picture: %d bytes)" % len(pic))
        self.log("----")


# ---------------------------------------------------------------- displayio screen


class DisplayScreen:
    """20 rows of 53 terminalio characters, one TileGrid per row (so a row can have its own
    colours), plus a 256x192 picture for SCREEN$ views."""

    def __init__(self, display):
        import displayio
        import terminalio

        self.displayio = displayio
        self.display = display
        font = terminalio.FONT
        self.font = font
        bb = font.get_bounding_box()
        gw, gh = bb[0], bb[1]
        self.gh = gh
        self.pals = {}
        for name, (fg, bg) in STYLES.items():
            p = displayio.Palette(2)
            p[0] = bg
            p[1] = fg
            self.pals[name] = p
        self.glyphs = {}
        self.space = self._glyph(" ")
        width = getattr(display, "width", COLS * gw)
        height = getattr(display, "height", ROWS * gh)
        self.x0 = max(0, (width - COLS * gw) // 2)
        self.y0 = max(0, (height - ROWS * gh) // 2)
        self.width = width
        self.group = displayio.Group()
        self.tgs = []
        for r in range(ROWS):
            tg = displayio.TileGrid(
                font.bitmap,
                pixel_shader=self.pals["norm"],
                width=COLS,
                height=1,
                tile_width=gw,
                tile_height=gh,
                default_tile=self.space,
                x=self.x0,
                y=self.y0 + r * gh,
            )
            self.group.append(tg)
            self.tgs.append(tg)
        self.shown = [None] * ROWS
        self.pic = None  # (TileGrid, Bitmap)
        self.pic_src = None

    def _glyph(self, ch):
        g = self.glyphs.get(ch)
        if g is None:
            gl = self.font.get_glyph(ord(ch))
            if gl is None:
                gl = self.font.get_glyph(ord("?"))
            g = gl.tile_index
            self.glyphs[ch] = g
        return g

    def update(self, rows, picture=None):
        for r, (text, style) in enumerate(rows):
            if self.shown[r] == (text, style):
                continue
            tg = self.tgs[r]
            old = self.shown[r]
            if old is None or old[1] != style:
                tg.pixel_shader = self.pals.get(style, self.pals["norm"])
            if old is None or old[0] != text:
                g = self._glyph
                for i in range(COLS):
                    if old is None or old[0][i] != text[i]:
                        tg[i] = g(text[i])
            self.shown[r] = (text, style)
        self._picture(picture)
        self.display.refresh()

    def _picture(self, scr):
        if scr is None:
            if self.pic is not None:
                self.pic[0].hidden = True
            return
        if self.pic_src is scr and self.pic is not None:
            self.pic[0].hidden = False
            return
        displayio = self.displayio
        if self.pic is None:
            bmp = displayio.Bitmap(256, 192, 16)
            pal = displayio.Palette(16)
            for i in range(16):
                pal[i] = spectrum_rgb(i)
            tg = displayio.TileGrid(
                bmp,
                pixel_shader=pal,
                x=(self.width - 256) // 2,
                y=self.y0 + LIST_TOP * self.gh,
            )
            self.group.append(tg)
            self.pic = (tg, bmp)
        tg, bmp = self.pic
        px = screen_pixels(scr)
        try:
            import bitmaptools

            bitmaptools.arrayblit(bmp, px, 0, 0, 256, 192)
        except ImportError:
            for y in range(192):
                for x in range(256):
                    bmp[x, y] = px[y * 256 + x]
        self.pic_src = scr
        tg.hidden = False

    def close(self):
        if self.pic is not None:
            self.group.remove(self.pic[0])
            self.pic = None
            self.pic_src = None


# ---------------------------------------------------------------- run


def edit(
    path,
    display,
    read_keys,
    save_dir=None,
    tapes=None,
    log=print,
    deck=None,
    lights=None,
):
    """Run the editor on HDMI until q. read_keys(pending) returns the keys typed since the last
    call (code.py's read_keys). deck / lights: see Editor (T copies to the cassette deck).
    Returns the path of the tape last edited (Save in a new name changes it)."""
    import gc

    screen = DisplayScreen(display) if display is not None else None
    old_root = display.root_group if display is not None else None
    if display is not None:
        display.root_group = screen.group
    ed = Editor(
        path,
        save_dir=save_dir,
        tapes=tapes,
        screen=screen,
        log=log,
        deck=deck,
        lights=lights,
    )
    ed.render()
    pending = [""]
    try:
        while not ed.done:
            keys = read_keys(pending)
            for k in keys:
                ed.key(k)
                if ed.done:
                    break
            changed = ed.tick()
            if (keys or changed) and not ed.done:
                ed.render()
            time.sleep(0.01 if ed.copy is not None else 0.02)
    finally:
        ed.copy_end(False)  # if an error stopped a copy, close the deck output
        if screen is not None:
            screen.close()
            display.root_group = old_root
        gc.collect()
    log("tape editor: closed")
    return ed.path
