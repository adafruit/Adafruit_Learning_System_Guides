// SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
//
// SPDX-License-Identifier: MIT

// Spin a teapot GIF on the 1.54" 200x200 e-ink display with fast partial
// updates. The sketch opens teapot.gif from the CIRCUITPY drive, and the
// AnimatedGIF library decodes it one line at a time into the display buffer.
// displayFast() sends only the pixels that changed since the last frame.
//
// Install CircuitPython once to create the CIRCUITPY drive, then copy
// teapot.gif to it. Set Tools > USB Stack to Adafruit TinyUSB. To play another
// 200x200 GIF, replace the file and press reset.
//
// Needs AnimatedGIF 2.2.3 or later. Version 2.2.0 does not compile on RP2040.
//
// Fast updates exceed panel makers' refresh limits, and long-term wear on the
// panel is unknown.

#include "Adafruit_ThinkInk.h"
#include <Adafruit_CPFS.h>
#include <AnimatedGIF.h>

#if defined(ARDUINO_ADAFRUIT_FEATHER_RP2040_THINKINK)
#define EPD_DC PIN_EPD_DC       // ThinkInk 24-pin connector DC
#define EPD_CS PIN_EPD_CS       // ThinkInk 24-pin connector CS
#define EPD_BUSY PIN_EPD_BUSY   // ThinkInk 24-pin connector Busy
#define EPD_RESET PIN_EPD_RESET // ThinkInk 24-pin connector Reset
#define EPD_SPI &SPI1           // secondary SPI for ThinkInk
#else
#define EPD_DC 10
#define EPD_CS 9
#define EPD_BUSY 12 // fast mode needs the BUSY pin
#define EPD_RESET 11
#define EPD_SPI &SPI // primary SPI
#endif

#define LAG_FRAMES 6     // 1 to 32: higher gives darker motion with more smear
#define WIPE_MS 4000UL   // balanced wipe this often
#define CLEAN_MS 30000UL // full refresh this often
#define WIPE_FRAMES 8    // frames each wipe spans

ThinkInk_154_Mono_D67 display(EPD_DC, EPD_RESET, EPD_CS, -1, EPD_BUSY, EPD_SPI);
AnimatedGIF gif;

uint8_t *gif_data; // the GIF file, read into RAM

// Copy of the frame on screen, 1 = white, so only changed pixels are drawn
uint8_t shown[200][200];

uint32_t last_wipe, last_clean, fps_t0;
uint16_t fps_frames;

// AnimatedGIF calls this once per line of the frame. Any palette color
// brighter than mid gray is drawn white, the rest black.
void draw_line(GIFDRAW *pDraw) {
  int y = pDraw->iY + pDraw->y;
  uint8_t *pixels = pDraw->pPixels;
  uint16_t *palette = pDraw->pPalette;
  for (int x = 0; x < pDraw->iWidth; x++) {
    uint8_t c = pixels[x];
    if (pDraw->ucHasTransparency && c == pDraw->ucTransparent) {
      continue; // keep the pixel from the previous frame
    }
    uint8_t white = (palette[c] & 0x8000) != 0; // top bit of red
    int px = pDraw->iX + x;
    if (shown[y][px] != white) {
      shown[y][px] = white;
      display.drawPixel(px, y, white ? EPD_WHITE : EPD_BLACK);
    }
  }
}

// Read a whole file from CIRCUITPY into RAM. Returns its size, 0 on failure.
size_t load_file(const char *name) {
  FatVolume *fs = Adafruit_CPFS::begin();
  if (!fs) {
    return 0;
  }
  File32 file = fs->open(name);
  if (!file) {
    return 0;
  }
  size_t size = file.size();
  gif_data = (uint8_t *)malloc(size);
  if (!gif_data || file.read(gif_data, size) != (int)size) {
    size = 0;
  }
  file.close();
  return size;
}

void setup() {
  // This also starts the USB drive, so it has to come before Serial.begin()
  size_t gif_size = load_file("/teapot.gif");
  Serial.begin(115200);
  display.begin(THINKINK_MONO);
  display.setRotation(1); // turns teapot.gif right side up on this panel
  display.clearBuffer();
  memset(shown, 1, sizeof(shown)); // all white, like clearBuffer()

  gif.begin(GIF_PALETTE_RGB565_LE);
  if (!gif_size || !gif.open(gif_data, gif_size, draw_line)) {
    Serial.println("could not open teapot.gif on CIRCUITPY");
    while (1) {
      delay(10);
    }
  }
  gif.playFrame(false, NULL); // frame 0

  delay(1000); // give USB a moment to connect before fast mode starts
  if (!display.fastBegin(LAG_FRAMES)) {
    Serial.println("fast mode not supported on this display");
    while (1) {
      delay(10);
    }
  }
  last_wipe = last_clean = fps_t0 = millis();
}

void loop() {
  uint32_t now = millis();
  if (now - last_clean >= CLEAN_MS) {
    display.fastClean(WIPE_FRAMES, true);
    last_clean = last_wipe = millis();
  } else if (now - last_wipe >= WIPE_MS) {
    display.fastClean(WIPE_FRAMES);
    last_wipe = millis();
  }

  // Draw the next frame, starting over at the end of the GIF
  if (!gif.playFrame(false, NULL)) {
    gif.reset();
  }

  // The panel updates while the next frame is drawn
  if (display.displayFast()) {
    fps_frames++;
  }

  if (now - fps_t0 >= 5000) {
    Serial.printf("%.1f fps\n", fps_frames * 1000.0 / (now - fps_t0));
    fps_frames = 0;
    fps_t0 = now;
  }
}
