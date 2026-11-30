# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel
"""
ZX Spectrum .TAP files for the tape editor (tap_editor.py): entries, BASIC listings, writing.
Runs on CircuitPython and on a PC (CPython).

A TAP file is a run of blocks, each a 2-byte little-endian length then that many bytes:
flag (00 header, FF data), payload, XOR checksum. An *entry* is what one SAVE writes: a
19-byte header block and the data block after it. A data block with no header in front, or
a header with no data after it, is an entry on its own.
"""
TYPES = ("Program", "Number array", "Character array", "Bytes")
SHORT = ("Prog", "NArr", "CArr", "Code")

# BASIC keyword tokens, codes A5h-FFh
TOKENS = (
    "RND|INKEY$|PI|FN|POINT|SCREEN$|ATTR|AT|TAB|VAL$|CODE|VAL|LEN|SIN|COS|TAN|ASN|ACS|"
    "ATN|LN|EXP|INT|SQR|SGN|ABS|PEEK|IN|USR|STR$|CHR$|NOT|BIN|OR|AND|<=|>=|<>|LINE|THEN|"
    "TO|STEP|DEF FN|CAT|FORMAT|MOVE|ERASE|OPEN #|CLOSE #|MERGE|VERIFY|BEEP|CIRCLE|INK|"
    "PAPER|FLASH|BRIGHT|INVERSE|OVER|OUT|LPRINT|LLIST|STOP|READ|DATA|RESTORE|NEW|BORDER|"
    "CONTINUE|DIM|REM|FOR|GO TO|GO SUB|INPUT|LOAD|LIST|LET|PAUSE|NEXT|POKE|PRINT|PLOT|RUN|"
    "SAVE|RANDOMIZE|IF|CLS|DRAW|CLEAR|RETURN|COPY"
).split("|")
CONTROLS = {
    0x10: "INK",
    0x11: "PAPER",
    0x12: "FLASH",
    0x13: "BRIGHT",
    0x14: "INVERSE",
    0x15: "OVER",
    0x16: "AT",
    0x17: "TAB",
}


def xor(b):
    x = 0
    for c in b:
        x ^= c
    return x


def u16(b, o):
    return b[o] | (b[o + 1] << 8)


def is_header(b):
    return len(b) == 19 and b[0] == 0


def name_char(c):
    """A tape-name byte as text (the editor's font is plain ASCII: ^ for the up arrow,
    ` for the pound sign, as the Spectrum keys them)."""
    return chr(c) if 32 <= c < 127 else "?"


class Entry:
    """A header block and its data block (either may be None). Treated as immutable: renaming
    makes a new Entry, so undo can keep old lists."""

    def __init__(self, header, data):
        self.header = header
        self.data = data

    @property
    def name(self):
        if self.header is None:
            return None
        return "".join(name_char(c) for c in self.header[2:12]).rstrip()

    @property
    def type(self):
        return None if self.header is None else self.header[1]

    def params(self):
        """(length, param1, param2) from the header."""
        h = self.header
        return u16(h, 12), u16(h, 14), u16(h, 16)

    def payload(self):
        """The data without its flag and checksum bytes."""
        d = self.data
        return d[1:-1] if d is not None and len(d) >= 2 else b""

    def size(self):
        return max(0, len(self.data) - 2) if self.data is not None else 0

    def short_type(self):
        t = self.type
        if t is None:
            return "Data"
        return SHORT[t] if t < 4 else "T%d" % t

    def long_type(self):
        t = self.type
        if t is None:
            return "Headerless data"
        return TYPES[t] if t < 4 else "Type %d" % t

    def info(self):
        """Short detail: autostart line, start address, array name."""
        if self.header is None:
            return "flag %02X" % (self.data[0] if self.data else 0)
        length, p1, _p2 = self.params()
        t = self.type
        if t == 0:
            return "LINE %d" % p1 if p1 < 32768 else ""
        if t == 3:
            return "SCREEN$" if p1 == 16384 and length == 6912 else "at %d" % p1
        if t in (1, 2):
            return "%s%s()" % (chr(0x60 + ((p1 >> 8) & 0x1F)), "$" if t == 2 else "")
        return ""

    def describe(self):
        """A one-line summary: type, name, length and details."""
        if self.header is None:
            return "headerless data, flag %02X, %d bytes" % (
                self.data[0] if self.data else 0,
                self.size(),
            )
        length, p1, p2 = self.params()
        t = self.type
        if t == 0:
            more = "LINE %d" % p1 if p1 < 32768 else "no autostart"
            if p2 < length:
                more += ", %d program + %d variables" % (p2, length - p2)
        elif t in (1, 2):
            more = "array " + self.info()
        elif t == 3:
            more = "CODE %d,%d" % (p1, length)
        else:
            more = "params %d, %d" % (p1, p2)
        return '%s "%s", %d bytes, %s' % (self.long_type(), self.name, length, more)

    def problems(self):
        out = []
        for what, b in (("header", self.header), ("data", self.data)):
            if b is not None and (len(b) < 2 or xor(b) != 0):
                out.append("bad %s checksum" % what)
        if self.header is not None:
            if self.data is None:
                out.append("no data block")
            elif self.size() != self.params()[0]:
                out.append(
                    "data %d bytes, header says %d" % (self.size(), self.params()[0])
                )
        return out

    def renamed(self, name):
        """A copy with a new name (bytes or str, checked by check_name)."""
        nb = check_name(name)
        h = bytearray(self.header[:18])
        h[2:12] = nb
        h.append(xor(h))
        return Entry(bytes(h), self.data)

    def is_screen(self):
        return self.data is not None and self.size() == 6912


def check_name(name):
    """10 padded name bytes, or ValueError with a message for the user."""
    if isinstance(name, str):
        for ch in name:
            if not 32 <= ord(ch) < 127:
                raise ValueError("only plain ASCII characters in a tape name")
        name = name.encode()
    if not name.strip():
        raise ValueError("the name is empty")
    if len(name) > 10:
        raise ValueError("tape names are at most 10 characters")
    return bytes(name) + b" " * (10 - len(name))


def parse(data):
    """TAP bytes -> (entries, warnings)."""
    blocks = []
    warnings = []
    i = 0
    n_all = len(data)
    while i + 2 <= n_all:
        n = data[i] | (data[i + 1] << 8)
        blk = bytes(data[i + 2 : i + 2 + n])
        if len(blk) < n:
            warnings.append("last block cut short (%d of %d bytes)" % (len(blk), n))
        blocks.append(blk)
        i += 2 + n
    if i < n_all:
        warnings.append("%d stray byte(s) at the end left out" % (n_all - i))
    entries = []
    k = 0
    while k < len(blocks):
        b = blocks[k]
        if is_header(b):
            nxt = blocks[k + 1] if k + 1 < len(blocks) else None
            if nxt is not None and not is_header(nxt):
                entries.append(Entry(b, nxt))
                k += 2
                continue
            entries.append(Entry(b, None))
        else:
            entries.append(Entry(None, b))
        k += 1
    return entries, warnings


def load(path):
    with open(path, "rb") as f:
        return parse(f.read())


def tape_bytes(entries):
    out = bytearray()
    for e in entries:
        for b in (e.header, e.data):
            if b is not None:
                out.append(len(b) & 0xFF)
                out.append(len(b) >> 8)
                out.extend(b)
    return out


def _remove(p):
    try:
        import os

        os.remove(p)
    except OSError:
        pass


def write(path, entries, backup=True):
    """Write entries to path. The new file is written beside it first (path.new), then the old
    one becomes path.bak (replacing an older .bak) and the new one takes its name, so a failed
    write never leaves a half-written tape."""
    import os

    data = tape_bytes(entries)
    tmp = path + ".new"
    _remove(tmp)
    with open(tmp, "wb") as f:
        f.write(data)
    bak = path + ".bak"
    had = exists(path)
    if had and backup:
        _remove(bak)
        os.rename(path, bak)
    elif had:
        os.remove(path)
    os.rename(tmp, path)
    return len(data)


def exists(path):
    import os

    try:
        os.stat(path)
        return True
    except OSError:
        return False


def writable(path):
    """Can Python write this file (CIRCUITPY is read-only to code while USB is connected)?
    Opening for append changes nothing in an existing file."""
    if not exists(path):
        return False
    try:
        with open(path, "ab"):
            pass
        return True
    except OSError:
        return False


def dup_info(entries):
    """{index: (k, n)} for entries whose name is on the tape n > 1 times (k counts from 1)."""
    groups = {}
    order = []
    for i, e in enumerate(entries):
        if e.header is None:
            continue
        nm = e.name
        if nm not in groups:
            groups[nm] = []
            order.append(nm)
        groups[nm].append(i)
    out = {}
    for nm in order:
        idx = groups[nm]
        if len(idx) > 1:
            for k, i in enumerate(idx):
                out[i] = (k + 1, len(idx))
    return out


def safe_filename(name):
    out = ""
    for ch in (name or "").strip():
        o = ord(ch)
        ok = 48 <= o <= 57 or 65 <= o <= 90 or 97 <= o <= 122 or ch in "-_."
        out += ch if ok else "_"
    return out or "tape"


# ---------------------------------------------------------------- BASIC


def detokenize(text):
    s = ""
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        i += 1
        if c == 0x0D:
            break
        if c == 0x0E:  # the hidden 5-byte number after a numeric literal
            i += 5
        elif c >= 0xA5:
            t = TOKENS[c - 0xA5]
            if t in ("<=", ">=", "<>") or c <= 0xA7:
                s += t
            elif c < 0xC5:
                s += t + " "
            else:
                s += ("" if (not s or s[-1] == " ") else " ") + t + " "
        elif 0x90 <= c <= 0xA4:
            s += "{UDG-%s}" % chr(65 + c - 0x90)
        elif 0x80 <= c <= 0x8F:
            s += "{%02X}" % c  # block graphics (the editor's font has none)
        elif c in CONTROLS:
            k = 2 if c in (0x16, 0x17) else 1
            s += "{%s %s}" % (CONTROLS[c], ",".join(str(b) for b in text[i : i + k]))
            i += k
        elif c >= 32:
            s += name_char(c)
        else:
            s += "{%02X}" % c
    return s.rstrip()


def listing(entry):
    """[(line number, text)], extra notes; or None if entry isn't a BASIC program."""
    if entry.type != 0 or entry.data is None:
        return None
    _, _, prog_len = entry.params()
    payload = entry.payload()
    prog = payload[: min(prog_len, len(payload))]
    lines = []
    notes = []
    i = 0
    while i + 4 <= len(prog):
        num = (prog[i] << 8) | prog[i + 1]
        ln = prog[i + 2] | (prog[i + 3] << 8)
        if num > 9999:
            notes.append("%d bytes that aren't BASIC lines" % (len(prog) - i))
            break
        lines.append((num, detokenize(prog[i + 4 : i + 4 + ln])))
        i += 4 + ln
    if len(payload) > prog_len:
        notes.append("+ %d bytes of variables" % (len(payload) - prog_len))
    return lines, notes
