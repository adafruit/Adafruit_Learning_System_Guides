# SPDX-FileCopyrightText: 2026 Pedro Ruiz for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=too-many-branches,too-many-locals
"""The NeoPixel ring for the Home Hub (from the Metro ESP32-P4 demo's demo_tiles.py).

Ring        the 12-pixel ring on D13 (and the Metro's own NeoPixel): animations,
            a solid color, an air-quality gauge and a sound meter
RingPanel   the controls: mode buttons, color swatches and a brightness slider.
            Settings puts one on its NeoPixels sheet; the Music tab uses a
            smaller one for how the meter reacts to music.
"""

import time
import displayio
import vectorio
from adafruit_display_shapes.roundrect import RoundRect
from adafruit_led_animation.animation.chase import Chase
from adafruit_led_animation.animation.comet import Comet
from adafruit_led_animation.animation.pulse import Pulse
from adafruit_led_animation.animation.rainbowcomet import RainbowComet
from adafruit_led_animation.animation.rainbowsparkle import RainbowSparkle
from adafruit_led_animation.group import AnimationGroup
from adafruit_led_animation.helper import PixelMap
from tiles import WHITE, GREY, TRACK, YELLOW, GREEN, RED, BLUE, SMALL, text, circle

BUTTON, BUTTON_ON = 0x3A3A3C, BLUE  # mode buttons: idle, and the one that's running
COLORS = (0xFF453A, 0xFF9F0A, 0xFFD60A, 0x30D158, 0x0A84FF, 0xBF5AF2, 0xFFFFFF)

# Color names for the keyboard's command bar (type "teal" or "#00FFAA")
COLOR_NAMES = {
    "red": 0xFF453A, "orange": 0xFF9F0A, "yellow": 0xFFD60A, "green": 0x30D158,
    "mint": 0x63E6E2, "teal": 0x40C8E0, "cyan": 0x64D2FF, "blue": 0x0A84FF,
    "indigo": 0x5E5CE6, "purple": 0xBF5AF2, "pink": 0xFF375F, "magenta": 0xFF00FF,
    "white": 0xFFFFFF, "warm": 0xFFB060, "amber": 0xFFBF00, "lime": 0xA6FF00,
    "gold": 0xFFD700, "violet": 0x8F00FF, "coral": 0xFF7F50, "black": 0x000000,
    "off": 0x000000,
}


def wheel(pos):
    """A rainbow color for pos 0 to 255, as 0xRRGGBB."""
    pos &= 255
    if pos < 85:
        return ((255 - pos * 3) << 16) | ((pos * 3) << 8)
    if pos < 170:
        pos -= 85
        return ((255 - pos * 3) << 8) | (pos * 3)
    pos -= 170
    return ((pos * 3) << 16) | (255 - pos * 3)


def scaled(color, fraction):
    """A color dimmed to a fraction of itself."""
    fraction = max(0.0, min(1.0, fraction))
    return sum(int(((color >> s) & 0xFF) * fraction) << s for s in (16, 8, 0))


class Ring:
    """The NeoPixel ring. set_mode() and set_color() choose what it shows, level
    is its brightness, and tick() (called from the main loop) draws it. The
    Metro's own NeoPixel (status) follows the ring's first pixel.

    Rainbow Comet, Rainbow Sparkle, Chase and Twin Comets come from the
    adafruit_led_animation library. Twin Comets is an AnimationGroup: the two
    halves of the ring and the Metro's own NeoPixel, animated in sync.
    The gauge and the sound meter are fed from outside: set .gauge to
    (fraction, color), or call set_meter(level)."""

    RAINBOW, COMET, SPARKLE, CHASE = "rainbow", "comet", "sparkle", "chase"
    TWIN, SOLID, GAUGE, METER, OFF = "twin", "solid", "gauge", "meter", "off"
    MODES = ((RAINBOW, "Rainbow"), (COMET, "Rainbow Comet"), (SPARKLE, "Rainbow Sparkle"),
             (CHASE, "Chase"), (TWIN, "Twin Comets"), (SOLID, "Solid Color"),
             (GAUGE, "Air Gauge"), (METER, "Sound Meter"))
    USES_COLOR = (SOLID, CHASE, TWIN, METER)  # the others pick their own colors
    # How the Sound Meter mode shows the level: green/yellow/red zones around the
    # ring, the chosen color filling the ring, or the whole ring pulsing in it.
    METER_STYLES = (("zones", "Zones"), ("fill", "Fill"), ("pulse", "Pulse"))

    def __init__(self, pixels, status=None, max_brightness=0.5):
        self.pixels, self.status = pixels, status
        self.max_brightness = max_brightness
        self.mode = self.RAINBOW
        self.color = 0xFF9F0A
        self.level = 0.4        # brightness, 0 to 1 (1 is max_brightness)
        self.gauge = (0.5, GREEN)
        self.gauge_source = ""  # name of what feeds the gauge (code.py sets it)
        self.meter = self.peak = 0.0
        self.meter_style = "zones"
        self.before_meter = self.RAINBOW  # what to go back to when the meter is turned off
        self.animation = None   # the adafruit_led_animation object, in those modes
        self.phase = 0
        self.next_frame = 0
        self.dirty = True

    @property
    def present(self):
        return self.pixels is not None

    def name(self):
        """What the ring is showing, in words."""
        if self.mode == self.SOLID:
            return f"#{self.color:06X}"
        if self.mode == self.GAUGE and self.gauge_source:
            return f"Air Gauge ({self.gauge_source})"
        return dict(self.MODES).get(self.mode, "Off")

    def make_animation(self):
        """The library animation for the current mode; None for the modes drawn here."""
        pixels, count = self.pixels, len(self.pixels)
        made = None
        if self.mode == self.COMET:
            made = RainbowComet(pixels, speed=0.05, tail_length=count * 2 // 3, ring=True)
        elif self.mode == self.SPARKLE:
            made = RainbowSparkle(pixels, speed=0.08, period=4, num_sparkles=count // 4)
        elif self.mode == self.CHASE:
            made = Chase(pixels, speed=0.07, color=self.color, size=2, spacing=2)
        elif self.mode == self.TWIN:
            half = count // 2
            sides = (PixelMap(pixels, list(range(half)), individual_pixels=True),
                     PixelMap(pixels, list(range(count - 1, half - 1, -1)),
                              individual_pixels=True))
            members = [Comet(side, speed=0.06, color=self.color, tail_length=half * 2 // 3,
                             bounce=True) for side in sides]
            if self.status is not None:
                members.append(Pulse(self.status, speed=0.05, color=self.color, period=2))
            made = AnimationGroup(*members, sync=True)
        return made

    def set_mode(self, mode):
        self.mode = mode
        self.animation = None
        if self.pixels is not None:
            self.pixels.fill(0)
            self.animation = self.make_animation()
        self.dirty = True

    def set_color(self, color):
        """A color for the modes that take one; from any other mode, go solid."""
        self.color = color
        self.set_mode(self.mode if self.mode in self.USES_COLOR else self.SOLID)

    def set_meter_style(self, style):
        self.meter_style = style
        self.dirty = True

    def set_meter(self, level):
        """Sound level, 0 to 1. The highest pixel reached lingers, then falls back."""
        self.meter = level
        self.peak = max(level, self.peak - 0.02)
        if self.mode == self.METER:
            self.dirty = True

    def draw(self):
        """Fill in the pixels for the modes that aren't library animations."""
        pixels, count = self.pixels, len(self.pixels)
        if self.mode == self.RAINBOW:
            for i in range(count):
                pixels[i] = wheel(i * 256 // count + self.phase)
        elif self.mode == self.GAUGE:
            lit = max(1, round(self.gauge[0] * count))
            for i in range(count):
                pixels[i] = self.gauge[1] if i < lit else 0
        elif self.mode == self.METER:
            lit, top = round(self.meter * count), round(self.peak * count) - 1
            if self.meter_style == "pulse":
                pixels.fill(scaled(self.color, 0.05 + 0.95 * self.meter))
            else:
                for i in range(count):  # green, then yellow, then red at the loud end
                    if self.meter_style == "zones":
                        zone = GREEN if i < count * 0.6 else YELLOW if i < count * 0.85 else RED
                    else:
                        zone = self.color
                    pixels[i] = zone if i < lit or i == top else 0
                if lit == 0 and top < 0:
                    pixels[0] = 0x101820  # listening, nothing to hear
        elif self.mode == self.OFF:
            pixels.fill(0)
        else:
            pixels.fill(self.color)

    def tick(self):
        pixels = self.pixels
        if pixels is None:
            return
        now = time.monotonic()
        if self.mode == self.RAINBOW and now >= self.next_frame:
            self.next_frame = now + 0.05
            self.phase = (self.phase + 4) & 255
            self.dirty = True
        changed, self.dirty = self.dirty, False
        if changed:
            pixels.brightness = self.level * self.max_brightness
        if self.animation is not None:
            drew = self.animation.animate()
            if changed and not drew:
                pixels.show()  # a new brightness, between the animation's frames
            changed = changed or drew
        elif changed:
            self.draw()
            pixels.show()
        if changed and self.status is not None and self.mode != self.TWIN:
            self.status.fill(pixels[0] if self.level > 0 else 0)


class RingPanel(displayio.Group):
    """Controls for a Ring, laid out in a box of the given size at (x, y):

    buttons   the ring's modes (full panel), or the meter styles (music panel)
    swatches  the colors; slider: brightness (full panel only)

    press / drag / release take a point relative to the panel, like a tile.
    on_change is called after a touch changes the ring, so other views redraw."""

    RADIUS = 24
    BUTTON_H = 56

    def __init__(self, ring, x, y, width, height, buttons, swatches=True, slider=True,
                 columns=2, meter_styles=False, compact=False):
        super().__init__(x=x, y=y)
        self.ring = ring
        self.width, self.height = width, height
        self.on_change = None
        self.dragging = False
        self.buttons = []  # (value, box, x, y, w)
        self.meter_styles = meter_styles
        if compact:  # the Music tab's version, under the meter
            self.BUTTON_H, self.RADIUS = 44, 16
        gap = 8 if compact else 12
        rows = (len(buttons) + columns - 1) // columns
        button_w = (width - (columns + 1) * 16) // columns
        for i, (value, caption) in enumerate(buttons):
            bx = 16 + (i % columns) * (button_w + 16)
            by = (i // columns) * (self.BUTTON_H + gap)
            box = RoundRect(bx, by, button_w, self.BUTTON_H, 20, fill=BUTTON)
            self.append(box)
            self.append(text(caption, SMALL, WHITE, (0.5, 0.5),
                             (bx + button_w // 2, by + self.BUTTON_H // 2)))
            self.buttons.append((value, box, bx, by, button_w))
        y_next = rows * (self.BUTTON_H + gap) + (8 if compact else 20)
        self.swatch_y = self.slider_y = None
        self.xs = []
        if swatches:
            self.swatch_y = y_next + self.RADIUS + 6
            last = len(COLORS) - 1
            self.xs = [40 + i * (width - 80) // last for i in range(last + 1)]
            self.selector = circle(self.RADIUS + 5, self.xs[0], self.swatch_y, WHITE)
            self.append(self.selector)
            for sx, color in zip(self.xs, COLORS):
                self.append(circle(self.RADIUS, sx, self.swatch_y, color))
            y_next = self.swatch_y + self.RADIUS + 30
        if slider:
            self.slider_y = y_next + 20
            sy = self.slider_y
            self.append(RoundRect(16, sy - 8, width - 32, 16, 8, fill=TRACK))
            self.fill_color = displayio.Palette(1)
            self.append(vectorio.Circle(pixel_shader=self.fill_color, radius=8, x=24, y=sy))
            self.fill = vectorio.Rectangle(pixel_shader=self.fill_color, width=1, height=16,
                                           x=24, y=sy - 8)
            self.append(self.fill)
            self.left, self.right = 34, width - 34  # travel of the knob's center
            self.knob = circle(18, self.left, sy, WHITE)
            self.append(self.knob)
            self.caption = text("", SMALL, GREY, (0, 0), (16, sy + 30))
            self.append(self.caption)
        self.show()

    def show(self):
        """Redraw from the ring's mode, color, style and level."""
        ring = self.ring
        if self.meter_styles:  # "none" when the ring isn't in Sound Meter mode
            current = ring.meter_style if ring.mode == ring.METER else "none"
        else:
            current = ring.mode
        for value, box, _, _, _ in self.buttons:
            box.fill = BUTTON_ON if value == current else BUTTON
        if self.swatch_y is not None:
            chosen = None
            if ring.mode in ring.USES_COLOR and ring.color in COLORS:
                chosen = COLORS.index(ring.color)
            self.selector.hidden = chosen is None
            if chosen is not None:
                self.selector.x = self.xs[chosen]
        if self.slider_y is not None:
            fill = ring.color if ring.mode in ring.USES_COLOR else YELLOW
            self.knob.x = self.left + round((self.right - self.left) * ring.level)
            self.fill.width = max(1, self.knob.x - 24)
            self.fill_color[0] = fill if ring.level > 0 else GREY
            self.caption.text = f"Brightness {round(ring.level * 100)}%  -  {ring.name()}"

    def press(self, point):
        self.dragging = self.slider_y is not None and abs(point[1] - self.slider_y) < 40
        if self.dragging:
            self.drag(point)
        return self.dragging

    def drag(self, point):
        self.ring.level = max(0.0, min(1.0, (point[0] - self.left) / (self.right - self.left)))
        self.ring.dirty = True
        self.show()

    def pick(self, x, y):
        """Tapped at (x, y): True if that was a button or a swatch."""
        ring = self.ring
        for value, _, bx, by, bw in self.buttons:
            if bx <= x < bx + bw and by <= y < by + self.BUTTON_H:
                if not self.meter_styles:
                    ring.set_mode(value)
                elif value == "none":          # back to what the ring showed before
                    ring.set_mode(ring.before_meter)
                else:
                    if ring.mode != ring.METER:
                        ring.before_meter = ring.mode
                        ring.set_mode(ring.METER)
                    ring.set_meter_style(value)
                return True
        if self.swatch_y is None or abs(y - self.swatch_y) > 40:
            return False
        index = min(range(len(self.xs)), key=lambda i: abs(self.xs[i] - x))
        if abs(self.xs[index] - x) > 34:
            return False
        if self.meter_styles:
            ring.color = COLORS[index]
            ring.dirty = True
        else:
            ring.set_color(COLORS[index])
        return True

    def release(self, point):
        was_dragging, self.dragging = self.dragging, False
        if not was_dragging and not self.pick(*point):
            return False
        if not was_dragging and self.ring.level == 0:
            self.ring.level = 0.4
        print("NeoPixels:", self.ring.name())
        self.show()
        if self.on_change:
            self.on_change()  # pylint: disable=not-callable
        return True
