# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""A USB microphone recorder with waveform visualizer, for the Fruit Jam.

Fruit Jam with a 2.8" 320x240 ILI9341 TFT and its TSC2007 resistive touch
controller, a USB microphone (or a webcam with a microphone) on a USB host
port and a microSD card in the Fruit Jam's slot.

Tap the screen to start recording and tap again to stop. The recording is
saved as a WAV file in /sd/recordings. Between recordings the waveform keeps
showing the microphone in grey; what is recorded is drawn in green.

To see refreshed files on a computer the Fruit Jam is connected to: first
eject the SD card drive, then press the Sync SD button in the lower left of
the screen. The SD card drive will re-connect to the computer after a few
seconds with the latest files listed. The card stays mounted only while
code.py runs after that: once it stops or reloads, press the reset button to
mount the card again.

The recording is written to the card while it records, so its length is
limited only by the card's free space (and a WAV file's 4 GB).

Wiring: the TFT's SCK and MOSI on the Fruit Jam's SPI pins, CS on D6, D/C on
D7, reset on A1 and backlight on D10. The TSC2007 is on the I2C bus (0x48)
with its IRQ on A2.
"""

import array
import gc
import math
import os
import struct
import time

import adafruit_ili9341
import adafruit_tsc2007
import adafruit_usb_host_descriptors
import audiotap
import bitmaptools
import board
import busio
import digitalio
import displayio
import fourwire
import storage
import supervisor
import terminalio
import usb_host_audio
import vectorio
from audiofilewriter import AudioFileWriter

# _audiograph.armv7emsp.mpy: `import` loads it on the Fruit Jam. Its source
# and build script are in
# Adafruit_Metro_ESP32-P4/USB_Microphone_Recorder/turbo_source_files/recorder_app.
import _audiograph

# pylint: disable=too-many-lines, too-many-locals, too-many-branches, too-many-statements
# pylint: disable=too-many-nested-blocks, attribute-defined-outside-init

CURSOR = 5  # palette index of the sweep cursor, after _audiograph's first five
WAVE_PALETTE_SIZE = 8  # _audiograph's MONITOR_WAVE and MONITOR_RMS are 6 and 7

# Recording.
SD_MOUNT = "/sd"
RECORD_DIRECTORY = SD_MOUNT + "/recordings"
# The computer caches the SD card's drive and doesn't see files the board
# writes. The Sync SD button unmounts the card, which makes its USB drive report
# "medium not present", so the computer drops the drive; mounting it again
# brings it back with the new files. It has to stay out long enough for the
# computer's media poll to see it (Linux polls every 2 s).
SD_EJECT_MS = 3000
# Audio waits in RAM for its turn to be written to the card. The card now and
# then takes much longer than usual for a write; this rides that out.
BUFFER_SECONDS = 4
SD_BLOCK = 512
# Bytes written to the card at a time while recording, in whole SD blocks. The
# code waits for each write, so a smaller write keeps the display smoother.
WRITE_CHUNK = 16 * 1024
SAVE_WRITES_PER_FRAME = 4  # writes per frame to empty the buffer after a stop
# Space left free on the card when recording until it's full.
CARD_RESERVE = 1024 * 1024
# A WAV file's sizes are 32-bit, and a FAT file is less than 4 GiB.
MAX_WAV_BYTES = 0xFFFFFFFF

# The TFT and its touch controller.
TFT_CS = board.D6
TFT_DC = board.D7
TFT_RESET = board.A1
TFT_BACKLIGHT = board.D10
TFT_BAUDRATE = 40_000_000  # gives 37.5 MHz; a full-screen refresh takes about 45 ms
TOUCH_IRQ = board.A2
TOUCH_I2C_FREQUENCY = 400_000
# Raw TSC2007 readings at the screen's edges. Its x runs down the screen and
# its y across it.
RAW_X_TOP, RAW_X_BOTTOM = 3811, 199  # raw x at screen y = 0 and 240
RAW_Y_LEFT, RAW_Y_RIGHT = 263, 3737  # raw y at screen x = 0 and 320
MIN_PRESSURE = 50  # lighter readings (a finger landing) have wrong positions
# The IRQ pin blips high just after each reading: a touch has ended once the
# pin has stayed high this long.
RELEASE_MS = 50
TAP_LOCKOUT_MS = 400  # ignore a second tap this soon after the first

STOPPED = 0
RECORDING = 1
SAVING = 2

# True shows the dropout count at the right of the status bar, for testing.
DEBUG_UI = False

SCREEN_WIDTH = 320
SCREEN_HEIGHT = 240
CLOCK_TEXT = 2  # the clock's 12x24 pixel characters; all other text is 6x12
TOOLBAR_HEIGHT = 34
RULER_Y = TOOLBAR_HEIGHT
RULER_HEIGHT = 14
TRACK_Y = RULER_Y + RULER_HEIGHT
# The status bar at the bottom: the Sync SD button and two lines of text.
STATUS_Y = 206
AMPLITUDE_WIDTH = 20
WAVE_X = AMPLITUDE_WIDTH
WAVE_HEIGHT = STATUS_Y - TRACK_Y - 4
CHANNEL_GAP = 4
# The Sync SD button, at the left of the status bar.
SYNC_X = 4
SYNC_WIDTH = 64
SYNC_HEIGHT = 28
SYNC_Y = STATUS_Y + (SCREEN_HEIGHT - STATUS_Y - SYNC_HEIGHT) // 2
# Taps this far above it or right of it still count, as do taps between it and
# the screen's left and bottom edges.
SYNC_PADDING = 10
COLUMNS_PER_SECOND = 50
# A whole number of seconds, so that each page's ruler labels are whole seconds.
PAGE_COLUMNS = SCREEN_WIDTH - WAVE_X  # 300 columns, 6 seconds a page
# At the right edge the waveform starts again at the left.
WIPE_PAGE = False
# Blank columns kept ahead of the sweep cursor, so that the newest audio is
# always drawn next to blank space rather than the previous pass.
BLANK_AHEAD_COLUMNS = 15
ERASE_COLUMNS = 16  # old page columns wiped per refresh with WIPE_PAGE
# Columns per fill of the wipe. Background tasks, which move the microphone's
# audio along, don't run during one call.
ERASE_BLIT_COLUMNS = 8
FRAME_MS = 33  # at most about 30 refreshes a second
# The status bar's two lines of text, right of the Sync SD button.
TEXT_X = SYNC_X + SYNC_WIDTH + 6
HINT_LENGTH = 19  # characters; the format is at the right of the same line
INFO_LENGTH = 35 if DEBUG_UI else 40
METER_X = 196
METER_WIDTH = 120
METER_BAR_HEIGHT = 7  # each of two; a single channel's bar is taller
MONO_BAR_HEIGHT = 16
METER_BAR_GAP = 2
METER_DB = 60  # the meter shows -60 dB to 0 dB
METER_LABEL_DB = 20  # a label every this many dB
PEAK_HOLD_MS = 1500
# The meter is redrawn every this many frames, so that the waveform's columns
# get most of the refreshes.
METER_FRAMES = 3
DB_PER_LOG = 20 / math.log(10)  # this build's math has no log10
SAMPLE_RATE = 48000  # the nearest rate the microphone supports is used
# Frames the microphone hands on at a time. About two of these wait between the
# microphone and the tap, which rides out the pauses of the display and the
# card without silence. Larger is safer and only adds latency: 1024 is 21 ms
# at 48 kHz.
MIC_BUFFER_FRAMES = 1024

# Theme colors: slate grey around a darker waveform, with light text.
TOOLBAR_COLOUR = 0x535B68
RULER_COLOUR = 0x626B79
TRACK_BACKGROUND = 0x434A56
TEXT_COLOUR = 0xF2F4F7
MUTED_COLOUR = 0xC2C8D1
WAVE_BACKGROUND = 0x343A44
WAVE_COLOUR = 0x34D27A  # green while recording
RMS_COLOUR = 0xA6F2C4
MONITOR_WAVE_COLOUR = 0x6C7480  # dim grey while not recording
MONITOR_RMS_COLOUR = 0x8C949F
CLIP_COLOUR = 0xFF4A4A
CURSOR_COLOUR = 0xF2F4F7
RECORD_COLOUR = 0xFF4A4A
STOPPED_COLOUR = 0xAEB5C0
SAVING_COLOUR = 0xD89418
BUTTON_COLOUR = 0x737C8A
BUTTON_BORDER = 0xA4ACB8
METER_UNLIT = 0x3E4550
METER_PEAK = 0xF2F4F7
METER_RAMP = ((0.0, 0x20B040), (0.7, 0x40D860), (0.85, 0xF0D030), (1.0, 0xFF4A4A))

FONT = terminalio.FONT
GLYPH_WIDTH, GLYPH_HEIGHT = FONT.get_bounding_box()[:2]
DIGIT_TILES = [FONT.get_glyph(ord("0") + d).tile_index for d in range(10)]


def ticks_diff(end, start):
    """end - start in ms. supervisor.ticks_ms() wraps at 2**29, 65 s after boot the first time."""
    return ((end - start + 0x10000000) & 0x1FFFFFFF) - 0x10000000


def solid(colour):
    palette = displayio.Palette(1)
    palette[0] = colour
    return palette


def rectangle(colour, x, y, width, height):
    return vectorio.Rectangle(
        pixel_shader=solid(colour), x=x, y=y, width=width, height=height
    )


def make_text(string, colour, scale, x, y, length=None):
    shader = displayio.Palette(2)
    shader.make_transparent(0)
    shader[1] = colour
    grid = displayio.TileGrid(
        FONT.bitmap,
        pixel_shader=shader,
        width=length or len(string),
        height=1,
        tile_width=GLYPH_WIDTH,
        tile_height=GLYPH_HEIGHT,
    )
    set_text(grid, string)
    group = displayio.Group(scale=scale, x=x, y=y)
    group.append(grid)
    return group, grid


def set_text(grid, string):
    for i in range(grid.width):
        tile = FONT.get_glyph(ord(string[i]) if i < len(string) else 32).tile_index
        if grid[i, 0] != tile:
            grid[i, 0] = tile


def set_digits(grid, start, value, count):
    """Show value in count digits from tile start, without allocating."""
    for i in range(count):
        tile = DIGIT_TILES[value % 10]
        value //= 10
        if grid[start + count - 1 - i, 0] != tile:
            grid[start + count - 1 - i, 0] = tile


def mix(first, second, amount):
    result = 0
    for shift in (16, 8, 0):
        a = (first >> shift) & 0xFF
        b = (second >> shift) & 0xFF
        result |= int(a + (b - a) * amount) << shift
    return result


def ramp_colour(level):
    for i in range(len(METER_RAMP) - 1):
        low, low_colour = METER_RAMP[i]
        high, high_colour = METER_RAMP[i + 1]
        if level <= high:
            return mix(low_colour, high_colour, (level - low) / (high - low))
    return METER_RAMP[-1][1]


def start_display():
    # The Fruit Jam starts with its HDMI output, and a TFT from before a
    # reload still holds the SPI bus: release them first.
    if supervisor.runtime.display:
        supervisor.runtime.display.deinit()
    bus = fourwire.FourWire(
        board.SPI(),
        command=TFT_DC,
        chip_select=TFT_CS,
        reset=TFT_RESET,
        baudrate=TFT_BAUDRATE,
    )
    display = adafruit_ili9341.ILI9341(
        bus,
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        backlight_pin=TFT_BACKLIGHT,
        auto_refresh=False,
    )
    # Keep it after code.py stops, to show the REPL and any error.
    supervisor.runtime.display = display
    return display


def start_microphone():
    # The Fruit Jam powers and starts its USB host port by itself. Give a
    # device that was plugged in at power-up time to enumerate.
    device = None
    deadline = time.monotonic() + 3
    while device is None and time.monotonic() < deadline:
        device = adafruit_usb_host_descriptors.find_microphone()
        if device is None:
            time.sleep(0.1)
    if device is None:
        raise RuntimeError("Plug a USB microphone or webcam into a USB host port")
    formats = adafruit_usb_host_descriptors.find_microphone_formats(device)
    mic_format = adafruit_usb_host_descriptors.choose_microphone_format(
        formats, sample_rate=SAMPLE_RATE
    )
    sample_rate = mic_format.nearest_rate(SAMPLE_RATE)

    device.set_configuration()
    # SET_INTERFACE to the format's alternate setting starts the stream, then
    # SET_CUR of the endpoint's sampling frequency picks the rate.
    device.ctrl_transfer(0x01, 11, mic_format.alternate, mic_format.interface, None)
    if mic_format.rate_control:
        device.ctrl_transfer(
            0x22, 0x01, 0x0100, mic_format.endpoint, sample_rate.to_bytes(3, "little")
        )
    mic = usb_host_audio.USBIn(
        device,
        mic_format.endpoint,
        sample_rate=sample_rate,
        channel_count=mic_format.channel_count,
        bit_depth=8 * mic_format.bytes_per_sample,
        samples_signed=mic_format.samples_signed,
        max_packet_size=mic_format.max_packet_size,
        buffer_frames=MIC_BUFFER_FRAMES,
    )
    return mic, device


def mount_sd():
    """Mount the microSD card at SD_MOUNT.

    Returns its filesystem, or None and what's wrong.

    The Fruit Jam mounts an inserted card at /sd by itself. It's mounted here
    only if it wasn't, which happens with CIRCUITPY_SDCARD_USB = false in
    settings.toml."""
    try:
        vfs = storage.getmount(SD_MOUNT)
    except OSError:
        try:
            import sdcardio  # pylint: disable=import-outside-toplevel

            spi = busio.SPI(board.SD_SCK, MOSI=board.SD_MOSI, MISO=board.SD_MISO)
            vfs = storage.VfsFat(sdcardio.SDCard(spi, board.SD_CS))
            storage.mount(vfs, SD_MOUNT)
        except ValueError:
            # The SD card's pins are in use but nothing is at /sd: the Fruit Jam
            # mounted the card when it started, and Sync SD unmounted it before
            # code.py last stopped. Only a reset mounts it again.
            print("Press the Fruit Jam's reset button to mount the SD card again")
            return None, "Reset for SD card"
        except OSError as error:
            print("No SD card:", error)
            return None, "No SD card"
    try:
        os.mkdir(RECORD_DIRECTORY)
    except OSError:
        pass  # it's there already
    return vfs, None


def eject_sd():
    """Unmount the SD card so that the computer drops its cached copy of the drive."""
    try:
        storage.umount(SD_MOUNT)
    except OSError as error:
        print("Couldn't unmount the SD card:", error)
        return False
    return True


def reinsert_sd(vfs):
    """Mount the SD card's filesystem again after eject_sd()."""
    storage.mount(vfs, SD_MOUNT)


class Touch:
    """Taps on the TFT's resistive touch screen, read with the adafruit_tsc2007 library.

    Only the TSC2007's IRQ pin is polled, which is quick. The position, an
    I2C read of about a millisecond, is read once when a touch starts.
    """

    def __init__(self, i2c):
        self.irq = digitalio.DigitalInOut(TOUCH_IRQ)
        try:
            self.touchscreen = adafruit_tsc2007.TSC2007(i2c, irq=self.irq)
        except Exception:
            self.irq.deinit()
            raise
        self.x = 0  # where the last tap was, in screen coordinates
        self.y = 0
        self.down = False
        self.up_since = None  # when the IRQ pin went high during a touch
        self.last_tap = None  # the time of a tap less than TAP_LOCKOUT_MS ago

    def tapped(self, now):
        """True once each time a finger touches the screen. x and y are then where."""
        # Forget the last tap once it's old, rather than comparing with it later:
        # ticks_ms() starts 65 s before it wraps, and a difference with an old
        # time wraps too.
        if (
            self.last_tap is not None
            and ticks_diff(now, self.last_tap) > TAP_LOCKOUT_MS
        ):
            self.last_tap = None
        if self.irq.value:  # not touched, or a blip after a reading
            if self.down:
                if self.up_since is None:
                    self.up_since = now
                elif ticks_diff(now, self.up_since) >= RELEASE_MS:
                    self.down = False
            return False
        self.up_since = None
        if self.down:
            return False
        point = self.touchscreen.touch
        if point["pressure"] < MIN_PRESSURE:
            return False  # read it again next time
        self.down = True
        if self.last_tap is not None:
            return False
        self.last_tap = now
        self.x = (point["y"] - RAW_Y_LEFT) * SCREEN_WIDTH // (RAW_Y_RIGHT - RAW_Y_LEFT)
        self.y = (point["x"] - RAW_X_TOP) * SCREEN_HEIGHT // (RAW_X_BOTTOM - RAW_X_TOP)
        return True


def start_touch():
    """The touch screen, or None if its controller doesn't answer."""
    try:
        i2c = busio.I2C(board.SCL, board.SDA, frequency=TOUCH_I2C_FREQUENCY)
    except ValueError:
        i2c = board.I2C()  # the pins are in use by board.I2C(): share it
    try:
        return Touch(i2c)
    except (OSError, RuntimeError, ValueError) as error:
        print("No touch screen:", error)
        return None


def wav_header(rate, channels, data_bytes):
    """A 44 byte header of a 16-bit PCM WAV file."""
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_bytes,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        rate * channels * 2,
        channels * 2,
        16,
        b"data",
        data_bytes,
    )


def free_bytes():
    """How many bytes of audio a recording can have: the card's free space, at most 4 GB."""
    stats = os.statvfs(SD_MOUNT)
    free = stats[0] * stats[4] - CARD_RESERVE  # block size * free blocks
    return max(0, min(free, MAX_WAV_BYTES - 44))


class Recorder:
    """Writes a recording to a WAV file on the SD card as it records.

    The audio passes through a RAM buffer on its way to the card: a ring of
    whole columns of audio, BUFFER_SECONDS long. Each column has its own
    memoryview, made in advance, that the tap reads into and the waveform is
    drawn from. The main loop writes the buffer to the card a chunk at a time.
    The file's header gets the length when it's closed.
    """

    def __init__(self, rate, channels, column_bytes):
        self.rate = rate
        self.channels = channels
        self.column_bytes = column_bytes
        self.bytes_per_second = rate * channels * 2
        # Whole columns, and whole SD blocks so that the card's writes stay aligned.
        unit = column_bytes
        while unit % SD_BLOCK:
            unit += column_bytes
        size = (BUFFER_SECONDS * self.bytes_per_second + unit - 1) // unit * unit
        gc.collect()
        self.buffer = bytearray(size)
        self.capacity = size
        self.view = memoryview(self.buffer)
        self.columns = [
            self.view[i : i + column_bytes] for i in range(0, size, column_bytes)
        ]
        self.file = None
        self.limit = 0
        self.pending = 0
        self.number = 1
        self.find_next()

    def find_next(self):
        """Name the next recording after the highest number in the folder."""
        for name in os.listdir(RECORD_DIRECTORY):
            if name.startswith("rec_") and name.endswith(".wav"):
                try:
                    self.number = max(self.number, int(name[4:-4]) + 1)
                except ValueError:
                    pass
        self.path = "%s/rec_%04d.wav" % (RECORD_DIRECTORY, self.number)
        self.name = self.path[len(RECORD_DIRECTORY) + 1 :]

    @property
    def seconds(self):
        """How long a recording can be."""
        return free_bytes() // self.bytes_per_second

    def start(self):
        """Open the next file and start writing a recording to it."""
        # The card may have been to a computer since the last recording.
        self.find_next()
        self.limit = free_bytes() // self.column_bytes * self.column_bytes
        self.file = open(self.path, "wb")
        self.file.write(wav_header(self.rate, self.channels, 0))
        self.write_at = 0
        self.read_at = 0
        self.pending = 0  # bytes in the buffer, not yet written
        self.recorded = 0
        self.written = 0

    @property
    def seconds_left(self):
        """How much longer the recording can go on."""
        return (self.limit - self.recorded) // self.bytes_per_second

    @property
    def full(self):
        """True when the card or the file has no room for another column."""
        return self.recorded + self.column_bytes > self.limit

    def next_column(self):
        """The buffer for the next column's samples, or None if the buffer is full."""
        size = self.column_bytes
        if self.pending + size > self.capacity:
            return None
        column = self.columns[self.write_at // size]
        self.write_at += size
        if self.write_at == self.capacity:
            self.write_at = 0
        self.pending += size
        self.recorded += size
        return column

    def write(self, limit):
        """Write up to limit bytes of the buffer to the card."""
        size = min(limit, self.pending, self.capacity - self.read_at)
        if size:
            self.file.write(self.view[self.read_at : self.read_at + size])
            self.read_at += size
            if self.read_at == self.capacity:
                self.read_at = 0
            self.pending -= size
            self.written += size
        return size

    def finish(self):
        """Write what's left, put the length in the header and close the file.

        Returns the recording's length in seconds."""
        if self.file is None:
            return 0
        while self.pending:
            self.write(self.capacity)
        self.file.seek(0)
        self.file.write(wav_header(self.rate, self.channels, self.written))
        self.file.close()
        self.file = None
        self.number += 1
        return self.written / self.bytes_per_second

    def abandon(self):
        """Close the file after a write failed, keeping what was written.

        Returns the length in seconds of what was kept."""
        self.pending = 0
        if self.file is None:
            return 0
        try:
            # Rewriting the header needs no new space, so it works on a full card.
            self.file.seek(0)
            self.file.write(wav_header(self.rate, self.channels, self.written))
        except OSError:
            pass
        try:
            self.file.close()
        except OSError:
            pass
        self.file = None
        self.number += 1
        return self.written / self.bytes_per_second


class Meter:
    """A level meter: one bar per channel, in dB, with a peak hold."""

    def __init__(self, channels, x, y):
        self.group = displayio.Group(x=x, y=y)
        self.bar_height = height = METER_BAR_HEIGHT if channels > 1 else MONO_BAR_HEIGHT
        palette = displayio.Palette(66)
        for i in range(64):
            palette[i] = ramp_colour(i / 63)
        palette[64] = METER_UNLIT
        palette[65] = METER_PEAK
        self.lit = displayio.Bitmap(METER_WIDTH, height, 66)
        for i in range(METER_WIDTH):
            bitmaptools.fill_region(
                self.lit, i, 0, i + 1, height, i * 64 // METER_WIDTH
            )
        self.bars = []
        names = "LR" if channels == 2 else "M"
        for ch in range(channels):
            level_bar = displayio.Bitmap(METER_WIDTH, height, 66)
            level_bar.fill(64)
            top = ch * (height + METER_BAR_GAP)
            self.group.append(
                displayio.TileGrid(level_bar, pixel_shader=palette, x=0, y=top)
            )
            if channels > 1:
                # A capital's ink is rows 2 to 9 of the glyph: centre that on the bar.
                label, _ = make_text(
                    names[ch],
                    TEXT_COLOUR,
                    1,
                    -GLYPH_WIDTH - 3,
                    top + height // 2 - 5,
                )
                self.group.append(label)
            self.bars.append(level_bar)
        scale_y = channels * (height + METER_BAR_GAP)
        for db in range(-METER_DB, 1, METER_LABEL_DB):
            x = (db + METER_DB) * METER_WIDTH // METER_DB
            text = str(db)
            label, _ = make_text(
                text,
                MUTED_COLOUR,
                1,
                min(
                    METER_WIDTH - len(text) * GLYPH_WIDTH,
                    x - len(text) * GLYPH_WIDTH // 2,
                ),
                scale_y,
            )
            self.group.append(label)
        self.length = [0] * channels
        self.hold = [0] * channels
        self.hold_until = [supervisor.ticks_ms()] * channels

    def _restore(self, level_bar, start, end, length):
        """Redraw level_bar's columns start..end as lit up to length."""
        if start < length:
            bitmaptools.blit(
                level_bar,
                self.lit,
                start,
                0,
                x1=start,
                y1=0,
                x2=min(end, length),
                y2=self.bar_height,
            )
        if end > length:
            bitmaptools.fill_region(
                level_bar, max(start, length), 0, end, self.bar_height, 64
            )

    def update(self, ch, peak, now):
        """Show channel ch's peak sample (0 to 32768). Touches only what changed."""
        if peak > 0:
            level = (DB_PER_LOG * math.log(peak / 32768) + METER_DB) / METER_DB
            length = int(max(0.0, min(1.0, level)) * METER_WIDTH)
        else:
            length = 0
        level_bar = self.bars[ch]
        old = self.length[ch]
        hold = self.hold[ch]
        if length >= hold or ticks_diff(now, self.hold_until[ch]) > 0:
            new_hold = length
            self.hold_until[ch] = (now + PEAK_HOLD_MS) & 0x1FFFFFFF
        else:
            new_hold = hold
        if length != old:
            self._restore(level_bar, min(old, length), max(old, length), length)
        if new_hold != hold or length != old:
            if hold > 0:
                self._restore(level_bar, max(0, hold - 2), hold, length)
            if new_hold > 0:
                bitmaptools.fill_region(
                    level_bar, max(0, new_hold - 2), 0, new_hold, self.bar_height, 65
                )
        self.length[ch] = length
        self.hold[ch] = new_hold


def make_ruler():
    """The time ruler: a tick every 0.1 s, a label every second of the page."""
    group = displayio.Group(y=RULER_Y)
    group.append(rectangle(RULER_COLOUR, 0, 0, SCREEN_WIDTH, RULER_HEIGHT))
    ticks = displayio.Bitmap(SCREEN_WIDTH, RULER_HEIGHT, 2)
    shader = displayio.Palette(2)
    shader.make_transparent(0)
    shader[1] = MUTED_COLOUR
    for column in range(0, PAGE_COLUMNS, COLUMNS_PER_SECOND // 10):
        x = WAVE_X + column
        tall = column % COLUMNS_PER_SECOND == 0
        bitmaptools.fill_region(
            ticks,
            x,
            RULER_HEIGHT - (RULER_HEIGHT if tall else 3),
            x + 1,
            RULER_HEIGHT,
            1,
        )
    bitmaptools.fill_region(ticks, 0, RULER_HEIGHT - 1, SCREEN_WIDTH, RULER_HEIGHT, 1)
    group.append(displayio.TileGrid(ticks, pixel_shader=shader))
    labels = []
    for second in range(PAGE_COLUMNS // COLUMNS_PER_SECOND):
        # terminalio's glyphs have two blank rows at the top.
        label, grid = make_text(
            "",
            TEXT_COLOUR,
            1,
            WAVE_X + second * COLUMNS_PER_SECOND + 3,
            -2,
            length=5,
        )
        group.append(label)
        labels.append(grid)
    return group, labels


def blank_columns(wave, spans, start, end):
    """Blank page columns start to end, a few at a time so that background tasks keep up.

    spans are the (top, bottom, colour) bands of a blank column."""
    while start < end:
        last = min(end, start + ERASE_BLIT_COLUMNS)
        for top, bottom, colour in spans:
            bitmaptools.fill_region(wave, start, top, last, bottom, colour)
        start = last


def label_second(labels, page, index):
    seconds = page * PAGE_COLUMNS // COLUMNS_PER_SECOND + index
    set_text(
        labels[index],
        (
            "%d:%02d" % (seconds // 60, seconds % 60)
            if seconds >= 60
            else "%d.0" % seconds
        ),
    )


def label_page(labels, page):
    for index in range(len(labels)):
        label_second(labels, page, index)


def make_amplitude_ruler(channels, band):
    """The amplitude ruler left of each channel's waveform: -1 to 1."""
    group = displayio.Group(y=TRACK_Y)
    group.append(rectangle(RULER_COLOUR, 0, 0, AMPLITUDE_WIDTH - 1, WAVE_HEIGHT))
    ticks = displayio.Bitmap(AMPLITUDE_WIDTH, WAVE_HEIGHT, 2)
    shader = displayio.Palette(2)
    shader.make_transparent(0)
    shader[1] = MUTED_COLOUR
    half = (band - 1) // 2
    for ch in range(channels):
        base = ch * (band + CHANNEL_GAP)
        for tenth in range(-10, 11):
            y = base + half - tenth * half // 10
            length = 5 if tenth % 5 == 0 else 2
            bitmaptools.fill_region(
                ticks, AMPLITUDE_WIDTH - 1 - length, y, AMPLITUDE_WIDTH - 1, y + 1, 1
            )
        for value, text in ((1, "1"), (0, "0"), (-1, "-1")):
            # The glyphs' ink is rows 2 to 10 of 12: centre it on the tick.
            y = base + half - int(value * half) - 6
            y = max(base - 2, min(base + band - GLYPH_HEIGHT + 1, y))
            label, _ = make_text(
                text,
                TEXT_COLOUR,
                1,
                AMPLITUDE_WIDTH - 7 - len(text) * GLYPH_WIDTH,
                y,
            )
            group.append(label)
    group.append(displayio.TileGrid(ticks, pixel_shader=shader))
    return group


class Toolbar:
    """The record dot, the state, the recording's clock, and the status bar's text.

    The hint is the status bar's first line, at most HINT_LENGTH characters,
    with the audio format at its right; the info line below it holds
    INFO_LENGTH."""

    def __init__(self, root, audio_format):
        middle = TOOLBAR_HEIGHT // 2
        self.dot = solid(STOPPED_COLOUR)
        root.append(vectorio.Circle(pixel_shader=self.dot, radius=7, x=11, y=middle))
        status, self.status = make_text(
            "Stopped",
            TEXT_COLOUR,
            1,
            22,
            middle - GLYPH_HEIGHT // 2,
            length=9,
        )
        root.append(status)
        clock, self.clock = make_text(
            "00:00:00",
            TEXT_COLOUR,
            CLOCK_TEXT,
            84,
            middle - GLYPH_HEIGHT * CLOCK_TEXT // 2,
        )
        root.append(clock)
        root.append(
            rectangle(
                TOOLBAR_COLOUR, 0, STATUS_Y, SCREEN_WIDTH, SCREEN_HEIGHT - STATUS_Y
            )
        )
        first_line = SYNC_Y + 1
        hint, self.hint = make_text(
            "", TEXT_COLOUR, 1, TEXT_X, first_line, length=HINT_LENGTH
        )
        root.append(hint)
        text, _ = make_text(
            audio_format,
            MUTED_COLOUR,
            1,
            SCREEN_WIDTH - 4 - len(audio_format) * GLYPH_WIDTH,
            first_line,
        )
        root.append(text)
        info, self.info = make_text(
            "",
            MUTED_COLOUR,
            1,
            TEXT_X,
            first_line + GLYPH_HEIGHT + 2,
            length=INFO_LENGTH,
        )
        root.append(info)
        self.dropouts = None
        if DEBUG_UI:
            text, self.dropouts = make_text(
                "0000",
                TEXT_COLOUR,
                1,
                SCREEN_WIDTH - 4 - 4 * GLYPH_WIDTH,
                first_line + GLYPH_HEIGHT + 2,
            )
            root.append(text)

    def show(self, colour, status, hint, info=None):
        self.dot[0] = colour
        set_text(self.status, status)
        set_text(self.hint, hint)
        if info is not None:
            set_text(self.info, info)

    def set_clock(self, seconds):
        set_digits(self.clock, 0, seconds // 3600, 2)
        set_digits(self.clock, 3, seconds // 60 % 60, 2)
        set_digits(self.clock, 6, seconds % 60, 2)

    def set_dropouts(self, count):
        if self.dropouts is not None:
            set_digits(self.dropouts, 0, min(count, 9999), 4)


class SyncButton:
    """The Sync SD button. It turns SAVING_COLOUR while the card is out."""

    def __init__(self, root):
        self.fill = solid(BUTTON_COLOUR)
        root.append(rectangle(BUTTON_BORDER, SYNC_X, SYNC_Y, SYNC_WIDTH, SYNC_HEIGHT))
        root.append(
            vectorio.Rectangle(
                pixel_shader=self.fill,
                x=SYNC_X + 1,
                y=SYNC_Y + 1,
                width=SYNC_WIDTH - 2,
                height=SYNC_HEIGHT - 2,
            )
        )
        label = "Sync SD"
        text, _ = make_text(
            label,
            TEXT_COLOUR,
            1,
            SYNC_X + (SYNC_WIDTH - len(label) * GLYPH_WIDTH) // 2,
            SYNC_Y + (SYNC_HEIGHT - GLYPH_HEIGHT) // 2,
        )
        root.append(text)

    @staticmethod
    def hit(x, y):
        return x < SYNC_X + SYNC_WIDTH + SYNC_PADDING and y >= SYNC_Y - SYNC_PADDING

    def show_busy(self, busy):
        self.fill[0] = SAVING_COLOUR if busy else BUTTON_COLOUR


def minutes(seconds):
    """seconds as m:ss, or h:mm:ss from an hour."""
    if seconds >= 3600:
        return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)
    return "%d:%02d" % (seconds // 60, seconds % 60)


def ready_info(recorder):
    """The info line while stopped: the next file and how long it can be."""
    if recorder is None:
        return "Recording is off"
    return "Next: %s  %s max" % (recorder.name, minutes(recorder.seconds))


def main():
    sd_card, sd_problem = mount_sd()
    display = start_display()
    touch = start_touch()
    mic, _keep = start_microphone()  # _keep holds the USB device
    channels = mic.channel_count
    rate = mic.sample_rate
    frames = rate // COLUMNS_PER_SECOND
    band = (WAVE_HEIGHT - CHANNEL_GAP * (channels - 1)) // channels
    band -= 1 - band % 2  # odd, so that zero is a pixel row
    height = channels * band + (channels - 1) * CHANNEL_GAP

    # Each column of audio is one column of the bitmap.
    palette = displayio.Palette(WAVE_PALETTE_SIZE)
    palette[_audiograph.BACKGROUND] = WAVE_BACKGROUND
    palette[_audiograph.WAVE] = WAVE_COLOUR
    palette[_audiograph.RMS] = RMS_COLOUR
    palette[_audiograph.CLIP] = CLIP_COLOUR
    palette[_audiograph.GAP] = TRACK_BACKGROUND
    palette[CURSOR] = CURSOR_COLOUR
    palette[_audiograph.MONITOR_WAVE] = MONITOR_WAVE_COLOUR
    palette[_audiograph.MONITOR_RMS] = MONITOR_RMS_COLOUR
    wave = displayio.Bitmap(PAGE_COLUMNS, height, WAVE_PALETTE_SIZE)
    # A blank column: each channel's band, with a gap between channels.
    blank_spans = []
    for ch in range(channels):
        top = ch * (band + CHANNEL_GAP)
        if ch:
            blank_spans.append((top - CHANNEL_GAP, top, _audiograph.GAP))
        blank_spans.append((top, top + band, _audiograph.BACKGROUND))
    blank_columns(wave, blank_spans, 0, PAGE_COLUMNS)
    grid = displayio.TileGrid(wave, pixel_shader=palette, x=WAVE_X, y=TRACK_Y)

    root = displayio.Group()
    root.append(rectangle(TRACK_BACKGROUND, 0, 0, SCREEN_WIDTH, SCREEN_HEIGHT))
    root.append(rectangle(TOOLBAR_COLOUR, 0, 0, SCREEN_WIDTH, TOOLBAR_HEIGHT))
    audio_format = "%s %g kHz" % ("Stereo" if channels == 2 else "Mono", rate / 1000)
    toolbar = Toolbar(root, audio_format)
    ruler, ruler_labels = make_ruler()
    root.append(ruler)
    label_page(ruler_labels, 0)
    root.append(make_amplitude_ruler(channels, band))
    root.append(grid)
    meter = Meter(channels, METER_X, 3)
    root.append(meter.group)
    sync_button = None
    if sd_card is not None and touch is not None:
        sync_button = SyncButton(root)

    samples = array.array("h", [0] * (frames * channels))
    tap = audiotap.Tap(capacity=0.5)
    sink = AudioFileWriter(None)
    recorder = None
    if sd_card is not None:
        recorder = Recorder(rate, channels, len(samples) * 2)
    if recorder is None:
        ready = sd_problem
    elif touch is None:
        ready = "No touch screen"
    else:
        ready = "Tap to record"
    toolbar.show(STOPPED_COLOUR, "Stopped", ready, ready_info(recorder))
    display.root_group = root
    display.refresh(target_frames_per_second=None)

    sink.play(tap.play(mic))

    row = bytearray(height)
    # The last entry is _audiograph's monitor flag: grey while not recording.
    config = array.array("i", [frames, channels, band, CHANNEL_GAP, 1])
    peaks = array.array("i", [0] * channels)
    frame_peaks = array.array("i", [0] * channels)
    meter_due = 0
    column = 0
    page = 0
    erase_from = PAGE_COLUMNS  # nothing to wipe until the first page is full
    total_columns = 0
    # Columns are counted from the start here: the first page starts out
    # blank, and from there on the gap is blanked ahead of the cursor.
    blanked = PAGE_COLUMNS
    state = STOPPED
    stop_reason = None  # set to stop the recording
    recorded_columns = 0
    shown_seconds = -1
    dropout_count = 0
    mic_drops = 0
    tap_drops = 0
    buffer_drops = 0  # columns that didn't fit in the buffer: the card fell behind
    saved = []
    ejected_at = None  # when eject_sd() unmounted the card, until it's mounted again
    last_frame = supervisor.ticks_ms()
    started = last_frame

    def stop_message(seconds):
        return "Saved %s %s" % (recorder.name, minutes(int(seconds)))

    try:
        while True:
            drew = False
            while tap.available >= len(samples):
                audio = samples
                if state == RECORDING and stop_reason is None:
                    if recorder.full:
                        stop_reason = "card full"
                    else:
                        audio = recorder.next_column()
                        if audio is not None:
                            recorded_columns += 1
                        else:
                            audio = samples
                            buffer_drops += 1  # the card fell behind
                tap.readinto(audio)
                _audiograph.column(audio, row, config, peaks)
                bitmaptools.arrayblit(wave, row, column, 0, column + 1, height)
                for ch in range(channels):
                    if peaks[ch] > frame_peaks[ch]:
                        frame_peaks[ch] = peaks[ch]
                column += 1
                total_columns += 1
                drew = True
                if column == PAGE_COLUMNS:
                    # Refresh this page's last columns before starting the next, so that
                    # one refresh never spans the whole page.
                    display.refresh(target_frames_per_second=None)
                    column = 0
                    page += 1
                    if WIPE_PAGE:
                        erase_from = 0
                        label_page(ruler_labels, page)
                if not WIPE_PAGE:
                    bitmaptools.fill_region(wave, column, 0, column + 1, height, CURSOR)
                    if column % COLUMNS_PER_SECOND == 0:
                        # The cursor reached a second's tick: label it with this page's time.
                        label_second(ruler_labels, page, column // COLUMNS_PER_SECOND)

            now = supervisor.ticks_ms()
            if ticks_diff(now, last_frame) < FRAME_MS:
                if not drew:
                    time.sleep(0.002)
                continue
            last_frame = now
            tapped = touch is not None and touch.tapped(now)

            # Read both: reading a flag clears it. Only a recording's dropouts count.
            lost = False
            if mic.overflow:
                lost = True
                mic_drops += 1
            if tap.overflow:
                lost = True
                tap_drops += 1
            if lost and state == RECORDING:
                dropout_count += 1
                toolbar.set_dropouts(dropout_count)  # shown only with DEBUG_UI
            meter_due -= 1
            if meter_due <= 0:
                meter_due = METER_FRAMES
                for ch in range(channels):
                    meter.update(ch, frame_peaks[ch], now)
                    frame_peaks[ch] = 0

            if tapped and sync_button is not None and sync_button.hit(touch.x, touch.y):
                # The Sync SD button. It does nothing while recording or saving.
                tapped = False
                if state == STOPPED and ejected_at is None and eject_sd():
                    ejected_at = now
                    sync_button.show_busy(True)
                    toolbar.show(
                        STOPPED_COLOUR,
                        "Stopped",
                        "Syncing SD card",
                        "The card is out for %d s" % (SD_EJECT_MS // 1000),
                    )

            if ejected_at is not None and (
                tapped or ticks_diff(now, ejected_at) >= SD_EJECT_MS
            ):
                # A tap to record mounts the card straight away.
                ejected_at = None
                sync_button.show_busy(False)
                try:
                    reinsert_sd(sd_card)
                    if not tapped:
                        toolbar.show(STOPPED_COLOUR, "Stopped", ready, "SD card synced")
                except OSError as error:
                    toolbar.show(STOPPED_COLOUR, "Stopped", "SD card gone", str(error))

            if tapped:
                if state == STOPPED and recorder is not None:
                    try:
                        recorder.start()
                    except OSError as error:
                        toolbar.show(
                            STOPPED_COLOUR, "Stopped", "Can't open file", str(error)
                        )
                    else:
                        state = RECORDING
                        config[4] = 0
                        recorded_columns = 0
                        shown_seconds = -1
                        dropout_count = 0
                        buffer_drops = 0
                        toolbar.set_dropouts(0)
                        toolbar.show(
                            RECORD_COLOUR, "Recording", "Tap to stop", recorder.name
                        )
                elif state == RECORDING and stop_reason is None:
                    stop_reason = "stopped"

            if state == RECORDING:
                if stop_reason is not None:
                    state = SAVING
                    config[4] = 1
                    toolbar.show(
                        SAVING_COLOUR,
                        "Saving",
                        (
                            "Saving to SD card"
                            if stop_reason == "stopped"
                            else "Stop: %s" % stop_reason
                        ),
                    )
                    stop_reason = None
                else:
                    seconds = recorded_columns // COLUMNS_PER_SECOND
                    if seconds != shown_seconds:
                        shown_seconds = seconds
                        toolbar.set_clock(seconds)
                        set_text(
                            toolbar.info,
                            "%s  %s left"
                            % (recorder.name, minutes(recorder.seconds_left)),
                        )
                    if recorder.pending >= WRITE_CHUNK:
                        try:
                            recorder.write(WRITE_CHUNK)
                        except OSError as error:
                            seconds = recorder.abandon()
                            saved.append(recorder.path)
                            state = STOPPED
                            config[4] = 1
                            print("Write failed: %s, kept %.1f s" % (error, seconds))
                            toolbar.show(
                                STOPPED_COLOUR, "Stopped", "Write failed", str(error)
                            )
            elif state == SAVING:
                try:
                    for _ in range(SAVE_WRITES_PER_FRAME):
                        recorder.write(WRITE_CHUNK)
                    if recorder.pending:
                        set_text(
                            toolbar.info,
                            "%s  %d%%"
                            % (
                                recorder.name,
                                100 * recorder.written // max(1, recorder.recorded),
                            ),
                        )
                    else:
                        seconds = recorder.finish()
                        saved.append(recorder.path)
                        message = stop_message(seconds)
                        print(
                            "%s, %d dropouts, %d columns lost"
                            % (message, dropout_count, buffer_drops)
                        )
                        state = STOPPED
                        toolbar.show(STOPPED_COLOUR, "Stopped", ready, message)
                        # Collect now rather than during the next recording.
                        gc.collect()
                except OSError as error:
                    seconds = recorder.abandon()
                    saved.append(recorder.path)
                    state = STOPPED
                    print("Save failed: %s, kept %.1f s" % (error, seconds))
                    toolbar.show(STOPPED_COLOUR, "Stopped", "Save failed", str(error))

            display.refresh(target_frames_per_second=None)

            # Extend the blank gap ahead of the cursor, in refreshes of their own:
            # a refresh redraws every column between the ones that changed, so one
            # with both the new columns and the gap's would take several times as
            # long. Past the page's right edge the gap is at the left of the next
            # page.
            if not WIPE_PAGE:
                blanked = max(blanked, total_columns + 1)  # never blank drawn columns
                target = total_columns + 1 + BLANK_AHEAD_COLUMNS
                page_end = total_columns - column + PAGE_COLUMNS
                if blanked < min(target, page_end):
                    blank_columns(
                        wave,
                        blank_spans,
                        blanked - page_end + PAGE_COLUMNS,
                        min(target, page_end) - page_end + PAGE_COLUMNS,
                    )
                    blanked = min(target, page_end)
                    display.refresh(target_frames_per_second=None)
                if blanked < target:
                    blank_columns(
                        wave, blank_spans, blanked - page_end, target - page_end
                    )
                    blanked = target
                    display.refresh(target_frames_per_second=None)

            # Wipe a slice of the old page ahead of the new waveform, in a refresh
            # of its own so that its area doesn't join the new columns'.
            start = max(erase_from, column + 1)
            if start < PAGE_COLUMNS:
                end = min(PAGE_COLUMNS, start + ERASE_COLUMNS)
                blank_columns(wave, blank_spans, start, end)
                erase_from = end
                display.refresh(target_frames_per_second=None)
    except KeyboardInterrupt:
        if state != STOPPED:
            # Save what was recorded before stopping.
            seconds = recorder.finish()
            saved.append(recorder.path)
            print("%s, %d dropouts" % (stop_message(seconds), dropout_count))
        elapsed = ticks_diff(supervisor.ticks_ms(), started) / 1000
        print(
            "Showed %.1f s of audio in %.1f s; %d recordings saved: %s"
            % (
                total_columns / COLUMNS_PER_SECOND,
                elapsed,
                len(saved),
                ", ".join(saved),
            )
        )
        print("Overflows since start: microphone %d, tap %d" % (mic_drops, tap_drops))
        raise


main()
