# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""Python side of the C tape decoder (the _zxtape native module, _zxtape.armv7emsp.mpy).
Runs under CPython and CircuitPython.

    dec = Decoder()
    for chunk in audio:                 # array("h") / int16 buffers
        for blk in dec.feed(chunk):     # (bytes, xor_ok, start_sample, pilot_cycle)
            ...
    dec.finish()
"""

import struct

import _zxtape

# zxdec_t layout: all 4-byte fields, f = float, i = int32, I = uint32.
# Keep in sync with zxtape_dec.h (turbo_source_files).
LAYOUT = (
    "f:hyst f:min_th f:b0 f:b1 f:b2 f:a1 f:a2 f:dc_k f:env_decay f:sync_frac f:bit_frac "
    "f:min_frac f:max_frac i:lock_cycles "
    "f:dc f:z1 f:z2 f:env f:prev_y i:s I:n I:zu_i I:zd_i f:zu_f f:zd_f I:e_i f:e_f "
    "i:state i:run i:bad i:have_prev f:P f:prev_h I:nbits I:nbytes I:cap I:overflow I:cur "
    "I:xor_ I:block_start "
    "I:done I:done_len I:done_xor I:done_start I:done_end f:done_P "
    "I:edges I:locks I:false_syncs I:short_blocks I:blocks f:lf_k f:lf_leak f:lf"
).split()
OFS = {}
for _k, _e in enumerate(LAYOUT):
    OFS[_e[2:]] = (4 * _k, "<" + _e[0])
assert 4 * len(LAYOUT) == _zxtape.STATE_SIZE, (4 * len(LAYOUT), _zxtape.STATE_SIZE)
STATES = ("idle", "pilot", "sync", "data")


class Decoder:
    def __init__(self, max_block=49152, **config):
        self.st = bytearray(_zxtape.STATE_SIZE)
        _zxtape.init(self.st)
        for k, v in config.items():
            self.set(k, v)
        self.out = bytearray(max_block)

    def get(self, name):
        o, f = OFS[name]
        return struct.unpack_from(f, self.st, o)[0]

    def set(self, name, value):
        o, f = OFS[name]
        struct.pack_into(f, self.st, o, value)

    def _block(self):
        n = self.get("done_len")
        return (
            bytes(self.out[:n]),
            self.get("done_xor") == 0,
            self.get("done_start"),
            self.get("done_P"),
        )

    def feed(self, x, count=None, ear=None, ear_bit0=0):
        """Returns a list of finished blocks."""
        if count is None:
            count = len(x)
        got = []
        i = 0
        while i < count:
            if ear is not None:
                k = _zxtape.feed(self.st, x, i, count - i, self.out, ear, ear_bit0 + i)
            else:
                k = _zxtape.feed(self.st, x, i, count - i, self.out)
            i += k
            if self.get("done"):
                got.append(self._block())
                self.set("done", 0)
        return got

    def finish(self):
        if _zxtape.flush(self.st):
            return [self._block()]
        return []

    def stats(self):
        return (
            "state %s run %d P %.2f edges %d locks %d false_syncs %d short %d blocks %d"
            % (
                STATES[self.get("state")],
                self.get("run"),
                self.get("P"),
                self.get("edges"),
                self.get("locks"),
                self.get("false_syncs"),
                self.get("short_blocks"),
                self.get("blocks"),
            )
        )
