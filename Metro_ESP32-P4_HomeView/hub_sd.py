# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""The microSD card for the Home Hub (from the Metro ESP32-P4 demo's demo_system.py):

mount_sd     mount the card at /sd (once; music and the slideshow share it)
find_images  the pictures in a folder, for the slideshow
find_mp3s    the MP3 files in a folder (and its subfolders), for the music player
Slideshow    full-screen pictures that change every few seconds, shown as a sheet
"""

import os
import time
import board
import displayio
import jpegio
import sdioio
import storage
from adafruit_display_shapes.roundrect import RoundRect
from tiles import WHITE, GREY, TILE_COLOR, SMALL, MEDIUM, text, format_time

SD_MOUNT = "/sd"
IMAGE_TYPES = (".jpg", ".jpeg", ".bmp")


def find_mp3s(folder):
    """All .mp3 files under folder (including subfolders), sorted by path.
    (From Liz's Winamp code.)"""
    found = []
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        if name.startswith("."):   # macOS leaves "._name" files on cards
            continue
        path = folder + "/" + name
        if os.stat(path)[0] & 0x4000:
            found.extend(find_mp3s(path))
        elif name.lower().endswith(".mp3"):
            found.append(path)
    return sorted(found, key=lambda p: p.lower())


_card = None   # the sdioio.SDCard, kept so a remount can release its pins first
SD_FREQUENCY = 25_000_000


def mount_sd(force=False):
    """Mount the microSD card at /sd. Returns "" if it worked, or what went wrong.
    force: unmount, release the card's pins and start it again (after it
    stopped answering)."""
    global _card  # pylint: disable=global-statement
    try:
        storage.getmount(SD_MOUNT)
        if not force:
            return ""  # still mounted from before a reload
        storage.umount(SD_MOUNT)
        print("microSD: remounting")
    except OSError:
        pass
    if _card is not None:
        try:
            _card.deinit()   # frees SD_CLK and the data pins for the new SDCard
        except Exception as e:  # pylint: disable=broad-except
            print("microSD: deinit:", repr(e))
        _card = None
    try:
        _card = sdioio.SDCard(
            clock=board.SD_CLK, command=board.SD_CMD,
            data=(board.SD_DATA0, board.SD_DATA1, board.SD_DATA2, board.SD_DATA3),
            frequency=SD_FREQUENCY)
        storage.mount(storage.VfsFat(_card), SD_MOUNT)
        return ""
    except Exception as e:  # pylint: disable=broad-except
        return repr(e)


def find_images(folders):
    """The pictures in the first of these folders that has any, sorted by name."""
    for folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        # macOS leaves "._name" files on cards; they aren't pictures
        paths = [f"{folder}/{name}" for name in names
                 if name[0] != "." and name.lower().endswith(IMAGE_TYPES)]
        if paths:
            return paths
    return []


class Slideshow(displayio.Group):
    """Full-screen pictures from a list of files, changing every few seconds,
    with the time in the corner. Swipe for the next or previous picture; any
    tap closes it. JPEGs are shrunk while decoding (by 2, 4 or 8) until they're
    near the size of the screen, then centered; anything that still hangs over
    the edges is cropped. They all share one bitmap. 1280x720 JPEGs fill the
    screen and load fastest. Progressive JPEGs can't be decoded and are skipped.

    So the music keeps playing: a file is read from the card a chunk per tick()
    (the MP3 decoder gets the card and the CPU in between), then decoded from
    RAM. Pictures are decoded at half size and shown doubled (see __init__)."""

    CHUNK = 32 * 1024  # bytes read per tick

    def __init__(self, width, height, paths, seconds=6, full_size=False):
        super().__init__()
        self.size = (width, height)
        self.zoom = 1 if full_size else 2   # pictures decoded at 1/zoom and shown x zoom
        self.paths, self.seconds = paths, seconds
        self.index = -1
        self.next_slide = 0
        self.decoder = jpegio.JpegDecoder()
        # One bitmap, made once and reused for every JPEG (a new one per picture
        # fails once memory gets chopped up). By default pictures are decoded at
        # half size (640x360) and shown doubled: a quarter of the decode time and
        # of the RAM, and it looks fine on this screen. "full_size": true in
        # config.json's "slideshow" section decodes at 1280x720 instead.
        self.half = displayio.Bitmap(width // self.zoom, height // self.zoom, 65535)
        self.shader = displayio.ColorConverter(
            input_colorspace=displayio.Colorspace.RGB565_SWAPPED)
        # A black backdrop. It's a bitmap rather than a vectorio shape so that the
        # screen underneath is redrawn properly when the slideshow is taken away.
        # Two black entries, so the display engine sees no transparency, and a small
        # bitmap scaled up, so it keeps a 32x18 copy rather than a 3.7 MB one.
        # (Mikey's fix, 2026-11-25: a 1-entry palette on a 1-bit bitmap left its
        # second entry transparent, and the engine kept a full-screen ARGB8888
        # copy - 3.7 MB in one piece - which is what "LVGL ran out of memory" was.)
        black = displayio.Palette(2)
        black[0] = black[1] = 0x000000
        backdrop = displayio.Group(scale=40)
        backdrop.append(displayio.TileGrid(displayio.Bitmap(-(-width // 40), -(-height // 40), 2),
                                           pixel_shader=black))
        self.append(backdrop)
        self.picture = displayio.Group()
        self.append(self.picture)
        self.append(RoundRect(width - 190, height - 80, 170, 60, 28, fill=TILE_COLOR))
        self.clock = text("", MEDIUM, WHITE, (0.5, 0.5), (width - 105, height - 50))
        self.append(self.clock)
        # Says why, when a picture can't be shown (there's no console on battery power)
        self.note = text("", SMALL, GREY, (0, 0), (30, height - 60))
        self.append(self.note)
        self.minute = None
        # The file buffer, sized once for the largest picture on the card (plus
        # room for a bigger one after a rescan). Growing it later, when memory
        # has been chopped up by rebuilt pages, is what fails with MemoryError.
        self.data = bytearray(self.largest(paths) + 128 * 1024)
        self.loading = None        # (file, path, bytes read, bytes expected) while reading
        self.tries = 0
        self.card_lost = False     # set after the card stops answering; code.py remounts
        self.cached = {}           # path -> the file's bytes, for pictures preloaded at boot

    def preload(self, budget):
        """Read as many pictures as fit in `budget` bytes into RAM, at boot, so the
        slideshow needn't touch the card while music streams from it (reading
        the card from two places at once has made it drop off the bus)."""
        used = 0
        for path in self.paths:
            try:
                size = os.stat(path)[6]
                if used + size > budget:
                    break
                with open(path, "rb") as file:
                    data = bytearray(size)
                    file.readinto(data)
                self.cached[path] = data
                used += size
            except (OSError, MemoryError) as e:
                print("Slideshow: couldn't preload", path, repr(e))
                break
        return len(self.cached), used

    @staticmethod
    def largest(paths):
        biggest = 0
        for path in paths:
            try:
                biggest = max(biggest, os.stat(path)[6])
            except OSError:
                pass
        return biggest

    def show_bitmap(self, bitmap, scale=1):
        while len(self.picture):
            self.picture.pop()
        shader = bitmap.pixel_shader if isinstance(bitmap, displayio.OnDiskBitmap) else self.shader
        grid = displayio.TileGrid(bitmap, pixel_shader=shader)
        if scale > 1:
            group = displayio.Group(scale=scale)
            group.append(grid)
            self.picture.append(group)
        else:
            width, height = self.size
            grid.x, grid.y = (width - bitmap.width) // 2, (height - bitmap.height) // 2
            self.picture.append(grid)

    def decode(self, data):
        """Draw one JPEG from memory onto the canvas (or the half canvas)."""
        width, height = self.size[0] // self.zoom, self.size[1] // self.zoom
        canvas = self.half
        image_w, image_h = self.decoder.open(data)
        shrink = 0
        while shrink < 3 and (image_w >> shrink > width * 1.3
                              or image_h >> shrink > height * 1.3):
            shrink += 1
        round_up = (1 << shrink) - 1
        image_w, image_h = (image_w + round_up) >> shrink, (image_h + round_up) >> shrink
        if image_w == width and image_h == height and shrink == 0:
            self.decoder.decode(canvas)  # an exact fit covers the last picture
        else:
            # Centered on black. What hangs over the edges of the screen is left out.
            canvas.fill(0)
            left, top = max(0, (image_w - width) // 2), max(0, (image_h - height) // 2)
            self.decoder.decode(canvas, scale=shrink,
                                x=max(0, (width - image_w) // 2),
                                y=max(0, (height - image_h) // 2),
                                x1=left, y1=top, x2=min(image_w, left + width),
                                y2=min(image_h, top + height))
        self.show_bitmap(canvas, self.zoom)

    def begin(self, path):
        """Start reading a picture; tick() finishes it."""
        if self.loading:
            self.loading[0].close()
            self.loading = None
        if path.lower().endswith(".bmp"):
            self.show_bitmap(displayio.OnDiskBitmap(path))  # read from the card as it's drawn
            self.done(path)
            return
        if path in self.cached:   # preloaded: no card access at all
            started = time.monotonic()
            self.decode(self.cached[path])
            print(f"Slide: {path} ({time.monotonic() - started:.1f} s, from RAM)")
            self.done(path)
            return
        size = os.stat(path)[6]
        if len(self.data) < size:
            try:
                self.data = bytearray(size + 128 * 1024)
            except MemoryError:   # no room to grow: decode straight from the card instead
                started = time.monotonic()
                self.decode(path)
                print(f"Slide: {path} ({time.monotonic() - started:.1f} s, from the card)")
                self.done(path)
                return
        self.loading = [open(path, "rb"), path, 0, size, time.monotonic()]

    def read_chunk(self):
        """One chunk of the file being read; decode it when it's all in."""
        file, path, got, size, started = self.loading
        view = memoryview(self.data)
        n = file.readinto(view[got:min(size, got + self.CHUNK)])
        got += n
        self.loading[2] = got
        if n > 0 and got < size:
            return
        file.close()
        self.loading = None
        try:
            self.decode(view[:size])
            print(f"Slide: {path} ({time.monotonic() - started:.1f} s)")
            self.done(path)
        except Exception as e:  # pylint: disable=broad-except
            self.failed(path, e)

    def done(self, path):  # pylint: disable=unused-argument
        self.note.text = ""
        self.tries = 0
        self.next_slide = time.monotonic() + self.seconds

    def failed(self, path, error):
        print("Can't show", path, repr(error))
        self.note.text = f"Can't show {path.split('/')[-1]}: {error!r}"[:80]
        self.tries += 1
        if isinstance(error, OSError) and self.tries >= 2:
            self.card_lost = True   # two files in a row unreadable: the card has gone away
        # move on at the next tick, unless every picture has failed in a row
        self.next_slide = time.monotonic() + (self.seconds if self.tries >= len(self.paths) else 0)

    def step(self, delta=1):
        """Show the next picture (or the previous: delta -1), skipping bad files."""
        if not self.paths:
            return
        self.index = (self.index + delta) % len(self.paths)
        path = self.paths[self.index]
        try:
            self.begin(path)
        except Exception as e:  # pylint: disable=broad-except
            self.failed(path, e)
        self.next_slide = time.monotonic() + self.seconds

    def tick(self):
        """Call from the main loop while the slideshow is on screen."""
        if self.loading:
            try:
                self.read_chunk()
            except Exception as e:  # pylint: disable=broad-except
                self.loading = None
                self.failed(self.paths[self.index], e)
        elif time.monotonic() >= self.next_slide:
            self.step()
        now = time.localtime()
        if now.tm_min != self.minute:
            self.minute = now.tm_min
            self.clock.text = format_time(now)
