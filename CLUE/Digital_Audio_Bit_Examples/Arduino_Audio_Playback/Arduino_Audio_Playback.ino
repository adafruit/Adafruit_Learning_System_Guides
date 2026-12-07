// SPDX-FileCopyrightText: 2023 Ladyada for Adafruit Industries
//
// SPDX-License-Identifier: MIT

/*
  Plays a 'raw' 8-bit PCM file from flash to a MAX98357A over I2S
  on the Adafruit CLUE (nRF52840).
  Wiring: pin 0 -> LRC, pin 1 -> BCLK, pin 2 -> DIN
*/

#include "startup.h" // audio file in flash

#define PIN_LRCK 0
#define PIN_BCLK 1
#define PIN_DOUT 2

#define VOLUME_SHIFT 6  // 8 = loudest
#define BUF_WORDS 512   // samples per DMA buffer

// I2S DMA can only read RAM, so audio is copied into these in chunks
static uint32_t buf[2][BUF_WORDS];

void setup() {
  pinMode(PIN_LRCK, OUTPUT);
  pinMode(PIN_BCLK, OUTPUT);
  pinMode(PIN_DOUT, OUTPUT);
}

void loop() {
  play_i2s(startupAudioData, sizeof(startupAudioData));
  delay(1000);
}

// Copy the next chunk into a buffer: 8-bit unsigned -> 16-bit signed,
// same sample on left and right. Pads with silence past the end.
void fill(uint32_t *b, const uint8_t *data, uint32_t len, uint32_t &pos) {
  for (int i = 0; i < BUF_WORDS; i++, pos++) {
    int16_t s = (pos < len) ? (data[pos] - 128) << VOLUME_SHIFT : 0;
    b[i] = ((uint32_t)(uint16_t)s << 16) | (uint16_t)s;
  }
}

void waitForBufferSwap() {
  while (!NRF_I2S->EVENTS_TXPTRUPD) yield();
  NRF_I2S->EVENTS_TXPTRUPD = 0;
}

void play_i2s(const uint8_t *data, uint32_t len) {
  // 32 MHz / 15 / 96 = 22222 Hz (closest to the file's 22255 Hz)
  NRF_I2S->CONFIG.MODE     = I2S_CONFIG_MODE_MODE_Master;
  NRF_I2S->CONFIG.TXEN     = I2S_CONFIG_TXEN_TXEN_Enabled;
  NRF_I2S->CONFIG.MCKEN    = I2S_CONFIG_MCKEN_MCKEN_Enabled;
  NRF_I2S->CONFIG.MCKFREQ  = I2S_CONFIG_MCKFREQ_MCKFREQ_32MDIV15;
  NRF_I2S->CONFIG.RATIO    = I2S_CONFIG_RATIO_RATIO_96X;
  NRF_I2S->CONFIG.SWIDTH   = I2S_CONFIG_SWIDTH_SWIDTH_16Bit;
  NRF_I2S->CONFIG.CHANNELS = I2S_CONFIG_CHANNELS_CHANNELS_Stereo;

  NRF_I2S->PSEL.SCK   = g_ADigitalPinMap[PIN_BCLK];
  NRF_I2S->PSEL.LRCK  = g_ADigitalPinMap[PIN_LRCK];
  NRF_I2S->PSEL.SDOUT = g_ADigitalPinMap[PIN_DOUT];

  uint32_t pos = 0;
  int cur = 0;
  fill(buf[cur], data, len, pos);
  NRF_I2S->TXD.PTR = (uint32_t)buf[cur];
  NRF_I2S->RXTXD.MAXCNT = BUF_WORDS;
  NRF_I2S->EVENTS_TXPTRUPD = 0;
  NRF_I2S->ENABLE = 1;
  NRF_I2S->TASKS_START = 1;

  // While one buffer plays, fill the other. Keep going until one
  // all-silent buffer has been queued after the audio.
  while (pos < len + BUF_WORDS) {
    waitForBufferSwap();
    cur ^= 1;
    fill(buf[cur], data, len, pos);
    NRF_I2S->TXD.PTR = (uint32_t)buf[cur];
  }
  waitForBufferSwap(); // silent buffer started = audio finished

  NRF_I2S->EVENTS_STOPPED = 0;
  NRF_I2S->TASKS_STOP = 1;
  while (!NRF_I2S->EVENTS_STOPPED) yield();
  NRF_I2S->ENABLE = 0;
}
