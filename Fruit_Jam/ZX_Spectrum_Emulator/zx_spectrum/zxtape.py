# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""ZX Spectrum tape signal: TAP parsing and TAP -> WAV encoding.

Runs under CPython (host) and CircuitPython (board): no numpy, no struct
features beyond pack/unpack_from.

Signal (ROM SA-BYTES timings, T-states at 3.5 MHz, one "pulse" = half cycle):
  pilot 2168 T x 8063 pulses (header, flag < 128) or x 3223 (data)
  sync  667 T, 735 T
  bit 0 = 855 T + 855 T, bit 1 = 1710 T + 1710 T, MSB first
  tail: one more edge after the last bit (the ROM's loader needs the edge that
        ends the last pulse), held TAIL_MS, then silence for the pause.

At 48 kHz pulse lengths are rounded to whole samples:
  pilot 30, sync 9 + 10, bit 0 = 12 + 12, bit 1 = 24 + 24   (~2.3% slow overall)
"""

import struct

FS = 48000
T_PER_SAMPLE = 3500000 / FS  # 72.9

PILOT_T = 2168
SYNC1_T = 667
SYNC2_T = 735
BIT0_T = 855
BIT1_T = 1710
PILOT_HEADER = 8063
PILOT_DATA = 3223

PAUSE_S = 1.0  # silence after each block
LEAD_S = 0.5  # silence at the very start
TAIL_MS = 1.0


def samples(t):
    return max(1, int(t / T_PER_SAMPLE + 0.5))


PILOT_N = samples(PILOT_T)
SYNC1_N = samples(SYNC1_T)
SYNC2_N = samples(SYNC2_T)
BIT0_N = samples(BIT0_T)
BIT1_N = samples(BIT1_T)


def parse_tap(data):
    """TAP file bytes -> list of blocks (each = flag + payload + xor byte)."""
    blocks = []
    i = 0
    while i + 2 <= len(data):
        n = data[i] | (data[i + 1] << 8)
        i += 2
        blocks.append(bytes(data[i : i + n]))
        i += n
    return blocks


def xor_ok(block):
    x = 0
    for b in block:
        x ^= b
    return x == 0


def tap_bytes(blocks):
    out = bytearray()
    for b in blocks:
        out += struct.pack("<H", len(b))
        out += b
    return bytes(out)


def describe(block):
    """One-line description of a TAP block."""
    flag = block[0] if block else -1
    ok = "ok" if xor_ok(block) else "BAD XOR"
    if flag == 0 and len(block) == 19:
        typ = block[1]
        name = bytes(block[2:12]).decode("ascii", "replace").rstrip()
        length, p1, p2 = struct.unpack_from("<HHH", block, 12)
        kinds = ("Program", "Number array", "Character array", "Bytes")
        kind = kinds[typ] if typ < 4 else "type %d" % typ
        return "header %s %r len %d p1 %d p2 %d (%s)" % (kind, name, length, p1, p2, ok)
    return "data flag %d, %d bytes (%s)" % (flag, len(block), ok)


class Encoder:
    """Writes 8-bit unsigned or 16-bit signed mono PCM.

    Levels alternate +amp / -amp each pulse (a square wave), 0 = silence.
    level: current output level (+1/-1) so blocks continue the wave.
    """

    def __init__(self, bits=16, amplitude=0.5):
        self.bits = bits
        if bits == 16:
            a = int(32767 * amplitude)
            self.hi = struct.pack("<h", a)
            self.lo = struct.pack("<h", -a)
            self.zero = b"\x00\x00"
        else:
            a = int(127 * amplitude)
            self.hi = bytes((128 + a,))
            self.lo = bytes((128 - a,))
            self.zero = b"\x80"
        self.bps = bits // 8
        self.level = 1
        self._byte_cache = {}  # level -> list of 256 patterns

    def _pulse(self, n, level):
        return (self.hi if level > 0 else self.lo) * n

    def pulses(self, lengths):
        """PCM for consecutive pulses (lengths in samples), toggling the level."""
        out = []
        lv = self.level
        for n in lengths:
            out.append(self._pulse(n, lv))
            lv = -lv
        self.level = lv
        return b"".join(out)

    def _byte_table(self):
        # Every byte has 16 pulses, an even number, so the level at the start
        # of each byte is the same: one table per starting level.
        t = self._byte_cache.get(self.level)
        if t is None:
            t = []
            for v in range(256):
                lens = []
                for k in range(7, -1, -1):
                    n = BIT1_N if (v >> k) & 1 else BIT0_N
                    lens.append(n)
                    lens.append(n)
                save = self.level
                t.append(self.pulses(lens))
                self.level = save
            self._byte_cache[self.level] = t
        return t

    def silence(self, n):
        return self.zero * n

    def block_parts(self, block, pilot=None):
        """Yield PCM chunks for one TAP block (pilot, sync, data, tail).
        The pause after it is not included (see silence())."""
        if pilot is None:
            pilot = PILOT_HEADER if block[0] < 128 else PILOT_DATA
        # pilot in chunks of 256 pulses so memory stays small on the board
        while pilot > 0:
            k = min(256, pilot)
            yield self.pulses([PILOT_N] * k)
            pilot -= k
        yield self.pulses([SYNC1_N, SYNC2_N])
        table = self._byte_table()
        chunk = []
        for v in block:
            chunk.append(table[v])
            if len(chunk) == 64:
                yield b"".join(chunk)
                chunk = []
        if chunk:
            yield b"".join(chunk)
        yield self.pulses([samples(TAIL_MS * 3500)])


def wav_header(nsamples, bits=16, rate=FS):
    bps = bits // 8
    data_len = nsamples * bps
    return (
        b"RIFF"
        + struct.pack("<I", 36 + data_len)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * bps, bps, bits)
        + b"data"
        + struct.pack("<I", data_len)
    )


def tape_parts(blocks, enc, lead_s=LEAD_S, pause_s=PAUSE_S):
    """Yield PCM chunks for a whole tape."""
    yield enc.silence(int(lead_s * FS))
    for b in blocks:
        for part in enc.block_parts(b):
            yield part
        enc.level = 1  # every block starts on the same level after silence
        n = int(pause_s * FS)
        while n > 0:
            k = min(n, 4800)
            yield enc.silence(k)
            n -= k


def write_wav(
    f, blocks, bits=16, amplitude=0.5, lead_s=LEAD_S, pause_s=PAUSE_S, progress=None
):
    """Write a WAV for the TAP blocks to the open binary file f.
    Returns the number of samples. The header is written first with a
    placeholder length and patched at the end (f must be seekable)."""
    enc = Encoder(bits, amplitude)
    f.write(wav_header(0, bits))
    n = 0
    for part in tape_parts(blocks, enc, lead_s, pause_s):
        f.write(part)
        n += len(part) // enc.bps
        if progress:
            progress(n)
    f.seek(0)
    f.write(wav_header(n, bits))
    return n
