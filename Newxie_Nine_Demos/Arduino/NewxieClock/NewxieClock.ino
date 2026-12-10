// SPDX-FileCopyrightText: 2026 Limor Fried for Adafruit Industries
//
// SPDX-License-Identifier: MIT
//
// Newxie Nine Flip Clock
//
// Shows the time across nine Newxie displays as flip-clock cards:
//   H  H  :  M  M  :  S  S  AM/PM
// The time comes from the internet over Wi-Fi and stays in sync on its own.

#include <Adafruit_ST7789.h>
#include <Fonts/FreeSansBold24pt7b.h>
#include <WiFi.h>
#include <time.h>
#include "driver/spi_master.h"

const char *WIFI_SSID = "your-ssid-here";
const char *WIFI_PASSWORD = "your-password-here";

// Your time zone. Daylight saving time is handled automatically. Examples:
//   US Eastern      "EST5EDT,M3.2.0,M11.1.0"
//   US Central      "CST6CDT,M3.2.0,M11.1.0"
//   US Mountain     "MST7MDT,M3.2.0,M11.1.0"
//   Arizona         "MST7"
//   US Pacific      "PST8PDT,M3.2.0,M11.1.0"
//   US Alaska       "AKST9AKDT,M3.2.0,M11.1.0"
//   US Hawaii       "HST10"
//   London          "GMT0BST,M3.5.0/1,M10.5.0"
//   Central Europe  "CET-1CEST,M3.5.0,M10.5.0/3"
//   UTC             "UTC0"
const char *TIME_ZONE = "EST5EDT,M3.2.0,M11.1.0";

// How long one card takes to flip, in milliseconds.
const uint32_t FLIP_MS = 450;

// Card colors (RGB565).
const uint16_t CARD_COLOR = 0x2104;   // dark gray
const uint16_t EDGE_COLOR = 0x4208;
const uint16_t TEXT_COLOR = 0xF7BD;   // warm white
const uint16_t HINGE_COLOR = 0x630C;

const uint16_t WIDTH = 135;  // display size in portrait orientation
const uint16_t HEIGHT = 240;
const uint16_t HINGE_Y = HEIGHT / 2;  // where each card folds
const size_t SCREEN_PIXELS = WIDTH * HEIGHT;
const size_t SCREEN_BYTES = SCREEN_PIXELS * sizeof(uint16_t);
const uint32_t SPI_CLOCK_HZ = 40000000;

// Every card the clock can show. Cards 0-9 are the digits.
const char *CARD_TEXT[] = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
                           ":", "AM", "PM", "-", " "};
enum : uint8_t { COLON = 10, AM, PM, DASH, BLANK, CARD_COUNT };

// What the displays show until the clock has the time.
const uint8_t WAITING[NEWXIE_COUNT] = {DASH, DASH, COLON, DASH, DASH, COLON, DASH, DASH, BLANK};

class NewxieDisplay : public Adafruit_ST7789 {
public:
  NewxieDisplay(SPIClass *bus, uint8_t cs) : Adafruit_ST7789(bus, cs, TFT_DC, -1) {}
  // Send the one-time startup commands at a slow, reliable 4 MHz.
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
spi_device_handle_t spiBus[2];
spi_transaction_t transfers[2][2];  // must stay in memory until each transfer ends
uint16_t *screenBuffers[2];         // one full screen of pixels per bus

uint16_t *cards;
uint8_t showing[NEWXIE_COUNT];     // the card each display shows
uint8_t previous[NEWXIE_COUNT];    // the card it is flipping away from
uint32_t flipStarted[NEWXIE_COUNT];
bool finished[NEWXIE_COUNT];       // true once the finished card has been sent
bool timeStarted = false;
bool haveTime = false;
time_t lastSecond = 0;

void setup() {
  Serial.begin(115200);
  Serial.println("Newxie Nine Flip Clock");

  // Keep every display deselected and dark while starting up.
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    digitalWrite(NEWXIE_CS[i], HIGH);
    pinMode(NEWXIE_CS[i], OUTPUT);
    digitalWrite(NEWXIE_BL[i], LOW);
    pinMode(NEWXIE_BL[i], OUTPUT);
  }

  makeCards();
  for (uint8_t bus = 0; bus < 2; bus++) {
    screenBuffers[bus] = (uint16_t *)heap_caps_malloc(SCREEN_BYTES, MALLOC_CAP_DMA);
    if (!screenBuffers[bus]) stopWithError("Not enough RAM for the screen buffers.");
  }
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) showing[i] = previous[i] = WAITING[i];

  startDisplays();

  Serial.printf("Connecting to %s...\n", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void loop() {
  // Once Wi-Fi connects, start getting internet time
  if (!timeStarted && WiFi.status() == WL_CONNECTED) {
    Serial.println("Wi-Fi connected. Getting the time...");
    configTzTime(TIME_ZONE, "pool.ntp.org", "time.nist.gov");
    timeStarted = true;
  }
  static uint32_t lastReminder = 0;
  if (!timeStarted && millis() - lastReminder >= 10000) {
    lastReminder = millis();
    Serial.println("Still connecting. Check WIFI_SSID and WIFI_PASSWORD at the top of the sketch.");
  }

  time_t now = time(nullptr);
  if (now != lastSecond) {
    lastSecond = now;
    showTime(now);
  }
  drawChangedDisplays();
  delay(1);
}

void stopWithError(const char *message) {
  while (true) {
    Serial.println(message);
    delay(1000);
  }
}

void makeCards() {
  cards = (uint16_t *)ps_malloc(CARD_COUNT * SCREEN_BYTES);
  GFXcanvas16 *canvas = new GFXcanvas16(WIDTH, HEIGHT);
  if (!cards || !canvas->getBuffer()) stopWithError("Not enough memory for the clock cards.");

  canvas->setTextWrap(false);
  canvas->setFont(&FreeSansBold24pt7b);
  canvas->setTextColor(TEXT_COLOR);
  for (uint8_t card = 0; card < CARD_COUNT; card++) {
    canvas->fillScreen(ST77XX_BLACK);
    canvas->fillRoundRect(8, 18, 119, 204, 9, CARD_COLOR);
    canvas->drawRoundRect(8, 18, 119, 204, 9, EDGE_COLOR);

    // Center the text. AM and PM are smaller so they fit.
    canvas->setTextSize(card == AM || card == PM ? 1 : 3);
    int16_t x, y;
    uint16_t w, h;
    canvas->getTextBounds(CARD_TEXT[card], 0, 0, &x, &y, &w, &h);
    canvas->setCursor((WIDTH - w) / 2 - x, (HEIGHT - h) / 2 - y);
    canvas->print(CARD_TEXT[card]);

    // The split across the middle, with a hinge pin at each side.
    canvas->fillRect(8, HINGE_Y - 1, 119, 2, ST77XX_BLACK);
    canvas->fillCircle(9, HINGE_Y, 3, HINGE_COLOR);
    canvas->fillCircle(125, HINGE_Y, 3, HINGE_COLOR);

    canvas->byteSwap();  // the displays take each color's two bytes swapped
    memcpy(cardImage(card), canvas->getBuffer(), SCREEN_BYTES);
  }
  delete canvas;
}

void startDisplays() {
  SPI.begin(SCK, -1, MOSI, -1);
  secondSPI.begin(TFT_SCK2, -1, TFT_MOSI2, -1);
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    displays[i].init(WIDTH, HEIGHT);
    displays[i].setRotation(2);
    displays[i].fillScreen(ST77XX_BLACK);
  }
  SPI.end();
  secondSPI.end();

  const spi_host_device_t hosts[2] = {SPI2_HOST, SPI3_HOST};
  const int mosiPins[2] = {MOSI, TFT_MOSI2};
  const int clockPins[2] = {SCK, TFT_SCK2};
  for (uint8_t bus = 0; bus < 2; bus++) {
    spi_bus_config_t config = {};
    config.mosi_io_num = mosiPins[bus];
    config.sclk_io_num = clockPins[bus];
    config.miso_io_num = -1;
    config.quadwp_io_num = -1;
    config.quadhd_io_num = -1;
    config.max_transfer_sz = SCREEN_BYTES;
    ESP_ERROR_CHECK(spi_bus_initialize(hosts[bus], &config, SPI_DMA_CH_AUTO));

    spi_device_interface_config_t device = {};
    device.clock_speed_hz = SPI_CLOCK_HZ;
    device.mode = 0;
    device.spics_io_num = -1;  // the sketch drives the chip selects itself
    device.queue_size = 2;
    device.flags = SPI_DEVICE_HALFDUPLEX;
    ESP_ERROR_CHECK(spi_bus_add_device(hosts[bus], &device, &spiBus[bus]));
  }

  uint8_t columns[] = {0, 52, 0, 186};
  uint8_t rows[] = {0, 40, 1, 23};  // 279 = 1 * 256 + 23
  sendToAllDisplays(ST77XX_CASET, columns, sizeof(columns));
  sendToAllDisplays(ST77XX_RASET, rows, sizeof(rows));

  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) digitalWrite(NEWXIE_BL[i], HIGH);
}

uint16_t *cardImage(uint8_t card) {
  return cards + card * SCREEN_PIXELS;
}

void showTime(time_t now) {
  struct tm local;
  localtime_r(&now, &local);
  uint8_t next[NEWXIE_COUNT];
  if (local.tm_year + 1900 < 2024) {
    memcpy(next, WAITING, sizeof(next));  // no internet time yet
  } else {
    if (!haveTime) Serial.println("Got the time.");
    haveTime = true;
    uint8_t hour = local.tm_hour % 12;
    if (hour == 0) hour = 12;
    next[0] = hour >= 10 ? 1 : BLANK;
    next[1] = hour % 10;
    next[2] = COLON;
    next[3] = local.tm_min / 10;
    next[4] = local.tm_min % 10;
    next[5] = COLON;
    next[6] = local.tm_sec / 10;
    next[7] = local.tm_sec % 10;
    next[8] = local.tm_hour < 12 ? AM : PM;
  }
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    if (next[i] != showing[i]) {
      previous[i] = showing[i];
      showing[i] = next[i];
      flipStarted[i] = millis();
      finished[i] = false;
    }
  }
}

// Send a new picture to every display that is flipping or not yet up to date.
void drawChangedDisplays() {
  bool anyChanged = false;
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    if (!finished[i]) anyChanged = true;
  }
  if (!anyChanged) return;

  sendToAllDisplays(ST77XX_RAMWR, nullptr, 0);

  for (uint8_t i = 0; i < 5; i++) {
    uint8_t screens[2] = {i, (uint8_t)(i + 5)};
    bool sending[2] = {false, false};
    for (uint8_t bus = 0; bus < 2; bus++) {
      uint8_t screen = screens[bus];
      if (screen < NEWXIE_COUNT && !finished[screen]) {
        drawCard(screen, screenBuffers[bus]);
        startTransfer(bus, screen);
        sending[bus] = true;
      }
    }
    for (uint8_t bus = 0; bus < 2; bus++) {
      if (sending[bus]) finishTransfer(bus, screens[bus]);
    }
  }
}

// Draw one display's card, partway through its flip if it is flipping.
void drawCard(uint8_t screen, uint16_t *pixels) {
  const uint16_t *newCard = cardImage(showing[screen]);
  uint32_t age = millis() - flipStarted[screen];
  if (age >= FLIP_MS) {
    memcpy(pixels, newCard, SCREEN_BYTES);
    finished[screen] = true;
    return;
  }
  const uint16_t *oldCard = cardImage(previous[screen]);

  memcpy(pixels, newCard, SCREEN_BYTES / 2);
  memcpy(pixels + HINGE_Y * WIDTH, oldCard + HINGE_Y * WIDTH, SCREEN_BYTES / 2);

  float progress = age / (float)FLIP_MS;
  float squash = fabsf(cosf(progress * PI));  // 1 = facing you, 0 = edge-on
  int flapHeight = HINGE_Y * squash;
  const uint16_t *flap;
  int flapTop, sourceTop;
  if (progress < 0.5f) {
    flap = oldCard;
    sourceTop = 0;
    flapTop = HINGE_Y - flapHeight;
  } else {
    flap = newCard;
    sourceTop = HINGE_Y;
    flapTop = HINGE_Y;
  }
  uint8_t brightness = 16 + squash * 16;  // out of 32
  for (int y = 0; y < flapHeight; y++) {
    const uint16_t *sourceRow = flap + (sourceTop + y * HINGE_Y / flapHeight) * WIDTH;
    uint16_t *row = pixels + (flapTop + y) * WIDTH;
    for (int x = 0; x < WIDTH; x++) row[x] = dimPixel(sourceRow[x], brightness);
  }
  // Keep the split between the halves dark.
  memset(pixels + (HINGE_Y - 1) * WIDTH, 0, 2 * WIDTH * sizeof(uint16_t));
}

uint16_t dimPixel(uint16_t pixel, uint8_t brightness) {
  uint32_t color = __builtin_bswap16(pixel);
  color = (color | (color << 16)) & 0x07E0F81F;
  color = ((color * brightness) / 32) & 0x07E0F81F;
  return __builtin_bswap16((uint16_t)(color | (color >> 16)));
}

void sendToAllDisplays(uint8_t command, const uint8_t *data, size_t length) {
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) digitalWrite(NEWXIE_CS[i], LOW);
  digitalWrite(TFT_DC, LOW);
  for (uint8_t bus = 0; bus < 2; bus++) {
    spi_transaction_t transfer = {};
    transfer.length = 8;  // in bits
    transfer.tx_buffer = &command;
    ESP_ERROR_CHECK(spi_device_polling_transmit(spiBus[bus], &transfer));
  }
  digitalWrite(TFT_DC, HIGH);  // stays high
  if (length) {
    for (uint8_t bus = 0; bus < 2; bus++) {
      spi_transaction_t transfer = {};
      transfer.length = length * 8;
      transfer.tx_buffer = data;
      ESP_ERROR_CHECK(spi_device_polling_transmit(spiBus[bus], &transfer));
    }
  }
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) digitalWrite(NEWXIE_CS[i], HIGH);
}

void startTransfer(uint8_t bus, uint8_t screen) {
  digitalWrite(NEWXIE_CS[screen], LOW);
  for (uint8_t half = 0; half < 2; half++) {
    transfers[bus][half] = {};
    transfers[bus][half].length = SCREEN_BYTES / 2 * 8;  // in bits
    transfers[bus][half].tx_buffer = screenBuffers[bus] + half * SCREEN_PIXELS / 2;
    ESP_ERROR_CHECK(spi_device_queue_trans(spiBus[bus], &transfers[bus][half], portMAX_DELAY));
  }
}

void finishTransfer(uint8_t bus, uint8_t screen) {
  spi_transaction_t *done;
  for (uint8_t half = 0; half < 2; half++) {
    ESP_ERROR_CHECK(spi_device_get_trans_result(spiBus[bus], &done, portMAX_DELAY));
  }
  digitalWrite(NEWXIE_CS[screen], HIGH);
}
