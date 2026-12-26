// SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
//
// SPDX-License-Identifier: MIT

// Spin a teapot animation on the 1.54" 200x200 e-ink display with fast partial
// updates. The frames are stored as run-length coded XOR deltas (see
// teapot_frames.h), so no GIF library is needed. Each loop decodes the next
// delta into a RAM copy of the frame and draws only the bits that changed.
// displayFast() sends only those pixels.
//
// Fast updates exceed panel makers' refresh limits, and long-term wear on the
// panel is unknown.

#include "Adafruit_ThinkInk.h"
#include "teapot_frames.h"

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

#define FRAME_W 200
#define FRAME_ROW_BYTES 25 // 200 pixels, 8 per byte
#define FRAME_BYTES (FRAME_ROW_BYTES * FRAME_W)

ThinkInk_154_Mono_D67 display(EPD_DC, EPD_RESET, EPD_CS, -1, EPD_BUSY,
                              EPD_SPI);

uint32_t last_wipe, last_clean, fps_t0;
uint16_t fps_frames;

// RAM copy of the frame on screen, row-major, bit 1 = white. The display
// buffer is protected in the library, so changes are drawn with drawPixel().
uint8_t frame_buf[FRAME_BYTES];
uint32_t rle_pos; // read position in teapot_frames

// XOR one delta byte into the frame and draw each bit that flipped.
void apply_delta(uint16_t k, uint8_t d) {
  frame_buf[k] ^= d;
  uint16_t y = k / FRAME_ROW_BYTES;
  uint16_t x0 = (k % FRAME_ROW_BYTES) * 8;
  for (uint8_t j = 0; j < 8; j++) {
    if (d & (0x80 >> j)) {
      bool white = frame_buf[k] & (0x80 >> j);
      display.drawPixel(x0 + j, y, white ? EPD_WHITE : EPD_BLACK);
    }
  }
}

// Decode one XOR delta from teapot_frames and draw it. Each delta is exactly
// FRAME_BYTES output bytes. Header bit 7 set is a zero run, clear is a literal
// run. After the last delta, the read position jumps back to the loop start.
void decode_next_frame() {
  uint16_t k = 0;
  while (k < FRAME_BYTES) {
    uint8_t h = pgm_read_byte(&teapot_frames[rle_pos++]);
    if (h & 0x80) {
      k += (h & 0x7F) + 1; // unchanged bytes
    } else {
      uint8_t n = h + 1;
      for (uint8_t i = 0; i < n; i++) {
        apply_delta(k++, pgm_read_byte(&teapot_frames[rle_pos++]));
      }
    }
  }
  if (rle_pos >= sizeof(teapot_frames)) {
    rle_pos = TEAPOT_LOOP_OFFSET;
  }
}

void setup() {
  Serial.begin(115200);
  display.begin(THINKINK_MONO);
  display.clearBuffer();
  memset(frame_buf, 0xFF, sizeof(frame_buf)); // all white, like clearBuffer()
  rle_pos = 0;
  decode_next_frame(); // frame 0, then the loop starts at delta 1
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

  // Draw the next frame, starting over at the end of the animation
  decode_next_frame();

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
