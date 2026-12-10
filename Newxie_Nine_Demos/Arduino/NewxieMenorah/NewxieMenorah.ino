// SPDX-FileCopyrightText: 2026 Limor Fried for Adafruit Industries
//
// SPDX-License-Identifier: MIT
//
// Newxie Nine Menorah
//
// Nine Newxie displays show flickering candle flames. Tap the touch pad under
// a display to light that candle or put it out. The board remembers which
// candles are lit, even after it is unplugged.

#include <Adafruit_ST7789.h>
#include <Adafruit_MPR121.h>
#include <Preferences.h>
#include <miniz.h>
#include "driver/spi_master.h"
#include "CandleAnimation.h"

const uint16_t WIDTH = 135;
const uint16_t HEIGHT = 240;
const size_t SCREEN_PIXELS = WIDTH * HEIGHT;
const size_t SCREEN_BYTES = SCREEN_PIXELS * sizeof(uint16_t);
const uint32_t SPI_CLOCK_HZ = 40000000;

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

uint8_t *flameFrames;       // the unpacked animation, in PSRAM
uint16_t *nextFlamePixels;  // the following frame, blended in for smoothness

Adafruit_MPR121 touch;
bool touchReady = false;
uint16_t lastTouched = 0;
Preferences savedState;
bool lit[NEWXIE_COUNT];

void setup() {
  Serial.begin(115200);
  Serial.println("Newxie Nine Menorah");

  // Keep every display deselected and dark while starting up.
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    digitalWrite(NEWXIE_CS[i], HIGH);
    pinMode(NEWXIE_CS[i], OUTPUT);
    digitalWrite(NEWXIE_BL[i], LOW);
    pinMode(NEWXIE_BL[i], OUTPUT);
  }

  // DMA can only send from internal RAM, so claim those buffers first.
  for (uint8_t bus = 0; bus < 2; bus++) {
    screenBuffers[bus] = (uint16_t *)heap_caps_malloc(SCREEN_BYTES, MALLOC_CAP_DMA);
  }
  nextFlamePixels = (uint16_t *)heap_caps_malloc(SCREEN_BYTES, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (!screenBuffers[0] || !screenBuffers[1] || !nextFlamePixels) {
    stopWithError("Not enough RAM for the screen buffers.");
  }
  unpackFlame();

  loadLitCandles();
  startTouch();
  startDisplays();
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) digitalWrite(NEWXIE_BL[i], lit[i]);
}

void loop() {
  checkTouchPads();

  uint32_t now = millis();
  // Move every display's drawing position back to the top-left corner.
  sendToAllDisplays(ST77XX_RAMWR, nullptr, 0);

  // Refresh one display on each bus at a time: J1 with J6, J2 with J7, and so
  // on. Drawing the second screen overlaps with sending the first.
  for (uint8_t i = 0; i < 5; i++) {
    uint8_t candles[2] = {i, (uint8_t)(i + 5)};
    bool sending[2] = {false, false};
    for (uint8_t bus = 0; bus < 2; bus++) {
      uint8_t candle = candles[bus];
      if (candle < NEWXIE_COUNT && lit[candle]) {
        drawFlame(candle, now, screenBuffers[bus]);
        startTransfer(bus, candle);
        sending[bus] = true;
      }
    }
    for (uint8_t bus = 0; bus < 2; bus++) {
      if (sending[bus]) finishTransfer(bus, candles[bus]);
    }
  }
  delay(1);
}

void stopWithError(const char *message) {
  while (true) {
    Serial.println(message);
    delay(1000);
  }
}

// The animation is stored zlib-compressed in flash
void unpackFlame() {
  flameFrames = (uint8_t *)ps_malloc(FLAME_UNPACKED_BYTES);
  if (!flameFrames) stopWithError("Not enough PSRAM for the flame animation.");
  static tinfl_decompressor inflater;  // static: it is too large for the stack
  tinfl_init(&inflater);
  size_t packedBytes = sizeof(flamePacked);
  size_t unpackedBytes = FLAME_UNPACKED_BYTES;
  tinfl_status status = tinfl_decompress(
      &inflater, flamePacked, &packedBytes, flameFrames, flameFrames, &unpackedBytes,
      TINFL_FLAG_PARSE_ZLIB_HEADER | TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF);
  if (status != TINFL_STATUS_DONE || unpackedBytes != FLAME_UNPACKED_BYTES) {
    stopWithError("Could not unpack the flame animation.");
  }
}

void loadLitCandles() {
  savedState.begin("menorah", false);
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) lit[i] = true;  // first run: all lit
  if (savedState.isKey("lit")) savedState.getBytes("lit", lit, sizeof(lit));
}

void startTouch() {
  touchReady = touch.begin(0x5A, &Wire, 12, 6, true);
  if (touchReady) {
    lastTouched = touch.touched();
  } else {
    Serial.println("Touch sensor not found. Candles will stay as they are.");
  }
}

void startDisplays() {
  // 1. Send each display its startup commands with the Adafruit library.
  SPI.begin(SCK, -1, MOSI, -1);
  secondSPI.begin(TFT_SCK2, -1, TFT_MOSI2, -1);
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    displays[i].init(WIDTH, HEIGHT);
    displays[i].setRotation(2);
    displays[i].fillScreen(ST77XX_BLACK);
  }
  SPI.end();
  secondSPI.end();

  // 2. Hand both buses over to the ESP32 SPI driver for DMA transfers.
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

  // 3. Set every display's drawing window to the whole screen. In this
  //    rotation the visible area is columns 52-186 and rows 40-279.
  uint8_t columns[] = {0, 52, 0, 186};
  uint8_t rows[] = {0, 40, 1, 23};  // 279 = 1 * 256 + 23
  sendToAllDisplays(ST77XX_CASET, columns, sizeof(columns));
  sendToAllDisplays(ST77XX_RASET, rows, sizeof(rows));
}

void checkTouchPads() {
  if (!touchReady) return;
  uint16_t touched = touch.touched();
  uint16_t newlyTouched = touched & ~lastTouched;
  lastTouched = touched;

  bool changed = false;
  for (uint8_t i = 0; i < NEWXIE_COUNT; i++) {
    if (newlyTouched & (1 << NEWXIE_TOUCH[i])) {
      lit[i] = !lit[i];
      digitalWrite(NEWXIE_BL[i], lit[i]);
      Serial.printf("Candle %u %s\n", i + 1, lit[i] ? "lit" : "out");
      changed = true;
    }
  }
  if (changed) savedState.putBytes("lit", lit, sizeof(lit));
}

void drawFlame(uint8_t candle, uint32_t now, uint16_t *pixels) {
  // Start each candle at a different point in the loop so they don't match.
  uint16_t frame = (now / FLAME_FRAME_MS + candle * 29) % FLAME_FRAME_COUNT;
  uint8_t mix = (now % FLAME_FRAME_MS) * 32 / FLAME_FRAME_MS;  // 0 to 31
  decodeFrame(frame, pixels);
  if (mix) {
    decodeFrame((frame + 1) % FLAME_FRAME_COUNT, nextFlamePixels);
    blendPixels(pixels, nextFlamePixels, SCREEN_PIXELS, mix);
  }
}

void decodeFrame(uint16_t frame, uint16_t *pixels) {
  const uint8_t *data = flameFrames + flameFrameStart[frame];
  const uint8_t *end = flameFrames + flameFrameStart[frame + 1];
  while (data < end) {
    uint8_t count = *data++;
    if (count >= 128) {
      uint16_t color = flamePalette[*data++];
      for (count -= 128; count > 0; count--) *pixels++ = color;
    } else {
      for (; count > 0; count--) *pixels++ = flamePalette[*data++];
    }
  }
}

void blendPixels(uint16_t *first, const uint16_t *second, size_t count, uint8_t amount) {
  for (size_t i = 0; i < count; i++) {
    if (first[i] == second[i]) continue;
    uint32_t a = __builtin_bswap16(first[i]);
    uint32_t b = __builtin_bswap16(second[i]);
    a = (a | (a << 16)) & 0x07E0F81F;
    b = (b | (b << 16)) & 0x07E0F81F;
    uint32_t mixed = ((a * (32 - amount) + b * amount) / 32) & 0x07E0F81F;
    first[i] = __builtin_bswap16((uint16_t)(mixed | (mixed >> 16)));
  }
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

void startTransfer(uint8_t bus, uint8_t candle) {
  digitalWrite(NEWXIE_CS[candle], LOW);
  for (uint8_t half = 0; half < 2; half++) {
    transfers[bus][half] = {};
    transfers[bus][half].length = SCREEN_BYTES / 2 * 8;  // in bits
    transfers[bus][half].tx_buffer = screenBuffers[bus] + half * SCREEN_PIXELS / 2;
    ESP_ERROR_CHECK(spi_device_queue_trans(spiBus[bus], &transfers[bus][half], portMAX_DELAY));
  }
}

void finishTransfer(uint8_t bus, uint8_t candle) {
  spi_transaction_t *done;
  for (uint8_t half = 0; half < 2; half++) {
    ESP_ERROR_CHECK(spi_device_get_trans_result(spiBus[bus], &done, portMAX_DELAY));
  }
  digitalWrite(NEWXIE_CS[candle], HIGH);
}
