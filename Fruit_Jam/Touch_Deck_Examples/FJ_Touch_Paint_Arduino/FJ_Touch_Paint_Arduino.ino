// SPDX-FileCopyrightText: 2023 Limor Fried/Ladyada for Adafruit Industries
// SPDX-License-Identifier: MIT

/***************************************************
  Touchscreen painting example: ILI9341 + TSC2007
  Based on Adafruit's TFT FeatherWing V2 paint example.
  Pins defined for Fruit Jam Touch Deck
 ****************************************************/

#include <Adafruit_GFX.h>
#include <SPI.h>
#include <Wire.h>
#include <Adafruit_ILI9341.h>
#include <Adafruit_TSC2007.h>
#include <hardware/spi.h>

// Calibration data for raw touch -> screen coordinates
#define TS_MINX 150
#define TS_MINY 130
#define TS_MAXX 3800
#define TS_MAXY 4000
#define TS_MIN_PRESSURE 200

Adafruit_TSC2007 ts;

// Same pins that worked in CircuitPython (D6 / D7)
#define TFT_CS 6
#define TFT_DC 7
// CS, DC, MOSI, SCK, RST, MISO
Adafruit_ILI9341 tft = Adafruit_ILI9341(&SPI1, TFT_DC, TFT_CS);

// Size of the color selection boxes and the paintbrush size
#define BOXSIZE 40
#define PENRADIUS 3
uint16_t oldcolor, currentcolor;

const uint16_t boxColors[6] = {
  ILI9341_RED, ILI9341_YELLOW, ILI9341_GREEN,
  ILI9341_CYAN, ILI9341_BLUE, ILI9341_MAGENTA
};

void drawPalette() {
  for (int i = 0; i < 6; i++) {
    tft.fillRect(BOXSIZE * i, 0, BOXSIZE, BOXSIZE, boxColors[i]);
  }
}

void setup(void) {
  Serial.begin(115200);
  // Wait up to 3 s for the Serial Monitor so early messages aren't lost
  unsigned long start = millis();
  while (!Serial && (millis() - start < 3000)) delay(10);

  Serial.println("Starting display...");
  tft.begin();
  Serial.printf("GFX writes to: %s\n", __SPI0_DEVICE == spi1 ? "spi1" : "spi0");
  Serial.printf("spi0 enabled: %d  spi1 enabled: %d\n",
                (spi_get_hw(spi0)->cr1 & SPI_SSPCR1_SSE_BITS) != 0,
                (spi_get_hw(spi1)->cr1 & SPI_SSPCR1_SSE_BITS) != 0);

  // Draw BEFORE starting touch: if the screen turns black with color boxes,
  // the display is working and any remaining problem is on the touch side.
  tft.fillScreen(ILI9341_BLACK);
  drawPalette();
  tft.drawRect(0, 0, BOXSIZE, BOXSIZE, ILI9341_WHITE);
  currentcolor = ILI9341_RED;
  Serial.println("Display started");

  if (!ts.begin()) {
    Serial.println("Couldn't start touchscreen controller (TSC2007 at 0x48)");
    tft.setTextColor(ILI9341_WHITE);
    tft.setTextSize(2);
    tft.setCursor(10, 150);
    tft.println("Touch not found!");
    while (1) delay(10);
  }
  Serial.println("Touchscreen started");
}

void loop() {
  uint16_t rawx, rawy, z1, z2;
  if (ts.read_touch(&rawx, &rawy, &z1, &z2) && (z1 > TS_MIN_PRESSURE)) {

    Serial.print("Touch point: (");
    Serial.print(rawx); Serial.print(", ");
    Serial.print(rawy); Serial.print(", ");
    Serial.print(z1); Serial.print(" / ");
    Serial.print(z2); Serial.println(")");

    // Signed ints + constrain: raw readings below TS_MIN* would otherwise
    // wrap around to huge unsigned numbers
    int x = map(rawx, TS_MINX, TS_MAXX, 0, tft.width());
    int y = map(rawy, TS_MINY, TS_MAXY, 0, tft.height());
    x = constrain(x, 0, tft.width() - 1);
    y = constrain(y, 0, tft.height() - 1);

    if (y < BOXSIZE) {
      int box = x / BOXSIZE;
      if (box < 6 && boxColors[box] != currentcolor) {
        oldcolor = currentcolor;
        currentcolor = boxColors[box];
        drawPalette();  // clears the old highlight
        tft.drawRect(BOXSIZE * box, 0, BOXSIZE, BOXSIZE, ILI9341_WHITE);
      }
    }
    if (((y - PENRADIUS) > BOXSIZE) && ((y + PENRADIUS) < tft.height())) {
      tft.fillCircle(x, y, PENRADIUS, currentcolor);
    }
  }
}
