// SPDX-FileCopyrightText: 2026 Mikey Sklar for Adafruit Industries
//
// SPDX-License-Identifier: MIT

// 4-gray panel info card for the 1.54" 200x200 SSD1681 E-Ink display (#4196,
// ribbon P154030-MF1-B). Flashes a card with the panel's size, chipset,
// product #, and ribbon label, plus a 4-level gray ramp.

#include "Adafruit_ThinkInk.h"

#if defined(ARDUINO_ADAFRUIT_FEATHER_RP2040_THINKINK)
#define EPD_DC PIN_EPD_DC       // ThinkInk 24-pin connector DC
#define EPD_CS PIN_EPD_CS       // ThinkInk 24-pin connector CS
#define EPD_BUSY PIN_EPD_BUSY   // ThinkInk 24-pin connector Busy
#define SRAM_CS -1              // use onboard RAM
#define EPD_RESET PIN_EPD_RESET // ThinkInk 24-pin connector Reset
#define EPD_SPI &SPI1           // secondary SPI for ThinkInk
#elif defined(ARDUINO_ADAFRUIT_FEATHER_ESP32S3) ||                             \
    defined(ARDUINO_ADAFRUIT_FEATHER_ESP32S3_NOPSRAM)
#define EPD_DC 10    // Feather ESP32-S3 D10
#define EPD_CS 9     // Feather ESP32-S3 D9
#define EPD_BUSY 12  // Feather ESP32-S3 D12
#define SRAM_CS -1   // use onboard RAM
#define EPD_RESET 11 // Feather ESP32-S3 D11
#define EPD_SPI &SPI // primary SPI
#else
#define EPD_DC 10
#define EPD_CS 9
#define EPD_BUSY 7
#define SRAM_CS 6
#define EPD_RESET 8
#define EPD_SPI &SPI
#endif

// 1.54" 200x200 4-gray, SSD1681 (#4196, ribbon P154030-MF1-B)
ThinkInk_154_Grayscale4_M05 display(EPD_DC, EPD_RESET, EPD_CS, SRAM_CS,
                                    EPD_BUSY, EPD_SPI);

#define CARD_FONT_TITLE 1
#define CARD_FONT_BODY 2

void setup() {
  display.begin(THINKINK_GRAYSCALE4);
  display.setRotation(3); // match the mono class; gray4 mode leaves rotation 0
  display.clearBuffer();
  display.fillScreen(EPD_WHITE);

  const int16_t w = display.width();
  const int16_t h = display.height();
  const int16_t pad = 6;
  const int16_t row = CARD_FONT_BODY * 8 + 4;

  display.setTextColor(EPD_BLACK);
  display.setTextSize(CARD_FONT_TITLE);
  display.setCursor(pad, pad);
  display.print("Adafruit ThinkInk");

  int16_t y = pad + CARD_FONT_TITLE * 8 + 6;
  display.setTextSize(CARD_FONT_BODY);
  display.setCursor(pad, y);
  display.print("1.54\" 200x200");
  y += row;
  display.setCursor(pad, y);
  display.print("SSD1681  #4196");
  y += row;
  display.setCursor(pad, y);
  display.print("P154030-MF1-B");
  y += row;
  display.setCursor(pad, y);
  display.print("4-Gray");
  y += row;

  // 4-level gray ramp: black | dark | light | white
  const int16_t rampTop = (y + 8 < h - 16) ? (y + 8) : (h - 16);
  const int16_t rampH = h - rampTop;
  const int16_t seg = w / 4;
  const uint16_t order[4] = {EPD_BLACK, EPD_DARK, EPD_LIGHT, EPD_WHITE};
  for (int i = 0; i < 4; i++) {
    int16_t x = i * seg;
    display.fillRect(x, rampTop, (i < 3) ? seg : (w - x), rampH, order[i]);
  }
  display.drawRect(0, rampTop, w, rampH, EPD_BLACK);
  for (int i = 1; i < 4; i++) {
    display.drawFastVLine(i * seg, rampTop, rampH, EPD_BLACK);
  }

  display.display();
}

void loop() {}
