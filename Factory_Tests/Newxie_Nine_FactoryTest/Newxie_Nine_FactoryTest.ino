// SPDX-FileCopyrightText: 2026 Limor Fried for Adafruit Industries
//
// SPDX-License-Identifier: MIT
//
// Newxie Nine Factory Test
//
// Each display shows "NEWXIE", its number, and "TOUCH TO DIM". Tap the touch
// pad under a display to step its brightness: 100% -> 50% -> 25% -> off -> 100%.
// Each change is printed to the Serial Monitor

#include <Adafruit_ST7789.h>
#include <Adafruit_MPR121.h>

const uint16_t WIDTH = 135;  // display size in portrait orientation
const uint16_t HEIGHT = 240;

// Each tap moves a display to the next brightness in this list.
const uint8_t BRIGHTNESS_STEPS[] = {100, 50, 25, 0};
const uint8_t STEP_COUNT = sizeof(BRIGHTNESS_STEPS);
uint8_t brightnessStep[NEWXIE_COUNT];  // all start at step 0: 100%

class NewxieDisplay : public Adafruit_ST7789 {
public:
  NewxieDisplay(SPIClass *bus, uint8_t cs) : Adafruit_ST7789(bus, cs, TFT_DC, -1) {}
  void begin(uint32_t frequency = 0) override { Adafruit_ST7789::begin(4000000); }
};

// Sockets J1-J5 are on the first SPI bus, J6-J9 on the second.
SPIClass secondSPI(HSPI);
NewxieDisplay displays[NEWXIE_COUNT] = {
  {&SPI, NEWXIE_CS[0]}, {&SPI, NEWXIE_CS[1]}, {&SPI, NEWXIE_CS[2]},
  {&SPI, NEWXIE_CS[3]}, {&SPI, NEWXIE_CS[4]},
  {&secondSPI, NEWXIE_CS[5]}, {&secondSPI, NEWXIE_CS[6]},
  {&secondSPI, NEWXIE_CS[7]}, {&secondSPI, NEWXIE_CS[8]}
};

hw_timer_t *backlightTimer;
volatile uint8_t onTicks[NEWXIE_COUNT];

void ARDUINO_ISR_ATTR updateBacklights() {
  static uint8_t tick = 0;
  tick = (tick + 1) % 4;
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    digitalWrite(NEWXIE_BL[i], tick < onTicks[i]);
  }
}

void setBrightness(uint8_t screen, uint8_t percent) {
  onTicks[screen] = percent / 25;  // 100% = 4 ticks, 50% = 2, 25% = 1, 0% = 0
}

Adafruit_MPR121 touch;
bool touchReady = false;
uint16_t lastTouched = 0;

void setup() {
  Serial.begin(115200);

  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    digitalWrite(NEWXIE_CS[i], HIGH);
    pinMode(NEWXIE_CS[i], OUTPUT);
    digitalWrite(NEWXIE_BL[i], LOW);
    pinMode(NEWXIE_BL[i], OUTPUT);
  }

  SPI.begin(SCK, -1, MOSI, -1);
  secondSPI.begin(TFT_SCK2, -1, TFT_MOSI2, -1);
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    displays[i].init(WIDTH, HEIGHT);
    displays[i].setRotation(2);
    displays[i].setSPISpeed(40000000);
    drawScreen(i);
  }

  touchReady = touch.begin(0x5A, &Wire, 12, 6, true);
  if (touchReady) {
    lastTouched = touch.touched();
  } else {
    Serial.println("Touch sensor not found.");
  }

  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) setBrightness(i, 100);
  backlightTimer = timerBegin(1000000);  // count in microseconds
  timerAttachInterrupt(backlightTimer, &updateBacklights);
  timerAlarm(backlightTimer, 250, true, 0);  // every 250 microseconds, forever

  Serial.println("Newxie Nine Demo: touch a pad to dim its screen.");
}

void loop() {
  if (!touchReady) return;

  uint16_t touched = touch.touched();
  uint16_t newlyTouched = touched & ~lastTouched;
  lastTouched = touched;

  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    if (newlyTouched & (1 << NEWXIE_TOUCH[i])) {
      brightnessStep[i] = (brightnessStep[i] + 1) % STEP_COUNT;
      uint8_t percent = BRIGHTNESS_STEPS[brightnessStep[i]];
      setBrightness(i, percent);
      Serial.printf("Screen %u: %u%%\n", i + 1, percent);
    }
  }
  delay(10);
}

void drawScreen(uint8_t screen) {
  NewxieDisplay &tft = displays[screen];
  tft.fillScreen(ST77XX_BLACK);
  tft.setTextColor(ST77XX_WHITE);

  drawCentered(tft, "NEWXIE", 30, 2);        // 14 pixels tall, near the top
  char number[] = {char('1' + screen), '\0'};
  drawCentered(tft, number, 85, 10);         // 70 pixels tall, in the middle
  drawCentered(tft, "TOUCH TO DIM", 203, 1); // 7 pixels tall, near the bottom
}

void drawCentered(Adafruit_ST7789 &tft, const char *text, int16_t y, uint8_t size) {
  tft.setTextSize(size);
  int16_t left, top;
  uint16_t width, height;
  tft.getTextBounds(text, 0, y, &left, &top, &width, &height);
  tft.setCursor((tft.width() - (width - size)) / 2, y);
  tft.print(text);
}
