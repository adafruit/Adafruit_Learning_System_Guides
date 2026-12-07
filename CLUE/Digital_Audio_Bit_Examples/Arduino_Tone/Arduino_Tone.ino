// SPDX-FileCopyrightText: 2023 Ladyada for Adafruit Industries
//
// SPDX-License-Identifier: MIT

/*
  Square wave tone to a MAX98357A over I2S on the Adafruit CLUE (nRF52840).
  Wiring: pin 0 -> LRC, pin 1 -> BCLK, pin 2 -> DIN
*/

#define PIN_LRCK 0
#define PIN_BCLK 1
#define PIN_DOUT 2

const int frequency = 440;    // Hz
const int amplitude = 500;    // up to 32767
const int sampleRate = 16129; // 32 MHz / 31 / 64, closest to 16 kHz

const int halfPeriod = sampleRate / frequency / 2; // samples per half wave

static uint32_t buf[2 * halfPeriod]; // one full period, left + right per word

void setup() {
  pinMode(PIN_LRCK, OUTPUT);
  pinMode(PIN_BCLK, OUTPUT);
  pinMode(PIN_DOUT, OUTPUT);

  // First half high, second half low; same sample on both channels
  for (int i = 0; i < 2 * halfPeriod; i++) {
    int16_t s = (i < halfPeriod) ? amplitude : -amplitude;
    buf[i] = ((uint32_t)(uint16_t)s << 16) | (uint16_t)s;
  }

  NRF_I2S->CONFIG.MODE     = I2S_CONFIG_MODE_MODE_Master;
  NRF_I2S->CONFIG.TXEN     = I2S_CONFIG_TXEN_TXEN_Enabled;
  NRF_I2S->CONFIG.MCKEN    = I2S_CONFIG_MCKEN_MCKEN_Enabled;
  NRF_I2S->CONFIG.MCKFREQ  = I2S_CONFIG_MCKFREQ_MCKFREQ_32MDIV31;
  NRF_I2S->CONFIG.RATIO    = I2S_CONFIG_RATIO_RATIO_64X;
  NRF_I2S->CONFIG.SWIDTH   = I2S_CONFIG_SWIDTH_SWIDTH_16Bit;
  NRF_I2S->CONFIG.CHANNELS = I2S_CONFIG_CHANNELS_CHANNELS_Stereo;

  NRF_I2S->PSEL.SCK   = g_ADigitalPinMap[PIN_BCLK];
  NRF_I2S->PSEL.LRCK  = g_ADigitalPinMap[PIN_LRCK];
  NRF_I2S->PSEL.SDOUT = g_ADigitalPinMap[PIN_DOUT];

  NRF_I2S->TXD.PTR = (uint32_t)buf;
  NRF_I2S->RXTXD.MAXCNT = 2 * halfPeriod;
  NRF_I2S->ENABLE = 1;
  NRF_I2S->TASKS_START = 1;
}

void loop() {
  // Nothing to do: the I2S hardware keeps replaying buf.
}
