# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel, too-many-branches, too-many-locals
"""Live ZX Spectrum tape input on the Fruit Jam.

Cassette player's earphone out -> USB audio adapter's mic in (any USB audio
input works) -> Fruit Jam USB host port. Audio is decoded in C by the
_zxtape native module (zxdec.Decoder) into TAP blocks.

    tin = TapeIn.open()          # None if no USB audio input is found
    blocks = tin.poll(1000)      # blocking read of 1000 samples (~21 ms) + decode
    tin.close()

poll() reads with USBIn.record(), which blocks until it has the samples. The
Spectrum loop reads ~1000 per 20 ms frame, a bit faster than real time, so
the host-side buffer stays empty and the adapter's clock drift can't
overflow it.
"""

import array
import struct
import time

import usb.core
import usb_host_audio

import adafruit_usb_host_descriptors as descriptors
import zxdec
import zxtape

SAMPLE_RATE = 48000
# At open, the feature units on the adapter's mic path (found from its descriptors) are unmuted,
# AGC off and set to GAIN_DB. Adapters can power up at very different gains.
GAIN_DB = 0.0
# C-Media 08bb:2902: its mic feature unit, used if the descriptors can't be walked.
CMEDIA = (0x08BB, 0x2902)
CMEDIA_FEATURE_UNIT = 0x0A
# Sizes tried for USBIn's isochronous ring (internal SRAM, rounded up to a power of 2 by the
# firmware), largest first. The ring holds the packets that arrive while Python can't run USB
# background tasks (zx_run, render, GC). 48 kHz mono 16-bit is ~98 bytes per ms (packet + 2-byte
# length), so 16384 = ~165 ms, 8192 = ~83 ms, 4096 = ~41 ms. With picodvi.AudioOut (HDMI sound)
# holding ~50 KB of SRAM, 16384 may not fit.
ISO_SIZES = (16384, 8192, 4096)


def find_adapter():
    """(device, format) of the first USB device with an audio input."""
    for dev in usb.core.find(find_all=True):
        try:
            formats = descriptors.find_microphone_formats(dev)
        except Exception:  # pylint: disable=broad-except
            continue
        if formats:
            return dev, descriptors.choose_microphone_format(
                formats, sample_rate=SAMPLE_RATE
            )
    return None, None


def mic_feature_units(device):
    """[(unit id, master control bits, audio control interface)] of the feature units on the
    path into the adapter's USB streaming output terminal (the mic path), from the
    configuration descriptor. Bits: 0x01 mute, 0x02 volume, 0x40 AGC."""
    head = bytearray(9)
    device.ctrl_transfer(0x80, 6, 0x0200, 0, head)
    desc = bytearray(head[2] | head[3] << 8)
    device.ctrl_transfer(0x80, 6, 0x0200, 0, desc)
    units = {}  # id -> (kind, terminal type or controls, source ids)
    outs = []
    in_ac = False
    ac_if = 0
    i = 0
    while i + 2 < len(desc) and desc[i]:
        d = desc[i : i + desc[i]]
        if d[1] == 4:  # interface: class-specific descriptors that follow belong to it
            in_ac = d[5] == 1 and d[6] == 1  # audio, audio control
            if in_ac:
                ac_if = d[2]
        elif d[1] == 0x24 and in_ac:
            sub = d[2]
            if sub == 3:  # output terminal
                units[d[3]] = ("OT", d[4] | d[5] << 8, [d[7]])
                outs.append(d[3])
            elif sub in (4, 5):  # mixer, selector
                units[d[3]] = ("U", 0, list(d[5 : 5 + d[4]]))
            elif sub == 6:  # feature unit
                ctl = d[6] if d[5] == 1 else d[6] | d[7] << 8
                units[d[3]] = ("FU", ctl, [d[4]])
        i += desc[i]
    found = []
    for out in outs:
        if units[out][1] != 0x0101:  # USB streaming: the way to the host
            continue
        todo = list(units[out][2])
        seen = set()
        while todo:
            u = todo.pop(0)
            if u in seen or u not in units:
                continue
            seen.add(u)
            kind, ctl, src = units[u]
            if kind == "FU":
                found.append((u, ctl, ac_if))
            todo += src
    return found


class TapeIn:
    """The cassette input: a usb_host_audio.USBIn stream decoded by _zxtape.

    SRAM: USBIn's isochronous ring (iso_buffer_size) and its 1 KB transfer buffer must be in
    internal SRAM, and on the Fruit Jam the picodvi framebuffer + AudioOut (HDMI sound) leave
    little. The GC heap also grows into SRAM first and never gives it back, so the longer a
    program runs, the less is left. So open the input early (code.py: right after HDMI and the
    z80 native module) and never give the memory back: pause() stops the stream but keeps the
    USBIn and its buffers; resume() frees them and at once allocates the same sizes again, with
    no Python allocation in between, so the blocks just freed are reused.

    Careful: deinit or garbage collection of ANY usb.core.Device object for the adapter's
    address ends the stream, not only the one the stream was made on (record() then returns 0
    at once). So resume() does a gc.collect() first, and nothing may call usb.core.find() while
    streaming (zx_machine.KeyboardWatch.busy). poll() restarts a stream that ends."""

    def __init__(
        self,
        device,
        fmt,
        gain_db=GAIN_DB,
        chunk=2400,
        log=print,
        iso_sizes=ISO_SIZES,
        start=True,
    ):
        self.log = log
        self.iso_sizes = iso_sizes
        self.iso_size = None  # the size that fit (0 = firmware without iso_buffer_size)
        self.device = device
        self.fmt = fmt
        self.rate = fmt.nearest_rate(SAMPLE_RATE)
        if (
            self.rate != SAMPLE_RATE
            or fmt.channel_count != 1
            or fmt.bytes_per_sample != 2
        ):
            raise ValueError(
                "need 48 kHz mono 16-bit, got %d Hz %d ch %d-bit"
                % (self.rate, fmt.channel_count, 8 * fmt.bytes_per_sample)
            )
        device.set_configuration()
        self.gain = self._setup_mic(gain_db)  # [(feature unit, gain dB or None)]
        self.buf = array.array("h", bytes(2 * chunk))
        self.raw = None  # debug: an array("h") poll() fills instead of decoding
        self.raw_n = 0
        self.chunk = chunk
        self.dec = zxdec.Decoder()
        self.blocks = []  # decoded, not yet taken: (bytes, xor ok)
        self.stream = None
        self.paused = False
        # made once: nothing may be allocated between freeing and remaking the USBIn
        self._rate_bytes = self.rate.to_bytes(3, "little")
        self._kw = dict(
            sample_rate=self.rate,
            channel_count=1,
            bit_depth=16,
            samples_signed=fmt.samples_signed,
            max_packet_size=fmt.max_packet_size,
        )
        self.opens = 0  # streams started: the Spectrum pauses the input between loads
        self.restarts = 0  # streams that ended by themselves and were restarted
        self.overflows = 0
        self.samples = 0
        self.peak = 0
        self.short_reads = 0
        self.n_blocks = 0
        self.n_bad = 0
        if start:
            self.start()

    @classmethod
    def open(cls, log=print, wait_s=0, **kw):
        """A TapeIn on the first USB audio input, or None. wait_s: keep looking that long
        (after a hard reset code.py starts before the USB host has enumerated the adapter).
        start=False: don't start the stream yet (call start(); on MemoryError free some SRAM
        and call start() again on the same object: a second open() would leave a stray
        usb.core.Device for the adapter, which ends the stream when it's collected)."""
        t_end = time.monotonic() + wait_s
        while True:
            dev, fmt = find_adapter()
            if dev is not None or time.monotonic() >= t_end:
                break
            time.sleep(0.25)
        if dev is None:
            return None
        log("tape in: %04x:%04x %s" % (dev.idVendor, dev.idProduct, dev.product))
        return cls(dev, fmt, log=log, **kw)

    def _setup_mic(self, gain_db):
        """Unmute, AGC off and gain_db on every feature unit of the mic path."""
        dev = self.device
        try:
            fus = mic_feature_units(dev)
        except Exception as e:  # pylint: disable=broad-except
            self.log("tape in: can't read the mic controls (%s)" % e)
            fus = []
        if not fus and (dev.idVendor, dev.idProduct) == CMEDIA:
            fus = [(CMEDIA_FEATURE_UNIT, 0x43, 0)]
        done = []
        for unit, ctl, ac_if in fus:
            index = unit << 8 | ac_if
            gain = None
            try:
                if ctl & 0x01:
                    dev.ctrl_transfer(0x21, 0x01, 0x0100, index, bytes((0,)))
                if ctl & 0x40:
                    dev.ctrl_transfer(0x21, 0x01, 0x0700, index, bytes((0,)))
                if ctl & 0x02:
                    raw = int(gain_db * 256)
                    b = bytearray(2)
                    # GET_MIN, GET_MAX: clamp to what the unit takes
                    dev.ctrl_transfer(0xA1, 0x82, 0x0200, index, b)
                    raw = max(raw, struct.unpack("<h", b)[0])
                    dev.ctrl_transfer(0xA1, 0x83, 0x0200, index, b)
                    raw = min(raw, struct.unpack("<h", b)[0])
                    dev.ctrl_transfer(0x21, 0x01, 0x0200, index, struct.pack("<h", raw))
                    dev.ctrl_transfer(0xA1, 0x81, 0x0200, index, b)
                    gain = struct.unpack("<h", b)[0] / 256
            except Exception as e:  # pylint: disable=broad-except
                self.log("tape in: feature unit %d: %s" % (unit, e))
            done.append((unit, gain))
            self.log(
                "tape in: mic feature unit %d, gain %s"
                % (unit, "-" if gain is None else "%.1f dB" % gain)
            )
        return done

    @property
    def active(self):
        """True while the stream runs (poll() reads it)."""
        return self.stream is not None and not self.paused

    def start(self):
        """Start the stream, or restart it on the same usb.core.Device (see the class doc)."""
        fmt = self.fmt
        # Control transfers first: they may allocate (bounce buffers), and must not take the
        # SRAM the old stream is about to give back.
        self.device.ctrl_transfer(0x01, 11, fmt.alternate, fmt.interface, None)
        if fmt.rate_control:
            self.device.ctrl_transfer(
                0x22, 0x01, 0x0100, fmt.endpoint, self._rate_bytes
            )
        sizes = self.iso_sizes
        if self.iso_size:
            sizes = [self.iso_size] + [s for s in sizes if s < self.iso_size]
        old, self.stream = self.stream, None
        if old is not None:
            old.deinit()  # not streaming (paused/ended): no SET_INTERFACE 0
            old = None
        err = None
        for size in sizes:
            try:
                self.stream = usb_host_audio.USBIn(
                    self.device, fmt.endpoint, iso_buffer_size=size, **self._kw
                )
                self.iso_size = size
                break
            except MemoryError as e:
                err = e
                self.log("tape in: no SRAM for a %d-byte USB ring (%s)" % (size, e))
            except TypeError:
                # firmware without the iso_buffer_size argument
                self.stream = usb_host_audio.USBIn(
                    self.device, fmt.endpoint, **self._kw
                )
                self.iso_size = 0
                break
        if self.stream is None:
            raise err
        if self.iso_size and not self.opens:
            self.log("tape in: USB ring %d bytes" % self.iso_size)
        self.opens += 1
        self.paused = False
        _ = self.stream.overflow  # reading clears it

    def pause(self):
        """Stop the stream (alternate setting 0: no more USB packets, no decoding) but keep
        the USBIn and its SRAM for resume()."""
        if not self.active:
            return
        try:
            self.device.ctrl_transfer(0x01, 11, 0, self.fmt.interface, None)
        except Exception:  # pylint: disable=broad-except
            pass
        self.paused = True

    def resume(self):
        if self.active:
            return
        import gc

        gc.collect()  # stray usb.core.Device objects (see the class doc) go now
        self.start()

    def close(self):
        """Stop for good and free the buffers (end of the program)."""
        if self.stream is not None:
            try:
                if not self.paused:
                    self.device.ctrl_transfer(0x01, 11, 0, self.fmt.interface, None)
            except Exception:  # pylint: disable=broad-except
                pass
            try:
                self.stream.deinit()
            except Exception:  # pylint: disable=broad-except
                pass
            self.stream = None
            self.paused = False

    def poll(self, n=None):
        """Read n samples (blocking), decode them. Returns the new blocks."""
        if not self.active:
            return []
        if n is None or n > self.chunk:
            n = self.chunk
        got = self.stream.record(self.buf, n)
        if got < n:
            self.short_reads += 1
            if not self.stream.streaming:
                # Ended under us (see the class doc): record() would return 0 at once from now on.
                self.restarts += 1
                self.log("tape in: stream ended (%d); restarting" % self.restarts)
                self.paused = True
                self.resume()
        if self.stream.overflow:
            self.overflows += 1
        self.samples += got
        raw = self.raw
        if raw is not None:
            # debug (zx_machine monitor_save): keep the audio instead of decoding it
            k = min(got, len(raw) - self.raw_n)
            if k > 0:
                memoryview(raw)[self.raw_n : self.raw_n + k] = memoryview(self.buf)[:k]
                self.raw_n += k
            return []
        new = []
        for blk, ok, start, P in self.dec.feed(self.buf, got):
            self.n_blocks += 1
            self.n_bad += not ok
            self.log(
                "tape in: %s, pilot %.0f T, at %.1f s"
                % (zxtape.describe(blk), P * zxtape.T_PER_SAMPLE, start / SAMPLE_RATE)
            )
            new.append((blk, ok))
        self.blocks += new
        return new

    def state(self):
        """'idle', 'pilot', 'sync' or 'data'."""
        return zxdec.STATES[self.dec.get("state")]

    def level_dbfs(self):
        """Envelope of the filtered input (decays over ~20 ms), dBFS."""
        import math

        return 20 * math.log(max(self.dec.get("env"), 1.0) / 32768) / math.log(10)

    def stats(self):
        return (
            "tape in: %.1f s audio, level %.0f dBFS, %d blocks (%d bad), overflows %d, "
            "short reads %d, ring %s, %s (opened %dx, %d restarts), %s"
            % (
                self.samples / SAMPLE_RATE,
                self.level_dbfs(),
                self.n_blocks,
                self.n_bad,
                self.overflows,
                self.short_reads,
                self.iso_size,
                "open" if self.active else "paused",
                self.opens,
                self.restarts,
                self.dec.stats(),
            )
        )


def find_holes(buf, n, rate=SAMPLE_RATE, frac=4, min_ms=3, max_ms=200):
    """Amplitude holes in recorded tape audio (debugging SAVE to the deck): runs of 1 ms
    windows whose peak-to-peak is under 1/frac of the typical (75th percentile) level, with
    signal on both sides. Returns (typical p-p, [(start s, ms), ...])."""
    w = rate // 1000
    mv = memoryview(buf)
    pps = []
    for i in range(0, n - w, w):
        s = mv[i : i + w]
        pps.append(max(s) - min(s))
    if not pps:
        return 0, []
    ref = sorted(pps)[len(pps) * 3 // 4]
    lim = ref // frac
    holes = []
    i = 0
    while i < len(pps):
        if pps[i] < lim:
            j = i
            while j < len(pps) and pps[j] < lim:
                j += 1
            if (
                min_ms <= j - i <= max_ms
                and i >= 20
                and j <= len(pps) - 20
                and min(pps[i - 20 : i]) >= lim
                and min(pps[j : j + 20]) >= lim
            ):
                holes.append((i / 1000, j - i))
            i = j
        else:
            i += 1
    return ref, holes


class Lights:
    """NeoPixel status for a tape load, one pixel per block (the last pixel
    takes blocks 5 and up):
      dim yellow = block not read yet
      blue       = the block being read: blinks slowly on its pilot tone, fast on data
      green      = block read OK
      red        = block read with a bad checksum
      all five green, then = everything loaded: stop the tape."""

    def __init__(self, n_blocks=None, brightness=0.05):
        import board
        import neopixel

        self.px = neopixel.NeoPixel(
            board.NEOPIXEL, 5, brightness=brightness, auto_write=False
        )
        self.n_blocks = n_blocks
        self.marks = []  # per pixel color of finished blocks
        self.tick = 0
        self.all_done = False
        self.update("idle")

    def block(self, ok):
        if len(self.marks) >= 5:
            self.marks[4] = (0, 255, 0) if ok else (255, 0, 0)
        else:
            self.marks.append((0, 255, 0) if ok else (255, 0, 0))

    def done(self):
        self.all_done = True
        self.px.fill((0, 255, 0))
        self.px.show()

    def progress(self, frac):
        """SAVE to the deck (zx_machine): red pixels fill up as the save goes."""
        k = min(5, int(5 * frac) + 1)
        for i in range(5):
            self.px[i] = (255, 0, 0) if i < k else (40, 0, 0)
        self.px.show()

    def saved(self):
        """SAVE to the deck finished: all green, stop the recorder. The next load repaints."""
        self.px.fill((0, 255, 0))
        self.px.show()

    def close(self):
        """Free the pin (the colors stay): the emulator makes its own Lights later."""
        self.px.deinit()

    def update(self, state):
        if self.all_done:
            return
        self.tick += 1
        cur = min(len(self.marks), 4)
        for i in range(5):
            if i < len(self.marks) and not (
                i == cur == 4
            ):  # pylint: disable=superfluous-parens
                c = self.marks[i]
            elif i == cur:
                if state == "data":
                    on = self.tick & 2
                elif state in ("pilot", "sync"):
                    on = self.tick & 16
                else:
                    on = False
                c = (0, 0, 255) if on else (40, 30, 0)
            else:
                c = (
                    (40, 30, 0)
                    if self.n_blocks is None or i < self.n_blocks
                    else (0, 0, 0)
                )
            self.px[i] = c
        self.px.show()


def main(compare=None, out="/sd/zx/FROMTAPE.TAP", stop_after=None):
    """Standalone: decode blocks from the tape, write them to out, and compare them with the
    .tap file compare (a path, or None)."""
    import supervisor
    import sys

    supervisor.runtime.autoreload = False
    tin = None
    while tin is None:
        tin = TapeIn.open()
        if tin is None:
            print("no USB audio input yet; retrying")
            time.sleep(1)
    want = zxtape.parse_tap(open(compare, "rb").read()) if compare else []
    lights = Lights(len(want) if want else None)
    print("READY: press PLAY on the tape deck. Any serial key stops.")
    print(
        "NeoPixels: one per block; blue blinks while reading, green = OK, red = bad;"
        " all green = done, stop the tape."
    )
    got = []
    t_stat = time.monotonic() + 10
    t_max = 0
    while True:
        t0 = time.monotonic_ns()
        for blk, ok in tin.poll(1200):
            lights.block(ok)
            if ok:
                got.append(blk)
        lights.update(tin.state())
        t_max = max(t_max, time.monotonic_ns() - t0)
        if want and len(got) >= len(want):
            break
        if stop_after and len(got) >= stop_after:
            break
        if supervisor.runtime.serial_bytes_available:
            sys.stdin.read(1)
            break
        if time.monotonic() > t_stat:
            t_stat += 10
            print(tin.stats(), "poll max %.0f ms" % (t_max / 1e6))
            t_max = 0
    tin.close()
    if not want or len(got) >= len(want):
        lights.done()
    print(tin.stats())
    with open(out, "wb") as f:
        f.write(zxtape.tap_bytes(got))
    print("wrote %d blocks to %s" % (len(got), out))
    if want:
        same = zxtape.tap_bytes(got) == zxtape.tap_bytes(want)
        print(
            "RESULT:",
            "IDENTICAL to %s" % compare if same else "DIFFERENT from %s" % compare,
        )
        if not same:
            lights.px.fill((255, 0, 0))
            lights.px.show()
    print("Done: you can stop the tape.")
    while True:  # keep the lights showing
        time.sleep(1)
