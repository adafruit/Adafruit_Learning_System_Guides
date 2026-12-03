# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-return-statements
"""Sound for the Home Hub (from the Metro ESP32-P4 demo's demo_sound.py):

Microphone  a USB microphone on the Metro's USB host port, read as a level and
            16 spectrum bands. Its buffers are made once and reused, so a
            reading allocates almost nothing (the FFT itself is the exception).
MeterView   the bars and the level bar, drawn in a box of any size. The Music
            tab shows one, fed from the music or the microphone.
"""

import array
import math
import time
import displayio
import vectorio
import ulab.numpy as np
from ulab.utils import spectrogram
import adafruit_usb_host_descriptors
from adafruit_display_shapes.roundrect import RoundRect
from tiles import GREY, TRACK, GREEN, YELLOW, RED, SMALL, text, mix

DB = 20 / math.log(10)  # DB * math.log(x) is x in decibels (there's no math.log10 here)
BANDS = 16

try:
    import usb_host_audio  # in Metro ESP32-P4 builds that have USB microphone support
except ImportError:
    usb_host_audio = None


class Analyzer:
    """Turns a buffer of 16-bit samples into (level, bands), both 0 to 1, with
    the scale adapting to the quietest and loudest sound heard lately. Shared
    by the microphone and the music player's tap."""

    MIN_RANGE = 25       # dB between "quiet" and "loud", at least

    def __init__(self, size, channels, rate, low_hz=60, high_hz=12000):
        self.size, self.channels = size, channels
        self.samples = array.array("h", [0] * (size * channels))
        raw = np.frombuffer(self.samples, dtype=np.int16)   # a view: sees every new read
        self.view = raw[::channels] if channels > 1 else raw   # the left channel
        self.mono = np.zeros(size, dtype=np.float)
        # A Hann window fades each recording in and out, which keeps one loud note
        # from smearing across the neighboring bands
        self.window = 0.5 - 0.5 * np.cos(np.arange(size) * (2 * math.pi / size))
        # Which spectrum bins go into each band: evenly spaced on a log scale
        bin_hz = rate / size
        high = min(high_hz, rate / 2 - bin_hz)
        edges, last = [], 0
        for i in range(BANDS + 1):
            hz = low_hz * (high / low_hz) ** (i / BANDS)
            last = max(last + 1, round(hz / bin_hz))
            edges.append(last)
        self.edges = tuple(edges)
        self.bands = [0.0] * BANDS
        self.peaks = [0.0] * BANDS
        self.level = 0.0
        self.quiet, self.loud = 40.0, 70.0           # dB range of the level, adapting
        self.band_quiet, self.band_loud = 60.0, 100.0  # and of the spectrum

    def analyze(self):
        """self.samples -> (self.level, self.bands)."""
        mono = self.mono
        mono[:] = 0
        mono += self.view                 # int16 -> float, in place
        mono -= np.mean(mono)
        # Level: RMS in dB, placed between the quietest and loudest heard lately
        loudness = DB * math.log(math.sqrt(float(np.mean(mono * mono))) + 1)
        self.quiet = min(self.quiet + 0.02, loudness)
        self.loud = max(self.loud - 0.02, loudness, self.quiet + self.MIN_RANGE)
        target = max(0.0, min(1.0, (loudness - self.quiet - 3) / (self.loud - self.quiet - 3)))
        self.level = max(target, self.level - 0.08)  # rise at once, fall gently
        # Spectrum: the strongest bin of each band, in dB, on its own range
        mono *= self.window
        spectrum = spectrogram(mono)      # the one call that still allocates
        peaks, edges = self.peaks, self.edges
        for i in range(BANDS):
            peaks[i] = DB * math.log(float(np.max(spectrum[edges[i]:edges[i + 1]])) + 1)
        self.band_quiet = min(self.band_quiet + 0.02, sorted(peaks)[BANDS // 4])
        self.band_loud = max(self.band_loud - 0.02, max(peaks), self.band_quiet + self.MIN_RANGE)
        span = self.band_loud - self.band_quiet - 6
        bands = self.bands
        for i in range(BANDS):
            target = max(0.0, min(1.0, (peaks[i] - self.band_quiet - 6) / span))
            bands[i] = max(target, bands[i] - 0.08)
        return self.level, bands


class Microphone:
    """A USB microphone (or a webcam's, or a USB audio adapter's).

    read() returns (level, bands) for the last few milliseconds of sound, or
    None when there's no microphone; it looks for one every couple of seconds."""

    FFT_SIZE = 512       # samples per reading; must be a power of two
    RATE = 16000         # asked for; the microphone's nearest rate is used
    SCAN_EVERY = 2       # seconds between looks for a microphone

    def __init__(self):
        self.mic = None
        self.name = None        # the microphone's product name, while one is streaming
        self.problem = None     # why there's no sound, if it isn't just "none plugged in"
        if usb_host_audio is None:
            self.problem = "This firmware has no usb_host_audio"
        self.next_scan = 0
        self.analyzer = None

    def connect(self):
        """Look for a microphone and start its stream. True if it's streaming."""
        device = adafruit_usb_host_descriptors.find_microphone()
        if device is None:
            return False
        formats = adafruit_usb_host_descriptors.find_microphone_formats(device)
        chosen = adafruit_usb_host_descriptors.choose_microphone_format(
            formats, sample_rate=self.RATE)
        rate = chosen.nearest_rate(self.RATE)
        device.set_configuration()
        # SET_INTERFACE to the format's alternate setting starts the stream, then
        # SET_CUR of the endpoint's sampling frequency picks the rate.
        device.ctrl_transfer(0x01, 11, chosen.alternate, chosen.interface, None)
        if chosen.rate_control:
            device.ctrl_transfer(0x22, 0x01, 0x0100, chosen.endpoint,
                                 rate.to_bytes(3, "little"))
        self.mic = usb_host_audio.USBIn(
            device, chosen.endpoint, sample_rate=rate, channel_count=chosen.channel_count,
            bit_depth=8 * chosen.bytes_per_sample, samples_signed=chosen.samples_signed,
            max_packet_size=chosen.max_packet_size)
        if self.mic.bits_per_sample != 16:
            self.stop()
            self.problem = "Needs a 16-bit microphone"
            return False
        self.analyzer = Analyzer(self.FFT_SIZE, chosen.channel_count, rate, 100, 7000)
        self.name = (device.product or "USB microphone").replace("\x00", "").strip()
        self.problem = None
        print(f"Microphone: {self.name}, {chosen.channel_count} channel(s) at {rate} Hz,",
              f"endpoint 0x{chosen.endpoint:02x}")
        return True

    def stop(self):
        """Stop the stream (it starts again on the next read)."""
        if self.mic is not None:
            try:
                self.mic.deinit()
            except Exception as e:  # pylint: disable=broad-except
                print("Microphone stop:", repr(e))
        self.mic = self.name = None
        self.next_scan = 0

    def read(self):
        """(level, bands) from a fresh recording, or None if there's no microphone."""
        if usb_host_audio is None:
            return None
        now = time.monotonic()
        try:
            if self.mic is None:
                if now < self.next_scan:
                    return None
                self.next_scan = now + self.SCAN_EVERY
                if not self.connect():
                    return None
            if not self.mic.streaming:
                print("Microphone unplugged")
                self.stop()
                self.next_scan = now + self.SCAN_EVERY
                return None
            samples = self.analyzer.samples
            count = self.mic.record(samples, len(samples))
        except Exception as e:  # pylint: disable=broad-except
            print("Microphone:", repr(e))
            self.stop()
            self.problem = "Microphone error (see console)"
            self.next_scan = now + 5
            return None
        if count < len(samples):
            return None
        return self.analyzer.analyze()


class MeterView(displayio.Group):
    """A spectrum (one bar per band, low notes on the left) over a level bar,
    drawn in a width x height box at (x, y)."""

    BAR_COLORS = (0x0A84FF, 0xBF5AF2, 0xE8628F, 0xF9A04B)  # low notes to high
    STEPS = 24  # bar heights are rounded to this many steps, so small changes don't redraw

    def __init__(self, x, y, width, height, bands=BANDS):
        super().__init__(x=x, y=y)
        self.count = bands
        self.bottom, self.bar_h = height - 46, height - 46 - 10
        pitch = width // self.count
        self.bar_w = pitch - 6
        self.bars, self.shown = [], [None] * self.count
        spans = len(self.BAR_COLORS) - 1
        for i in range(self.count):
            palette = displayio.Palette(1)
            at = i * spans / (self.count - 1)
            first = min(int(at), spans - 1)
            palette[0] = mix(self.BAR_COLORS[first], self.BAR_COLORS[first + 1], at - first)
            edge = vectorio.Rectangle(pixel_shader=palette, width=self.bar_w, height=4,
                                      x=i * pitch + 3, y=self.bottom - 4)
            self.append(edge)
            self.bars.append(edge)
        # Level bar: green, then yellow, then red as it gets louder
        self.level_w = width
        self.append(RoundRect(0, height - 20, self.level_w, 20, 10, fill=TRACK))
        self.level_color = displayio.Palette(1)
        self.level_color[0] = GREEN
        self.level_bar = vectorio.Rectangle(pixel_shader=self.level_color, width=1, height=20,
                                            x=0, y=height - 20)
        self.append(self.level_bar)
        self.level_shown = None
        self.caption = text("", SMALL, GREY, (0, 0), (0, self.bottom + 8))
        self.append(self.caption)

    def show(self, level, bands):
        """Draw a reading. level and each band: 0 to 1."""
        for i, edge in enumerate(self.bars):
            step = round(bands[i] * self.STEPS)
            if step != self.shown[i]:
                self.shown[i] = step
                edge.height = max(4, step * self.bar_h // self.STEPS)
                edge.y = self.bottom - edge.height
        step = round(level * 40)
        if step != self.level_shown:
            self.level_shown = step
            self.level_bar.width = max(1, step * self.level_w // 40)
            self.level_color[0] = GREEN if level < 0.6 else YELLOW if level < 0.85 else RED

    def idle(self):
        """No sound: flatten everything."""
        self.show(0.0, [0.0] * self.count)
