# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=attribute-defined-outside-init,too-many-branches,too-many-locals,too-many-statements
# pylint: disable=too-many-public-methods
"""The music player for the Home Hub: MP3s from the microSD card through the I2S
amp, with a 10-band EQ and a meter. The audio chain, the EQ planning and the
MP3 header reader are from Liz's Winamp code (reference/winamp/code.py):

    MP3Decoder -> Tap (for the meter) -> Mixer voice 0 -> EQ Filter -> I2SOut
                     tap click sounds -> Mixer voice 1 ---^

Player     the chain and the playlist; tick() from the main loop
MusicPage  the Music tab: library list, now playing, controls, meter, ring options
EqSheet    ten sliders, on/off, presets
"""

import array
import math
import os
import random
import time
import audiobusio
import audiocore
import audiofilters
import audiomixer
import audiomp3
import audiotap
import displayio
import synthio
import vectorio
from adafruit_display_shapes.roundrect import RoundRect
from tiles import (WHITE, GREY, TRACK, BLUE, GREEN, TILE_COLOR, SMALL, MEDIUM, Tile, text,
                   circle)
from hub_sound import Analyzer, MeterView
from hub_ring import RingPanel, Ring

BUTTON, BUTTON_ON = 0x3A3A3C, BLUE
ROW_HIGHLIGHT = 0x2C2C2E
MAX_LEVEL = 0.5          # mixer level at 100% volume
VIS_SIZE = 512           # samples per meter reading from the tap
CLICK_LEVEL = 0.6        # the tap-sound voice's level for clicks
MIN_ALARM_VOLUME = 0.1   # the timer alarm can't be turned down to silent
MIXER_BUFFER = 32768     # bytes; ~185 ms of 44.1 kHz stereo per buffer

# ---------- EQ (Liz's Winamp code) ----------
EQ_FREQS = (60, 170, 310, 600, 1000, 3000, 6000, 12000, 14000, 16000)
EQ_LABELS = ("60", "170", "310", "600", "1K", "3K", "6K", "12K", "14K", "16K")
EQ_Q = 1.0                # band width of a single band's filter; higher = narrower
EQ_MAX_FILTERS = 4        # most biquads the EQ may use: each one costs CPU on every sample
EQ_MERGE_DB = 1.0         # neighbouring bands within this many dB share one filter
EQ_CORRECTION_STEPS = 6   # passes that fit the filters' combined curve to the sliders
# Winamp's built-in presets (values 1..64, 33 = flat): (name, 10 bands)
EQ_PRESETS = (
    ("Flat", (33,) * 10),
    ("Rock", (45, 40, 23, 19, 26, 39, 47, 50, 50, 50)),
    ("Pop", (29, 40, 44, 45, 41, 30, 28, 28, 29, 29)),
    ("Dance", (48, 44, 36, 32, 32, 22, 20, 20, 32, 32)),
    ("Club", (33, 33, 38, 42, 42, 42, 38, 33, 33, 33)),
    ("Classical", (33, 33, 33, 33, 33, 33, 20, 20, 20, 16)),
    ("Full Bass", (48, 48, 48, 42, 35, 25, 18, 15, 14, 14)),
    ("Full Treble", (16, 16, 16, 25, 37, 50, 58, 58, 58, 60)),
    ("Bass & Treble", (44, 42, 33, 20, 24, 35, 46, 50, 52, 52)),
    ("Soft", (40, 35, 30, 28, 30, 39, 46, 48, 50, 52)),
    ("Live", (24, 33, 39, 41, 42, 42, 39, 37, 37, 36)),
    ("Small speakers", (40, 50, 41, 26, 28, 35, 40, 48, 53, 56)),
)
FILTER_MODES = {"peak": synthio.FilterMode.PEAKING_EQ, "low": synthio.FilterMode.LOW_SHELF,
                "high": synthio.FilterMode.HIGH_SHELF}


def preset_db(value):
    """A Winamp preset value (1..64, 33 flat) in dB (-12..+12)."""
    return (value - 33) * 12 / 32


def biquad_coefs(kind, f0, q, db, rate):
    """RBJ Audio EQ Cookbook biquad: (b0, b1, b2, a0, a1, a2). kind: "peak", "low" or "high"."""
    a = 10 ** (db / 40)
    w0 = 2 * math.pi * f0 / rate
    s, c = math.sin(w0), math.cos(w0)
    alpha = s / (2 * q)
    if kind == "peak":
        return (1 + alpha * a, -2 * c, 1 - alpha * a, 1 + alpha / a, -2 * c, 1 - alpha / a)
    sq = 2 * math.sqrt(a) * alpha
    if kind == "low":
        return (a * ((a + 1) - (a - 1) * c + sq), 2 * a * ((a - 1) - (a + 1) * c),
                a * ((a + 1) - (a - 1) * c - sq), (a + 1) + (a - 1) * c + sq,
                -2 * ((a - 1) + (a + 1) * c), (a + 1) + (a - 1) * c - sq)
    return (a * ((a + 1) + (a - 1) * c + sq), -2 * a * ((a - 1) + (a + 1) * c),
            a * ((a + 1) + (a - 1) * c - sq), (a + 1) - (a - 1) * c + sq,
            2 * ((a - 1) - (a + 1) * c), (a + 1) - (a - 1) * c - sq)


_band_trig = {}


def band_trig(rate):
    """cos/sin of w and 2w at each band centre, for this sample rate (cached)."""
    if rate not in _band_trig:
        t = []
        for f in EQ_FREQS:
            w = 2 * math.pi * f / rate
            t.append((math.cos(w), math.sin(w), math.cos(2 * w), math.sin(2 * w)))
        _band_trig[rate] = t
    return _band_trig[rate]


def magnitude_sq(p0, p1, p2, trig):
    c1, s1, c2, s2 = trig
    real = p0 + p1 * c1 + p2 * c2
    imag = p1 * s1 + p2 * s2
    return real * real + imag * imag


def response_db(coefs, trig):
    """A biquad's gain in dB at one frequency."""
    num = magnitude_sq(coefs[0], coefs[1], coefs[2], trig)
    den = magnitude_sq(coefs[3], coefs[4], coefs[5], trig)
    return 4.342944819 * math.log(num / den)  # 10 * log10


def bands_below_limit(rate):
    n = 0
    while n < len(EQ_FREQS) and EQ_FREQS[n] < rate * 0.45:
        n += 1
    return n


def group_spread(dbs, group):
    return max(dbs[k] for k in group) - min(dbs[k] for k in group)


def group_mean(dbs, group):
    return sum(dbs[k] for k in group) / len(group)


def group_bands(dbs, n):
    """Lists of neighbouring band indexes that will share one filter each."""
    groups = [[i] for i in range(n)]
    while len(groups) > 1:
        best = min(range(len(groups) - 1),
                   key=lambda k: group_spread(dbs, groups[k] + groups[k + 1]))
        n_active = sum(1 for g in groups if abs(group_mean(dbs, g)) >= 0.25)
        if (group_spread(dbs, groups[best] + groups[best + 1]) > EQ_MERGE_DB
                and n_active <= EQ_MAX_FILTERS):
            break
        groups[best:best + 2] = [groups[best] + groups[best + 1]]
    return groups


def group_filter(group, gain, n):
    """The filter for one group of bands: [kind, f0, Q, dB, bands]."""
    i, j = group[0], group[-1]
    if i == j:
        return ["peak", EQ_FREQS[i], EQ_Q, gain, group]
    if i == 0:  # run from the bottom band: low shelf, corner above the run
        above = EQ_FREQS[j + 1] if j + 1 < len(EQ_FREQS) else EQ_FREQS[j]
        return ["low", math.sqrt(EQ_FREQS[j] * above), 0.7071, gain, group]
    if j == n - 1:  # run to the top band: high shelf, corner below the run
        return ["high", math.sqrt(EQ_FREQS[i - 1] * EQ_FREQS[i]), 0.7071, gain, group]
    lo = math.sqrt(EQ_FREQS[i - 1] * EQ_FREQS[i])
    hi = math.sqrt(EQ_FREQS[j] * EQ_FREQS[j + 1])
    bw = 2 ** (math.log(hi / lo) / math.log(2))  # 2 ** octaves
    return ["peak", math.sqrt(lo * hi), math.sqrt(bw) / (bw - 1), gain, group]


def correct_gains(filters, dbs, n, rate):
    """Move each filter's gain toward the sliders it covers, a few times over."""
    trig = band_trig(rate)
    for _ in range(EQ_CORRECTION_STEPS):
        coefs = [biquad_coefs(k, f0, q, d, rate) for k, f0, q, d, _ in filters]
        got = [sum(response_db(c, trig[b]) for c in coefs) for b in range(n)]
        for flt in filters:
            err = sum(dbs[b] - got[b] for b in flt[4]) / len(flt[4])
            flt[3] = max(-18.0, min(18.0, flt[3] + 0.8 * err))


def plan_eq(dbs, rate):
    """Turn 10 slider settings into at most EQ_MAX_FILTERS biquads: [(kind, f0, Q, dB)]"""
    n = bands_below_limit(rate)
    filters = []
    for group in group_bands(dbs, n):
        gain = group_mean(dbs, group)
        if abs(gain) >= 0.25:
            filters.append(group_filter(group, gain, n))
    correct_gains(filters, dbs, n, rate)
    return [(k, f0, q, d) for k, f0, q, d, _ in filters if abs(d) >= 0.25]


# ---------- MP3 headers (Liz's Winamp code): duration, bitrate, rate ----------
BITRATES = (
    (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),  # MPEG1 layer III
    (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),      # MPEG2/2.5 layer III
)
SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def title_from_path(path):
    """'/sd/music/Artist_-_Song.mp3' -> 'Artist - Song'."""
    return path.rsplit("/", 1)[-1][:-4].replace("_", " ")


def read_mp3_start(path):
    size = os.stat(path)[6]
    with open(path, "rb") as f:
        head = f.read(10)
        start = 0
        if head[:3] == b"ID3":  # skip the tag block (album art etc.)
            start = 10 + ((head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9])
        f.seek(start)
        return size - start, f.read(4096)


def frame_header(buf, i):
    b1, b2 = buf[i + 1], buf[i + 2]
    version = (b1 >> 3) & 3  # 3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5
    if (b1 & 0xE6) != 0xE2 or version == 1 or not 0 < b2 >> 4 < 15 or (b2 >> 2) & 3 == 3:
        return None
    kbps = BITRATES[version != 3][b2 >> 4]
    rate = SAMPLE_RATES[version][(b2 >> 2) & 3]
    spf = 1152 if version == 3 else 576  # samples per frame
    nxt = i + spf // 8 * kbps * 1000 // rate + ((b2 >> 1) & 1)
    if nxt < len(buf) and buf[nxt] != 0xFF:  # no next frame where expected
        return None
    return version, kbps, rate, spf, (buf[i + 3] >> 6) != 3


def mp3_info(path):
    """(seconds, kbps, khz, stereo) read from the start of an MP3, or None."""
    audio_bytes, buf = read_mp3_start(path)
    i = buf.find(b"\xff")
    while 0 <= i < len(buf) - 48:
        header = frame_header(buf, i)
        if header is not None:
            version, kbps, rate, spf, stereo = header
            x = i + 4 + ((32 if stereo else 17) if version == 3 else (17 if stereo else 9))
            if buf[x:x + 4] in (b"Xing", b"Info") and buf[x + 7] & 1:
                seconds = int.from_bytes(buf[x + 8:x + 12], "big") * spf / rate
                kbps = int(audio_bytes * 8 / seconds / 1000 + 0.5) if seconds else kbps
            else:
                seconds = audio_bytes * 8 / (kbps * 1000)
            return int(seconds + 0.5), kbps, rate // 1000, stereo
        i = buf.find(b"\xff", i + 1)
    return None


def mmss(seconds):
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


CHIME_NOTES = ((1318.5, 0.0), (1046.5, 0.45))   # E6 then C6: (Hz, start in seconds)
CHIME_SECONDS = 2.0                               # loop length, most of it silence


def alarm_sample(fmt):
    """The kitchen timer's alarm in the mixer's format: a soft two-note chime
    (E6, C6) like a doorbell, each note ringing out over half a second with a
    touch of its octave for a bell-like tone, then quiet until the loop repeats
    two seconds later. A 5 ms attack keeps the start from clicking."""
    rate, channels = fmt
    note_len, attack = int(rate * 0.55), rate * 5 // 1000
    buf = array.array("h", bytes(2 * channels * int(rate * CHIME_SECONDS)))
    for hz, start in CHIME_NOTES:
        first = int(rate * start)
        for i in range(note_len):
            t = i / rate
            envelope = min(1.0, i / attack) * math.exp(-t * 6)     # ring out, fading
            value = int(9000 * envelope * (math.sin(2 * math.pi * hz * t)
                                           + 0.3 * math.sin(2 * math.pi * 2 * hz * t)))
            for channel in range(channels):
                buf[(first + i) * channels + channel] += value
    return audiocore.RawSample(buf, sample_rate=rate, channel_count=channels)


# ---------- The player ----------
class Player:
    """MP3 playback through I2S with a volume, a 10-band EQ, a tap for the meter
    and a second mixer voice for tap sounds. Formats: the mixer, tap and filter
    only accept audio in their own format, so they're rebuilt when a track's
    sample rate or channel count differs from the last one's."""

    def __init__(self, bit_clock, word_select, data, click_sounds=True):
        self.audio = None
        self.problem = None
        try:
            self.audio = audiobusio.I2SOut(bit_clock, word_select, data)
            print("I2S amp on", bit_clock, word_select, data)
        except Exception as e:  # pylint: disable=broad-except
            self.problem = f"No I2S audio: {e!r}"
            print(self.problem)
        self.decoder = None       # one MP3Decoder, reused for every track
        self.mixer = self.tap = self.effect = None
        self.fmt = None           # (sample rate, channels) the chain was built for
        self.filters = []         # [(kind, synthio.Biquad)] in the filter chain
        self.click_sample = None
        self.alarm_sample = None
        self.alarm_on = False     # the kitchen timer is ringing
        self.alarm_volume = 0.7   # 0.1 to 1; the Timer sheet's slider
        self.chime_until = 0      # when a preview chime ends
        self.click_sounds = click_sounds
        self.analyzer = None
        self.tracks = []          # paths
        self.titles = []
        self.info = {}            # path -> (seconds, kbps, khz, stereo) or None
        self.scan_next = 0        # next track whose header to read
        self.next_info = 0
        self.index = 0
        self.state = "stop"       # "play", "pause" or "stop"
        self.elapsed = 0.0
        self.last_tick = time.monotonic()
        self.volume = 0.6         # 0 to 1
        self.card_lost = False    # set when a track's file can't be opened
        self.loop = False         # start the list over when it ends
        self.shuffle = False      # pick the next track at random
        self.eq_db = [0.0] * 10
        self.eq_on = True
        self.preset = 0
        self.changed = True       # the page redraws when this is set
        if self.audio is not None:
            self.rebuild_chain((44100, 2))   # so tap sounds work before any music plays

    # -- the chain --
    def rebuild_chain(self, fmt):
        for part in (self.tap, self.effect, self.mixer):
            if part is not None:
                part.deinit()
        # A large mixer buffer: it's the audio in hand while something else blocks
        # the main loop (a JPEG decode for the slideshow, a chart fetch).
        self.mixer = audiomixer.Mixer(voice_count=2, sample_rate=fmt[0], channel_count=fmt[1],
                                      bits_per_sample=16, samples_signed=True,
                                      buffer_size=MIXER_BUFFER)
        self.tap = audiotap.Tap(capacity=0.1)
        self.effect = audiofilters.Filter(sample_rate=fmt[0], channel_count=fmt[1], mix=0.0)
        self.fmt = fmt
        self.filters = []
        self.analyzer = Analyzer(VIS_SIZE, fmt[1], fmt[0], 60, 12000)
        # A short click (a 1.5 kHz blip fading over 25 ms) in this format
        frames = fmt[0] * 25 // 1000
        buf = array.array("h", [0] * (frames * fmt[1]))
        for i in range(frames):
            value = int(9000 * math.sin(2 * math.pi * 1500 * i / fmt[0]) * (1 - i / frames) ** 2)
            for channel in range(fmt[1]):
                buf[i * fmt[1] + channel] = value
        self.click_sample = audiocore.RawSample(buf, sample_rate=fmt[0], channel_count=fmt[1])
        self.alarm_sample = alarm_sample(fmt)
        self.mixer.voice[1].level = CLICK_LEVEL
        self.effect.play(self.mixer)
        self.audio.play(self.effect)      # the mixer plays silence until a voice has sound
        self.apply_volume()
        self.apply_eq()
        if self.alarm_on:                 # a rebuild (a new track's format) cut it off
            self.mixer.voice[1].level = self.alarm_volume
            self.mixer.voice[1].play(self.alarm_sample, loop=True)
        print("Audio: %d Hz, %d channel(s)" % fmt)

    def alarm(self, on):
        """The kitchen timer's beep-beep, looped on the tap-sound voice until
        turned off. It plays over music without pausing it."""
        self.alarm_on = on
        if self.mixer is None:
            return
        if on:
            self.mixer.voice[1].level = self.alarm_volume
            self.mixer.voice[1].play(self.alarm_sample, loop=True)
        else:
            self.mixer.voice[1].stop()
            self.mixer.voice[1].level = CLICK_LEVEL

    def set_alarm_volume(self, volume):
        """The chime's level, applied at once if it's ringing."""
        self.alarm_volume = max(MIN_ALARM_VOLUME, min(1.0, volume))
        if self.alarm_on and self.mixer is not None:
            self.mixer.voice[1].level = self.alarm_volume

    def chime_once(self):
        """One chime at the current alarm volume (a preview from the slider)."""
        if self.mixer is None or self.alarm_on:
            return
        self.mixer.voice[1].level = self.alarm_volume
        self.mixer.voice[1].play(self.alarm_sample)
        self.chime_until = time.monotonic() + CHIME_SECONDS

    def apply_volume(self):
        if self.mixer is not None:
            self.mixer.voice[0].level = min(1.0, self.volume ** 2 * MAX_LEVEL)

    def set_volume(self, volume):
        self.volume = max(0.0, min(1.0, volume))
        self.apply_volume()
        self.changed = True

    def apply_eq(self):
        """Sliders -> filter chain."""
        if self.effect is None:
            return
        plan = plan_eq(self.eq_db, self.fmt[0]) if self.eq_on else []
        same = len(plan) == len(self.filters) and all(
            p[0] == k for p, (k, _) in zip(plan, self.filters))
        if plan and same:
            for (_, f0, q, db), (_, bq) in zip(plan, self.filters):
                bq.frequency = f0
                bq.Q = q
                bq.A = 10 ** (db / 40)
        else:
            self.filters = [(kind, synthio.Biquad(FILTER_MODES[kind], frequency=f0, Q=q,
                                                  A=10 ** (db / 40)))
                            for kind, f0, q, db in plan]
            self.effect.filter = tuple(bq for _, bq in self.filters) if self.filters else None
        self.effect.mix = 1.0 if plan else 0.0
        print("EQ %s: %d filter(s)" % ("on" if self.eq_on else "off", len(plan)))

    def set_eq(self, band, db):
        self.eq_db[band] = max(-12.0, min(12.0, db))
        self.preset = -1

    def load_preset(self, number):
        self.preset = number % len(EQ_PRESETS)
        self.eq_db = [preset_db(v) for v in EQ_PRESETS[self.preset][1]]
        self.apply_eq()
        return EQ_PRESETS[self.preset][0]

    def click(self):
        """A short click through the amp (when music isn't paused)."""
        if (self.click_sounds and self.mixer is not None
                and not self.mixer.voice[1].playing):
            self.mixer.voice[1].play(self.click_sample)

    # -- the playlist --
    def scan(self, paths):
        """A new track list (after a rescan or a remount of the card). The MP3
        decoder is dropped too: it keeps the current track's file open, and a
        file from a filesystem that has since been unmounted makes every later
        open fail with EINVAL."""
        self.stop()
        if self.decoder is not None:
            try:
                self.decoder.file.close()
            except Exception:  # pylint: disable=broad-except
                pass
            self.decoder = None
        self.tracks = list(paths)
        self.titles = [title_from_path(p) for p in self.tracks]
        self.info = {}
        self.scan_next = 0
        self.index = 0
        self.changed = True
        return len(self.tracks)

    def read_info(self, index):
        path = self.tracks[index]
        if path in self.info:
            return
        try:
            self.info[path] = mp3_info(path)
        except OSError as err:
            print("Can't read %s: %s" % (path, err))
            self.info[path] = None
        self.changed = True

    def duration(self, index=None):
        """Seconds of a track, or 0 if not known (yet)."""
        if not self.tracks:
            return 0
        data = self.info.get(self.tracks[self.index if index is None else index])
        return data[0] if data else 0

    # -- playback --
    def play(self, index):
        if not self.tracks or self.audio is None:
            return False
        self.index = index % len(self.tracks)
        path = self.tracks[self.index]
        self.read_info(self.index)
        self.stop_voice()
        try:
            if self.decoder is None:
                self.decoder = audiomp3.MP3Decoder(path)
            else:
                self.decoder.file.close()  # the previous track's file
                self.decoder.open(path)
            fmt = (self.decoder.sample_rate, self.decoder.channel_count)
            if fmt != self.fmt:
                self.rebuild_chain(fmt)
            self.tap.play(self.decoder)
            self.mixer.voice[0].play(self.tap)
            if self.audio.paused:
                self.audio.resume()
        except (OSError, ValueError, RuntimeError) as err:
            print("Can't play %s: %s" % (path, err))
            self.problem = f"Can't play {title_from_path(path)[:30]}: {err}"
            self.state = "stop"
            self.changed = True
            if isinstance(err, OSError):
                self.card_lost = True   # code.py remounts the card
            return False
        print("Playing:", path)
        self.problem = None
        self.state, self.elapsed = "play", 0.0
        self.last_tick = time.monotonic()
        self.changed = True
        return True

    def stop_voice(self):
        if self.tap is not None:
            self.tap.stop()
        if self.mixer is not None:
            self.mixer.voice[0].stop()

    def stop(self):
        if self.audio is not None and self.audio.paused:
            self.audio.resume()
        self.stop_voice()
        self.state, self.elapsed = "stop", 0.0
        self.changed = True

    def toggle(self):
        """Play/pause button. Pausing stops the music's mixer voice rather than
        the whole I2S output, so tap clicks (the other voice) keep working; the
        chain is pull-based, so the decoder waits where it is until the voice
        plays the tap again."""
        if self.state == "play":
            self.mixer.voice[0].stop()
            self.state = "pause"
        elif self.state == "pause":
            self.mixer.voice[0].play(self.tap)
            self.state = "play"
            self.last_tick = time.monotonic()
        else:
            self.play(self.index)
        self.changed = True

    def next_index(self, delta):
        """The track after (or before) the current one: random when shuffling."""
        n = len(self.tracks)
        if self.shuffle and n > 1:
            return (self.index + random.randrange(1, n)) % n   # anything but this one
        return (self.index + delta) % n

    def step(self, delta):
        if self.tracks:
            if self.state == "stop":
                self.index = self.next_index(delta)
                self.changed = True
            else:
                self.play(self.next_index(delta))

    @property
    def position(self):
        """Fraction of the current track played, or None."""
        secs = self.duration()
        return min(1.0, self.elapsed / secs) if secs and self.state != "stop" else None

    def tick(self):
        """Call often from the main loop: elapsed time, end of track, one header read."""
        now = time.monotonic()
        if self.chime_until and now >= self.chime_until:     # a preview chime has ended
            self.chime_until = 0
            if not self.alarm_on and self.mixer is not None:
                self.mixer.voice[1].level = CLICK_LEVEL
        if self.state == "play":
            self.elapsed += now - self.last_tick
            if not self.tap.playing:  # the file has finished (a tap plays silence after)
                if self.shuffle or self.loop or self.index < len(self.tracks) - 1:
                    self.play(self.next_index(1))
                else:
                    self.stop()
        self.last_tick = now
        # Fill in one track's header at a time; while music plays, only every half
        # second so we don't compete with the decoder for the SD card
        # Fill in one track's header at a time - only while nothing plays, so the
        # card is never read from two places at once (the decoder streams from it)
        if self.scan_next < len(self.tracks) and self.state != "play":
            self.read_info(self.scan_next)
            self.scan_next += 1

    def read_meter(self):
        """(level, bands) of the music playing now, or None if nothing new."""
        if self.state != "play" or self.tap is None:
            return None
        samples = self.analyzer.samples
        if self.tap.available < len(samples):
            return None
        self.tap.readinto(samples)
        self.tap.clear()  # drop older audio so the next frame shows what's playing now
        return self.analyzer.analyze()


# ---------- The Music tab ----------
class MusicPage(Tile):
    """The Music tab, as one big tile: the library on the left; now playing,
    the controls and the meter on the right. The ring's options for the meter
    sit under the meter."""

    SHOW_NAME = False
    ROW_H = 56
    LIST_TOP = 64

    def __init__(self, player, ring, microphone):
        super().__init__("Music")
        self.player, self.ring, self.microphone = player, ring, microphone
        self.source = "music"         # or "mic": what the meter listens to
        self.on_eq = None             # called when the EQ button is tapped
        self.drag_mode = None
        self.scroll = 0               # first row shown
        self.y0 = self.scroll0 = 0
        self.shown = None             # what the list last drew, to skip redraws

    def resize(self, width, height):
        self.width, self.height = width, height
        self.bg = None
        left_w = 580
        right_x, right_w = left_w + 20, width - left_w - 20
        # Library
        self.append(RoundRect(0, 0, left_w, height, 28, fill=TILE_COLOR))
        self.append(text("Library", SMALL, WHITE, (0, 0), (24, 24)))
        self.toggles = []   # (flag name, box, x, w) - small pills after the title
        x = 130
        for flag, caption, w in (("loop", "Loop", 90), ("shuffle", "Shuffle", 110)):
            box = RoundRect(x, 12, w, 44, 22, fill=BUTTON)
            self.append(box)
            self.append(text(caption, SMALL, WHITE, (0.5, 0.5), (x + w // 2, 34)))
            self.toggles.append((flag, box, x, w))
            x += w + 12
        self.count_label = text("", SMALL, GREY, (1.0, 0), (left_w - 24, 24))
        self.append(self.count_label)
        self.rows = (height - self.LIST_TOP - 12) // self.ROW_H
        self.row_mark = RoundRect(12, self.LIST_TOP, left_w - 24, self.ROW_H - 4, 16,
                                  fill=ROW_HIGHLIGHT)
        self.row_mark.hidden = True
        self.append(self.row_mark)
        self.row_titles, self.row_times = [], []
        for i in range(self.rows):
            y = self.LIST_TOP + i * self.ROW_H + 14
            title = text("", SMALL, WHITE, (0, 0), (28, y))
            when = text("", SMALL, GREY, (1.0, 0), (left_w - 28, y))
            self.append(title)
            self.append(when)
            self.row_titles.append(title)
            self.row_times.append(when)
        self.list_note = text("", SMALL, GREY, (0.5, 0.5), (left_w // 2, height // 2))
        self.append(self.list_note)
        # Now playing
        now_h = 296
        self.now = displayio.Group(x=right_x, y=0)
        self.append(self.now)
        self.now.append(RoundRect(0, 0, right_w, now_h, 28, fill=TILE_COLOR))
        self.track_title = text("", MEDIUM, WHITE, (0, 0), (24, 24))
        self.track_info = text("", SMALL, GREY, (0, 0), (24, 86))
        self.now.append(self.track_title)
        self.now.append(self.track_info)
        self.bar_x, self.bar_w, self.bar_y = 24, right_w - 48, 130
        self.now.append(RoundRect(self.bar_x, self.bar_y - 6, self.bar_w, 12, 6, fill=TRACK))
        self.bar_color = displayio.Palette(1)
        self.bar_color[0] = WHITE
        self.bar_fill = vectorio.Rectangle(pixel_shader=self.bar_color, width=1, height=12,
                                           x=self.bar_x, y=self.bar_y - 6)
        self.now.append(self.bar_fill)
        self.time_label = text("0:00", SMALL, GREY, (0, 0), (24, 148))
        self.length_label = text("", SMALL, GREY, (1.0, 0), (right_w - 24, 148))
        self.now.append(self.time_label)
        self.now.append(self.length_label)
        self.buttons = []  # (action, x, y, w, h, label)
        self.button_y, self.button_h = 186, 60
        x = 24
        for action, caption, w in (("prev", "|<", 100), ("toggle", ">", 150), ("next", ">|", 100)):
            box = RoundRect(x, self.button_y, w, self.button_h, 28, fill=BUTTON)
            label = text(caption, MEDIUM, WHITE, (0.5, 0.5),
                         (x + w // 2, self.button_y + self.button_h // 2))
            self.now.append(box)
            self.now.append(label)
            self.buttons.append((action, x, w, label))
            x += w + 14
        eq_w = 120
        eq_x = right_w - 24 - eq_w
        self.now.append(RoundRect(eq_x, self.button_y, eq_w, self.button_h, 28, fill=BUTTON))
        self.now.append(text("EQ", MEDIUM, WHITE, (0.5, 0.5),
                             (eq_x + eq_w // 2, self.button_y + self.button_h // 2)))
        self.buttons.append(("eq", eq_x, eq_w, None))
        self.play_label = self.buttons[1][3]
        # Volume
        self.vol_y = now_h - 26
        self.now.append(text("Vol", SMALL, GREY, (0, 0.5), (24, self.vol_y)))
        self.vol_left, self.vol_right = 90, right_w - 34
        self.now.append(RoundRect(self.vol_left - 8, self.vol_y - 6,
                                  self.vol_right - self.vol_left + 16, 12, 6, fill=TRACK))
        self.vol_color = displayio.Palette(1)
        self.vol_color[0] = GREEN
        self.vol_fill = vectorio.Rectangle(pixel_shader=self.vol_color, width=1, height=12,
                                           x=self.vol_left - 8, y=self.vol_y - 6)
        self.now.append(self.vol_fill)
        self.vol_knob = circle(16, self.vol_left, self.vol_y, WHITE)
        self.now.append(self.vol_knob)
        # Meter
        self.meter_y = now_h + 20
        meter_h = height - self.meter_y
        self.meter_box = displayio.Group(x=right_x, y=self.meter_y)
        self.append(self.meter_box)
        self.meter_box.append(RoundRect(0, 0, right_w, meter_h, 28, fill=TILE_COLOR))
        self.meter_box.append(text("Meter", SMALL, WHITE, (0, 0), (24, 24)))
        self.meter_status = text("", SMALL, GREY, (1.0, 0), (right_w - 24, 24))
        self.meter_box.append(self.meter_status)
        self.meter = MeterView(24, 52, right_w - 48, 88)
        self.meter_box.append(self.meter)
        # Ring options: off, or how the Sound Meter mode shows the music
        styles = (("none", "Ring off"),) + Ring.METER_STYLES
        self.panel_y = 146
        self.panel = RingPanel(self.ring, 0, self.panel_y, right_w, meter_h - self.panel_y,
                               styles, swatches=True, slider=False, columns=4,
                               meter_styles=True, compact=True)
        self.meter_box.append(self.panel)
        self.meter.idle()
        self.refresh()

    def highlight(self, on):
        """The page has no single background to tint."""

    # -- drawing --
    def refresh(self):
        """Redraw everything from the player's state."""
        p = self.player
        n = len(p.tracks)
        self.count_label.text = f"{n} track{'s' if n != 1 else ''}" if n else ""
        for flag, box, _, _ in self.toggles:
            box.fill = BUTTON_ON if getattr(p, flag) else BUTTON
        if p.problem and not n:
            self.list_note.text = p.problem[:40]
        else:
            self.list_note.text = "" if n else "No MP3s in /sd/music"
        self.draw_list()
        if n:
            self.track_title.text = p.titles[p.index][:30]
            data = p.info.get(p.tracks[p.index])
            parts = [f"{p.index + 1} of {n}"]
            if data:
                parts += [f"{data[1]} kbps", f"{data[2]} kHz", "stereo" if data[3] else "mono"]
            if p.state == "pause":
                parts.append("paused")
            if p.problem:
                parts = [p.problem[:50]]
            self.track_info.text = "  -  ".join(parts)
            self.length_label.text = mmss(p.duration()) if p.duration() else "--:--"
        else:
            self.track_title.text = "Nothing to play"
            self.track_info.text = p.problem[:50] if p.problem else "Put MP3 files in /sd/music"
            self.length_label.text = ""
        self.play_label.text = "||" if p.state == "play" else ">"
        self.vol_knob.x = self.vol_left + round((self.vol_right - self.vol_left) * p.volume)
        self.vol_fill.width = max(1, self.vol_knob.x - (self.vol_left - 8))
        self.show_progress()
        p.changed = False

    def draw_list(self):
        p = self.player
        n = len(p.tracks)
        self.scroll = max(0, min(self.scroll, n - self.rows))
        key = (self.scroll, p.index, p.state == "stop", p.scan_next)
        if key == self.shown:
            return
        self.shown = key
        for i in range(self.rows):
            track = self.scroll + i
            if track < n:
                self.row_titles[i].text = f"{track + 1}.  {p.titles[track]}"[:40]
                secs = p.duration(track)
                self.row_times[i].text = mmss(secs) if secs else ""
                self.row_titles[i].color = BLUE if track == p.index else WHITE
            else:
                self.row_titles[i].text = self.row_times[i].text = ""
        on_screen = self.scroll <= p.index < self.scroll + self.rows
        self.row_mark.hidden = not (on_screen and n)
        if on_screen:
            self.row_mark.y = self.LIST_TOP + (p.index - self.scroll) * self.ROW_H

    def show_progress(self):
        p = self.player
        at = p.position
        self.bar_fill.width = max(1, round(self.bar_w * (at or 0)))
        self.time_label.text = mmss(p.elapsed) if p.state != "stop" else "0:00"

    def show_meter(self, reading, status):
        if reading:
            self.meter.show(*reading)
        else:
            self.meter.idle()
        self.set_meter_status(status)

    def set_meter_status(self, status):
        if self.meter_status.text != status:
            self.meter_status.text = status

    def tick(self):
        """Once per screen refresh while the tab shows: progress and any changes."""
        if self.player.changed:
            self.refresh()
        else:
            self.show_progress()
            self.draw_list()

    # -- touch --
    def press(self, point):
        x, y = point
        self.drag_mode = None
        if x < 580 and y >= self.LIST_TOP:
            self.drag_mode, self.y0, self.scroll0 = "list", y, self.scroll
            return True
        nx, ny = x - self.now.x, y - self.now.y
        if 0 <= nx < self.now_width() and abs(ny - self.vol_y) < 34 and nx >= self.vol_left - 30:
            self.drag_mode = "volume"
            self.drag(point)
            return True
        return False

    def now_width(self):
        return self.width - 600

    def drag(self, point):
        x, y = point
        if self.drag_mode == "list":
            self.scroll = self.scroll0 + round((self.y0 - y) / self.ROW_H)
            self.draw_list()
        elif self.drag_mode == "volume":
            nx = x - self.now.x
            self.player.set_volume((nx - self.vol_left) / (self.vol_right - self.vol_left))
            self.refresh()

    def release(self, point):
        x, y = point
        mode, self.drag_mode = self.drag_mode, None
        p = self.player
        if mode == "list":
            if abs(y - self.y0) < 18:   # a tap on a row, not a scroll
                row = (y - self.LIST_TOP) // self.ROW_H
                track = self.scroll + row
                if 0 <= row < self.rows and track < len(p.tracks):
                    p.play(track)
                    self.refresh()
            return
        if mode == "volume":
            return
        if x < 580 and y < self.LIST_TOP:   # the Loop / Shuffle pills
            for flag, _, bx, bw in self.toggles:
                if bx <= x < bx + bw:
                    setattr(p, flag, not getattr(p, flag))
                    print("Music:", flag, "on" if getattr(p, flag) else "off")
                    self.refresh()
            return
        nx, ny = x - self.now.x, y - self.now.y
        if 0 <= nx < self.now_width() and self.button_y <= ny < self.button_y + self.button_h:
            for action, bx, bw, _ in self.buttons:
                if bx <= nx < bx + bw:
                    if action == "prev":
                        p.step(-1)
                    elif action == "next":
                        p.step(1)
                    elif action == "toggle":
                        p.toggle()
                    elif action == "eq" and self.on_eq:
                        self.on_eq()  # pylint: disable=not-callable
                    self.refresh()
                    return
        mx, my = x - self.meter_box.x, y - self.meter_box.y
        if 0 <= mx < self.now_width() and 0 <= my < self.panel_y:
            self.source = "mic" if self.source == "music" else "music"
            print("Meter source:", self.source)
            return
        if 0 <= mx < self.now_width() and my >= self.panel_y:
            self.panel.release((mx - self.panel.x, my - self.panel.y))


# ---------- EQ sheet ----------
class EqSheet(displayio.Group):
    """Ten sliders (60 Hz to 16 kHz, -12 to +12 dB), on/off, flat and presets."""

    TOP, BOTTOM = 190, 560   # travel of the knobs

    def __init__(self, player, width, height, make_frame):  # pylint: disable=unused-argument
        super().__init__()
        self.player = player
        frame, self.hint = make_frame("Equalizer")
        self.append(frame)
        self.hint.text = "drag the sliders  -  pull down from the top to close"
        self.hint.anchor_point = (1.0, -1.0)          # under the buttons, right-aligned,
        self.hint.anchored_position = (width - 30, 134)   # clear of the title and the buttons
        self.width = width
        self.buttons = []   # (action, x, w)
        x = width - 30
        for action, caption, w in (("preset", "Preset >", 170), ("flat", "Flat", 110),
                                   ("on", "On", 110)):
            x -= w
            box = RoundRect(x, 44, w, 56, 28, fill=BUTTON)
            self.append(box)
            self.append(text(caption, SMALL, WHITE, (0.5, 0.5), (x + w // 2, 72)))
            self.buttons.append((action, x, w, box))
            x -= 14
        self.on_box = self.buttons[2][3]
        self.preset_label = text("", SMALL, GREY, (0, 0), (30, 112))
        self.append(self.preset_label)
        self.pitch = (width - 60) // 10
        self.knobs, self.values, self.fills = [], [], []
        self.fill_color = displayio.Palette(1)
        self.fill_color[0] = BLUE
        for i in range(10):
            cx = 30 + self.pitch * i + self.pitch // 2
            self.append(RoundRect(cx - 8, self.TOP - 8, 16, self.BOTTOM - self.TOP + 16, 8,
                                  fill=TRACK))
            self.append(vectorio.Rectangle(pixel_shader=self.fill_color, width=self.pitch - 40,
                                           height=2, x=cx - (self.pitch - 40) // 2,
                                           y=(self.TOP + self.BOTTOM) // 2))
            fill = vectorio.Rectangle(pixel_shader=self.fill_color, width=16, height=1,
                                      x=cx - 8, y=self.TOP)
            self.append(fill)
            self.fills.append(fill)
            knob = circle(22, cx, self.BOTTOM, WHITE)
            self.append(knob)
            self.knobs.append(knob)
            value = text("", SMALL, WHITE, (0.5, 0), (cx, self.TOP - 50))
            self.append(value)
            self.values.append(value)
            self.append(text(EQ_LABELS[i], SMALL, GREY, (0.5, 0), (cx, self.BOTTOM + 36)))
        self.dragging = None
        self.show()

    def show(self):
        p = self.player
        for i, db in enumerate(p.eq_db):
            y = round(self.BOTTOM - (db + 12) / 24 * (self.BOTTOM - self.TOP))
            self.knobs[i].y = y
            mid = (self.TOP + self.BOTTOM) // 2
            fill = self.fills[i]
            fill.y, fill.height = (min(y, mid), max(1, abs(mid - y)))
            self.values[i].text = f"{db:+.0f}" if abs(db) >= 0.5 else "0"
            self.values[i].color = WHITE if p.eq_on else GREY
        self.fill_color[0] = BLUE if p.eq_on else TRACK
        self.on_box.fill = BUTTON_ON if p.eq_on else BUTTON
        name = EQ_PRESETS[p.preset][0] if p.preset >= 0 else "Custom"
        self.preset_label.text = f"{name}  -  {'on' if p.eq_on else 'off'}"

    def band_at(self, x, y):
        if not self.TOP - 40 <= y <= self.BOTTOM + 40:
            return None
        band = (x - 30) // self.pitch
        return band if 0 <= band < 10 else None

    def press(self, point):
        self.dragging = self.band_at(*point)
        if self.dragging is not None:
            self.drag(point)
        return self.dragging is not None

    def drag(self, point):
        if self.dragging is None:
            return
        y = max(self.TOP, min(self.BOTTOM, point[1]))
        db = (self.BOTTOM - y) / (self.BOTTOM - self.TOP) * 24 - 12
        self.player.set_eq(self.dragging, round(db * 2) / 2)
        self.show()

    def release(self, point):  # pylint: disable=unused-argument
        if self.dragging is not None:
            self.dragging = None
            self.player.apply_eq()
            self.show()

    def tap(self, point):
        x, y = point
        p = self.player
        if 40 <= y < 110:
            for action, bx, w, _ in self.buttons:
                if bx <= x < bx + w:
                    if action == "on":
                        p.eq_on = not p.eq_on
                        p.apply_eq()
                    elif action == "flat":
                        p.load_preset(0)
                    elif action == "preset":
                        print("EQ preset:", p.load_preset(p.preset + 1))
                    self.show()
                    return
