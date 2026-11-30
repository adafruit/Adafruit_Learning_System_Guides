# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel, too-many-branches
"""SAVE to a real cassette from inside the Spectrum (zx_machine.py).

Fruit Jam 3.5 mm headphone jack (TLV320DAC3100 over I2S) -> TRS cable -> the recorder's MIC in,
with the DAC at -28 dB and a square wave at 0.5 FS, 48 kHz, ROM timings rounded to whole
samples (zxtape.py).

The audio is made while it plays (no WAV file first), so a SAVE starts at once and needs no SD
card:

    out = TapeOut(JackOut())          # DAC + I2S + mixer; the voice loops a silent ring
    start, end = out.queue(block)     # sample positions where the block will play
    every frame: out.service()        # writes ahead of playback; returns the play position
    out.close()

The mixer's voice loops an audiocore.RawSample over a RING_S ring of 16-bit samples on the GC
heap (PSRAM). Nothing reports where playback is, so it's computed from the clock (as
zx_machine.BeeperAudio does for HDMI sound): position = (now - start) x 48000. service() keeps
the write position LEAD_S ahead of that, writing silence when no block is queued (the ring
loops: what was played must be overwritten before it comes round again). The mixer reads up
to two of its buffers ahead of the clock position, and the I2S clock may drift from the CPU
clock by a few samples a minute, so LEAD_S and the ring are generous: anything between about
0.3 s and 1.7 s ahead is safe.

SRAM: the audio DMA buffers, two of the mixer's buffer_size, must be in internal SRAM. With
HDMI sound and the cassette input already holding most of it, JackOut tries MIXER_BUFFERS
largest first. close() frees them (deinit), so open it only for a save.
"""

import time

import zxtape

FS = zxtape.FS
DAC_DB = -28.0  # the recorder's MIC in clips above about -23 dB with 0.5 FS
AMPLITUDE = 0.5
# Mixer buffer sizes in bytes, largest first; the DMA gets two of these in SRAM. They are
# refilled by a background task, so a C call that blocks longer than one buffer (16384 bytes =
# 170 ms, 8192 = 85 ms) runs the DMA dry and the tape pauses (a GC can take 125-240 ms).
MIXER_BUFFERS = (
    16384,
    8192,
    4096,
    2048,
)
RING_S = 2.0
LEAD_S = 0.8
SILENCE_CHUNK = 2400  # samples of silence written at a time
GAP_WARN_MS = 60  # service() calls further apart than this are listed in stats()

_rst = None  # PERIPH_RESET pin, held high once the reset pulse is done


class JackOut:
    """The headphone jack: TLV320 DAC, I2SOut and a one-voice 16-bit mono mixer playing.

    play(sample) loops a sample on the voice, stop() stops it, close() frees everything.
    readahead: samples the mixer may have read ahead of the DAC (its two buffers)."""

    def __init__(self, dac_db=DAC_DB, buffer_sizes=MIXER_BUFFERS, rate=FS, log=print):
        import audiobusio
        import audiomixer
        import board
        import digitalio

        import adafruit_tlv320

        global _rst  # pylint: disable=global-statement
        if _rst is None:
            # PERIPH_RESET is shared with the ESP32-C6; skip if the core holds it. Pulsed once
            # per run: it brings the DAC up in a known state.
            try:
                _rst = digitalio.DigitalInOut(board.PERIPH_RESET)
                _rst.switch_to_output(False)
                time.sleep(0.1)
                _rst.value = True
                time.sleep(0.05)
            except ValueError:
                _rst = False
        self.dac = adafruit_tlv320.TLV320DAC3100(board.I2C())
        self.dac.configure_clocks(sample_rate=rate, bit_depth=16)
        self.dac.headphone_output = True
        self.dac.dac_volume = dac_db
        self.i2s = audiobusio.I2SOut(board.I2S_BCLK, board.I2S_WS, board.I2S_DIN)
        self.mixer = None
        err = None
        for size in buffer_sizes:
            mixer = audiomixer.Mixer(
                voice_count=1,
                sample_rate=rate,
                channel_count=1,
                bits_per_sample=16,
                samples_signed=True,
                buffer_size=size,
            )
            try:
                self.i2s.play(mixer)
            except (MemoryError, RuntimeError) as e:
                # no SRAM for the DMA buffers: RuntimeError "Unable to allocate buffers for
                # signed conversion" (I2SOut keeps what it got and reallocs on the next play)
                err = e
                mixer.deinit()
                continue
            self.mixer = mixer
            self.buffer_size = size
            break
        if self.mixer is None:
            self.i2s.deinit()
            raise MemoryError("no SRAM for the audio DMA buffers (%s)" % err)
        self.mixer.voice[0].level = 1.0
        self.readahead = 2 * (self.buffer_size // 2)
        log("tape out: DAC %.1f dB, mixer buffer %d bytes" % (dac_db, self.buffer_size))

    def play(self, sample):
        self.mixer.voice[0].play(sample, loop=True)

    def stop(self):
        self.mixer.voice[0].stop()

    def close(self):
        for f in (self.i2s.stop, self.i2s.deinit, self.mixer.deinit):
            try:
                f()
            except Exception:  # pylint: disable=broad-except
                pass


def block_samples(block):
    """Length in samples of a block's audio from TapeOut (pilot to tail, no pause)."""
    ones = 0
    for v in block:
        ones += _POP[v]
    zeros = 8 * len(block) - ones
    pilot = zxtape.PILOT_HEADER if block and block[0] < 128 else zxtape.PILOT_DATA
    return (
        pilot * zxtape.PILOT_N
        + zxtape.SYNC1_N
        + zxtape.SYNC2_N
        + 2 * (ones * zxtape.BIT1_N + zeros * zxtape.BIT0_N)
        + _TAIL_N
    )


def estimate_samples(length, flag=0xFF):
    """block_samples() of a block of `length` data bytes not seen yet (half the bits ones)."""
    pilot = zxtape.PILOT_HEADER if flag < 128 else zxtape.PILOT_DATA
    return (
        pilot * zxtape.PILOT_N
        + zxtape.SYNC1_N
        + zxtape.SYNC2_N
        + 8 * (length + 2) * (zxtape.BIT1_N + zxtape.BIT0_N)
        + _TAIL_N
    )


_POP = bytes(bin(v).count("1") for v in range(256))
_TAIL_N = zxtape.samples(zxtape.TAIL_MS * 3500)


class TapeOut:
    """Tape audio made on the fly into a looping ring on `hw` (a JackOut).

    queue(block) puts a TAP block (flag + data + checksum) on the tape after what's queued,
    at least LEAD_S from now; service() must run often (every frame). pos() is the play
    position in samples, state(pos) says what's playing there ("pilot", "data", "idle").
    """

    def __init__(
        self,
        hw,
        clock_ns=None,
        rate=FS,
        ring_s=RING_S,
        lead_s=LEAD_S,
        amplitude=AMPLITUDE,
        log=print,
        sample_type=None,
    ):
        import array

        if clock_ns is None:
            clock_ns = time.monotonic_ns
        if sample_type is None:
            import audiocore

            def sample_type(buf, rate):
                return audiocore.RawSample(buf, channel_count=1, sample_rate=rate)

        self.hw = hw
        self.clock_ns = clock_ns
        self.rate = rate
        self.log = log
        self.size = int(ring_s * rate)
        self.lead = int(lead_s * rate)
        self.ring = array.array("h", bytes(2 * self.size))
        self.mv = memoryview(self.ring).cast("B")
        self.zeros = bytes(2 * SILENCE_CHUNK)
        self.enc = zxtape.Encoder(16, amplitude)
        # even count: level kept
        self.pilot_chunk = self.enc.pulses([zxtape.PILOT_N] * 256)
        # Both pilot counts are odd, so data always starts on level -1: make that byte table
        # now, not mid-save (_chunks makes another if ever needed). ~0.5 s on the board.
        self.enc.level = -1
        self.enc._byte_table()  # pylint: disable=protected-access
        self.enc.level = 1
        self.wp = self.lead  # absolute sample index written up to (the ring starts
        # as silence, so its first `lead` samples are written)
        self.blocks = []  # (start, data_start, end, block) queued / played, for state()
        self.pending = []  # queued blocks not started yet (indexes into blocks)
        self.gen = None  # chunks of the block being written
        self.underruns = 0
        self.max_chunk = 0
        self.t_ms = 0
        self.last_ns = 0  # previous service() call
        self.max_gap_ms = 0  # longest time between service() calls (loop stalls)
        self.gaps = []  # gaps over GAP_WARN_MS: (at s, ms)
        self.sample = sample_type(self.ring, rate)
        hw.play(self.sample)
        self.t0 = clock_ns()

    # -- positions
    def pos(self):
        return (self.clock_ns() - self.t0) * self.rate // 1000000000

    def end(self):
        """Sample position where everything queued has played (0: nothing queued)."""
        return self.blocks[-1][2] if self.blocks else 0

    def end_of(self, block):
        """Where `block` (as queued) ends now: later than queue() said if it had to move."""
        for b in self.blocks:
            if b[3] is block:
                return b[2]
        return 0

    def state(self, p=None):
        if p is None:
            p = self.pos()
        for start, data, end, _ in self.blocks:
            if start <= p < end:
                return "pilot" if p < data else "data"
        return "idle"

    @staticmethod
    def estimate(length, flag=0xFF):
        return estimate_samples(length, flag)

    def queue(self, block, gap=0):
        """Queue a block, at least `gap` samples of silence after the one before it; returns
        (start, end) sample positions."""
        start = max(
            self.wp, self.end() + gap if self.blocks else 0, self.pos() + self.lead
        )
        n = block_samples(block)
        pilot = zxtape.PILOT_HEADER if block[0] < 128 else zxtape.PILOT_DATA
        data = start + pilot * zxtape.PILOT_N + zxtape.SYNC1_N + zxtape.SYNC2_N
        self.blocks.append((start, data, start + n, block))
        self.pending.append(block)
        return start, start + n

    # -- writing
    def _chunks(self, block):
        enc = self.enc
        enc.level = 1  # every block starts on the same level after silence
        pilot = zxtape.PILOT_HEADER if block[0] < 128 else zxtape.PILOT_DATA
        while pilot >= 256:
            yield self.pilot_chunk
            pilot -= 256
        if pilot:
            yield enc.pulses([zxtape.PILOT_N] * pilot)
        yield enc.pulses([zxtape.SYNC1_N, zxtape.SYNC2_N])
        # both pilot counts are odd, so the data starts on level -1: the table for the level
        # now (16 pulses per byte, so every byte starts on the same level)
        table = enc._byte_table()  # pylint: disable=protected-access
        # each byte's audio straight from the table, with no join per chunk: joining makes
        # garbage, and a GC is a long C call that starves the audio DMA (see GC_LOW in
        # zx_machine.py)
        for v in block:
            yield table[v]
        yield enc.pulses([_TAIL_N])

    def _write(self, data):
        n = len(data)
        o = 2 * (self.wp % self.size)
        end = 2 * self.size
        if o + n <= end:
            self.mv[o : o + n][:] = data  # a sub-view: no memmove of the ring's tail
        else:
            k = end - o
            self.mv[o:end][:] = data[:k]
            self.mv[0 : n - k][:] = data[k:]
        self.wp += n // 2

    def _shift(self, block, by):
        """A late block (the writer fell behind): it and everything after it move by `by`."""
        out = []
        moving = False
        for b in self.blocks:
            moving = moving or b[3] is block
            out.append((b[0] + by, b[1] + by, b[2] + by, b[3]) if moving else b)
        self.blocks = out

    def service(self):
        """Write ahead of playback; returns the play position."""
        t = self.clock_ns()
        if self.last_ns:
            gap = (t - self.last_ns) // 1000000
            if gap > self.max_gap_ms:
                self.max_gap_ms = gap
            if gap > GAP_WARN_MS and len(self.gaps) < 20:
                self.gaps.append(((t - self.t0) // 10000000 / 100, gap))
        self.last_ns = t
        p = self.pos()
        if self.wp < p:
            # the writer fell behind playback (a stall over ~1.2 s): what played was stale
            self.underruns += 1
            self.log(
                "tape out: underrun at %.2f s (%d samples late)"
                % (p / self.rate, p - self.wp)
            )
            self.wp = p
        target = p + self.lead
        while self.wp < target:
            if self.gen is not None:
                try:
                    chunk = next(self.gen)
                except StopIteration:
                    self.gen = None
                    continue
                self._write(chunk)
                if len(chunk) > self.max_chunk:
                    self.max_chunk = len(chunk)
                continue
            nxt = None
            if self.pending:
                blk = self.pending[0]
                for b in self.blocks:
                    if b[3] is blk:
                        nxt = b
                if nxt[0] <= self.wp:
                    if nxt[0] < self.wp:
                        # its start went by in an underrun: play it from here (never skip it)
                        self.log(
                            "tape out: block moved by %d samples" % (self.wp - nxt[0])
                        )
                        self._shift(blk, self.wp - nxt[0])
                    self.pending.pop(0)
                    self.gen = self._chunks(blk)
                    continue
            n = SILENCE_CHUNK
            if nxt is not None and nxt[0] - self.wp < n:
                n = nxt[0] - self.wp
            self._write(self.zeros if n == SILENCE_CHUNK else self.zeros[: 2 * n])
        if len(self.blocks) > 8:
            keep = [
                b
                for b in self.blocks
                if b[2] > p - self.size or any(b[3] is q for q in self.pending)
            ]
            self.blocks = keep
        self.t_ms += (self.clock_ns() - t) / 1000000
        return p

    def stats(self):
        return (
            "tape out: at %.1f s, written %.1f s, %d underruns, %d blocks, %.0f ms writing, "
            "longest loop stall %d ms, stalls > %d ms: %s"
            % (
                self.pos() / self.rate,
                self.wp / self.rate,
                self.underruns,
                len(self.blocks),
                self.t_ms,
                self.max_gap_ms,
                GAP_WARN_MS,
                self.gaps,
            )
        )

    def close(self):
        try:
            self.hw.stop()
        finally:
            self.hw.close()
        self.ring = self.mv = self.sample = None


GAP_AFTER_HEADER_S = 1.0  # the ROM's SAVE waits 1 s between header and data
GAP_AFTER_DATA_S = 2.0  # between one SAVE and the next (a TZX's default pause is 1 s)
COPY_GC_LOW = 1024 * 1024  # bytes free: collect in the gap after a block, below this


class Copy:
    """Copy TAP blocks to the deck: all queued at once on `out` (a TapeOut) with the ROM's gaps
    between them; call service() often (every 20-50 ms) until done, then close().

    Auto GC is off meanwhile: a gc.collect() (and gc.mem_free(), a walk of the heap) is a C call
    that can outlast the audio DMA's buffer, and the tape then pauses (see zx_machine.py,
    GC_LOW). Free memory is checked, and collected if low, only in the silence after a block.
    """

    def __init__(self, out, blocks, log=print):
        import gc

        self.out = out
        self.log = log
        self.rate = out.rate
        self.blocks = []
        prev = None
        for b in blocks:
            # its own object: TapeOut finds blocks by identity
            blk = bytes(bytearray(b))
            gap = 0
            if prev is not None:
                gap = int(
                    (
                        GAP_AFTER_HEADER_S
                        if len(prev) == 19 and prev[0] == 0
                        else GAP_AFTER_DATA_S
                    )
                    * self.rate
                )
            out.queue(blk, gap)
            self.blocks.append(blk)
            prev = blk
        self.start = out.blocks[0][0] if self.blocks else out.pos()
        self.margin = out.hw.readahead + self.rate // 10  # out of the DAC by then
        self.passed = 0  # blocks out of the DAC
        self.gc_was_on = gc.isenabled()
        gc.disable()
        self.collects = []
        self.closed = False

    def end(self):
        """Where the last block ends (later than queued if the writer fell behind)."""
        return self.out.end_of(self.blocks[-1]) if self.blocks else self.start

    def service(self):
        """Keep the output written ahead; returns the play position."""
        out = self.out
        p = out.service()
        while (
            self.passed < len(self.blocks)
            and p > out.end_of(self.blocks[self.passed]) + self.margin
        ):
            self.passed += 1
            if self.passed < len(self.blocks):
                self._gap()
        return p

    def _gap(self):
        """A block is out and the next is at least a second away: silence, so a stall here
        only delays the tape a little. Collect if memory is low."""
        import gc

        try:
            free = gc.mem_free()
        except AttributeError:  # CPython
            return
        if free < COPY_GC_LOW:
            t = time.monotonic_ns()
            gc.collect()
            ms = (time.monotonic_ns() - t) // 1000000
            self.collects.append(ms)
            self.log(
                "tape copy: gc.collect %d ms in the gap (%d KB free before)"
                % (ms, free // 1024)
            )

    def current(self, p):
        """Index of the block playing at p, or of the next one (len(blocks) when done)."""
        out = self.out
        for i in range(self.passed, len(self.blocks)):
            if p < out.end_of(self.blocks[i]):
                return i
        return len(self.blocks)

    def progress(self, p):
        """(fraction done, seconds left)."""
        end = self.end()
        total = max(1, end - self.start)
        return (
            min(1.0, max(0.0, (p - self.start) / total)),
            max(0, (end - p) // self.rate),
        )

    def done(self, p):
        return p > self.end() + self.margin

    def total_s(self):
        return (self.end() - self.start) / self.rate

    def close(self):
        if self.closed:
            return
        self.closed = True
        import gc

        try:
            self.log(self.out.stats())
            self.out.close()
        finally:
            gc.collect()
            if self.gc_was_on:
                gc.enable()


def copy_seconds(blocks):
    """How long Copy takes to play `blocks` (gaps included, the output's lead not)."""
    n = 0
    prev = None
    for b in blocks:
        if prev is not None:
            n += int(
                (
                    GAP_AFTER_HEADER_S
                    if len(prev) == 19 and prev[0] == 0
                    else GAP_AFTER_DATA_S
                )
                * FS
            )
        n += block_samples(b)
        prev = b
    return n / FS
