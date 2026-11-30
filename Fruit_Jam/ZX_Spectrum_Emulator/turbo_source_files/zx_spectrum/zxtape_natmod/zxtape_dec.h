// SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
//
// SPDX-License-Identifier: MIT
// ZX Spectrum tape decoder: audio samples (int16, 48 kHz) -> TAP blocks.
// Shared by the CircuitPython natmod (zxtape_nm.c) and the host ctypes
// build (zxtape_host.c). No libc, no writable globals: all state lives in
// a caller-owned buffer (zxdec_t).
//
// Front end, per sample:
//   DC tracker (one-pole, ~7.5 Hz) -> mains hum notch biquad (120 Hz) ->
//   optional low-frequency boost -> 2nd-order low-pass biquad (3 kHz) ->
//   peak envelope (decays ~20 ms) -> Schmitt trigger at +-hyst*env
//   (never below min_th). The Schmitt trigger decides that an edge happened;
//   the edge's time is the last zero crossing in the same direction before
//   it (linearly interpolated). Timing at the threshold itself was ~10
//   samples late on tape-like audio (the boosted 3rd harmonic leaves a
//   plateau near the threshold at the start of a 1-bit pulse).
//
// Pulse decoder, per edge (h = half-pulse length in samples):
//   IDLE:  pairs of halves = full cycles. Pilot-like cycles (0.90..1.25 x the
//          nominal 59.5 samples) add to run, others subtract 16 (leaky, so a
//          noise edge doesn't restart the lock). run >= lock_cycles -> PILOT.
//          P = running average pilot cycle.
//   PILOT: sliding pairs c = previous half + this half (single halves are not
//          trusted: tape phase distortion moves single edges by up to ~10
//          samples). c 0.75..1.30 P is pilot (P tracks it). c < sync_frac P
//          (0.6) is the sync pair; data starts with the next half. Anything
//          else counts as bad; 8 bad in a row -> IDLE.
//   DATA:  full cycles -> bits, cycle > bit_frac P = 1 (bit 0 ~ 0.39 P,
//          bit 1 ~ 0.79 P). A cycle outside min_frac..max_frac P ends the
//          block (the tail pulse + silence does this; max_frac < 1 so a
//          false sync inside the pilot ends at once and goes back to PILOT).
//   A finished block with >= 2 bytes is reported (done = 1); its bytes are
//   in the caller's out buffer, xor == 0 means the checksum is good.
#ifndef ZXTAPE_DEC_H
#define ZXTAPE_DEC_H

#include <stdint.h>

#define ZXD_IDLE 0
#define ZXD_PILOT 1
#define ZXD_SYNC 2  // unused since the sliding-pair sync (kept for the state names)
#define ZXD_DATA 3

#define ZXD_PILOT_CYC 59.46f  // 2 * 2168 T / (3.5 MHz / 48 kHz)

typedef struct {
    // ---- config (zxd_init sets defaults; the caller may change them)
    float hyst;         // Schmitt threshold as a fraction of the envelope
    float min_th;       // lowest threshold (int16 units)
    float b0, b1, b2, a1, a2;  // low-pass biquad (RBJ, normalised); b0 = 0: off
    float dc_k;         // DC tracker coefficient
    float env_decay;    // envelope multiplier per sample
    float sync_frac, bit_frac, min_frac, max_frac;
    int32_t lock_cycles;
    // ---- front end
    float dc, z1, z2, env, prev_y;
    int32_t s;          // Schmitt state: +1, -1, 0 = unknown
    uint32_t n;         // samples seen
    uint32_t zu_i, zd_i;  // last up / down zero crossing (sample index + frac)
    float zu_f, zd_f;
    uint32_t e_i;       // last edge
    float e_f;
    // ---- pulse decoder
    int32_t state, run, bad, have_prev;
    float P, prev_h;
    uint32_t nbits, nbytes, cap, overflow;
    uint32_t cur, xor_;
    uint32_t block_start;   // sample index of the sync
    // ---- result of the last finished block (valid while done == 1)
    uint32_t done, done_len, done_xor, done_start, done_end;
    float done_P;
    // ---- counters
    uint32_t edges, locks, false_syncs, short_blocks, blocks;
    // ---- low-frequency boost (added 2026-11-24, after the fields above so the
    // layout stays compatible): lf = lf * lf_leak + v * lf_k; v += lf. A leaky
    // integral added back undoes a one-pole high-pass (time constant 1/lf_k
    // samples): the tape's LF loss shifted the baseline after 1-bit pulses and
    // stretched the next 0-bit cycle by ~3 samples (up to 12). 0 = off.
    float lf_k, lf_leak, lf;
    // ---- mains hum notch a biquad band-stop after the DC tracker.
    float nb0, nb1, nb2, na1, na2;
    float nz1, nz2;
    // ---- EAR level output (optional): Schmitt state per sample, packed
    // 8 per byte MSB first, into the caller's buffer; see zxd_feed.
} zxdec_t;

static inline void zxd_init(zxdec_t *d) {
    uint8_t *p = (uint8_t *)d;
    for (uint32_t i = 0; i < sizeof(zxdec_t); i++) {
        p[i] = 0;
    }
    d->hyst = 0.15f;
    d->min_th = 8.0f;
    // RBJ low-pass, 3000 Hz, Q 0.7071, fs 48000
    d->b0 = 0.02995458f;
    d->b1 = 0.05990916f;
    d->b2 = 0.02995458f;
    d->a1 = -1.45424359f;
    d->a2 = 0.57406192f;
    // 1/1024 (~7.5 Hz). 1/64 (120 Hz) added enough low-frequency loss on the real
    // tape (2026-11-24) to stretch 0 bits after 1 bits by up to 12 samples (bit
    // margin -0.2 samples instead of +11.3).
    d->dc_k = 1.0f / 1024.0f;
    d->env_decay = 0.999f;  // ~21 ms time constant
    d->sync_frac = 0.60f;  // sync pair < 0.6 P (pilot pairs ~P, sync pair ~0.32 P)
    d->bit_frac = 0.592f;
    d->min_frac = 0.22f;
    d->max_frac = 0.92f;
    d->lock_cycles = 128;
    d->lf_k = 0.0f;
    d->lf_leak = 0.9995f;
    // RBJ notch, 120 Hz (60 Hz mains, full-wave ripple), Q 25, fs 48000.
    // Q 25 (stop band ~4.8 Hz wide)
    d->nb0 = 0.999685952f;
    d->nb1 = -1.99912525f;
    d->nb2 = 0.999685952f;
    d->na1 = -1.99912525f;
    d->na2 = 0.999371905f;
    d->P = ZXD_PILOT_CYC;
}

static inline void zxd_reset_dec(zxdec_t *d) {
    d->state = ZXD_IDLE;
    d->run = 0;
    d->bad = 0;
    d->have_prev = 0;
    d->P = ZXD_PILOT_CYC;
}

// A block ended. Returns 1 if it is reported (done set).
static inline int zxd_end_block(zxdec_t *d, float c) {
    uint32_t nb = d->nbytes;
    if (nb >= 2) {
        d->done = 1;
        d->done_len = nb < d->cap ? nb : d->cap;
        d->done_xor = d->xor_;
        d->done_start = d->block_start;
        d->done_end = d->n;
        d->done_P = d->P;
        d->blocks++;
        zxd_reset_dec(d);
        return 1;
    }
    d->short_blocks++;
    // a false sync inside the pilot: the pilot goes on, keep the lock
    if (c >= 0.9f * d->P && c <= 1.15f * d->P) {
        d->state = ZXD_PILOT;
        d->bad = 0;
        d->prev_h = c * 0.5f;
    } else {
        zxd_reset_dec(d);
    }
    return 0;
}

#ifdef ZXD_TRACE
void zxd_trace(const zxdec_t *d, float h);  // host debug build only
#endif

// One half pulse of h samples. Returns 1 when a block finished.
static inline int zxd_half(zxdec_t *d, float h, uint8_t *out) {
    float P = d->P;
#ifdef ZXD_TRACE
    zxd_trace(d, h);
#endif
    switch (d->state) {
        case ZXD_IDLE: {
            if (!d->have_prev) {
                d->prev_h = h;
                d->have_prev = 1;
                return 0;
            }
            float c = d->prev_h + h;
            if (c >= 0.90f * ZXD_PILOT_CYC && c <= 1.25f * ZXD_PILOT_CYC) {
                d->have_prev = 0;
                d->P += (c - d->P) * (1.0f / 16.0f);
                if (++d->run >= d->lock_cycles) {
                    d->state = ZXD_PILOT;
                    d->bad = 0;
                    d->prev_h = h;
                    d->locks++;
                }
            } else {
                // slide by one half: the pairing may be off by one
                d->prev_h = h;
                d->run -= 16;
                if (d->run <= 0) {
                    d->run = 0;
                    d->P = ZXD_PILOT_CYC;
                }
            }
            return 0;
        }
        case ZXD_PILOT: {
            // Sliding pairs: c = previous half + this half. Single halves are not
            // trusted: on a real tape (2026-11-24) pilot halves wandered 21..41
            // samples while every pair stayed ~60, and the low-frequency loss made
            // the first sync half 20 samples instead of 9 (sync pair 20+9 = 29).
            float c = d->prev_h + h;
            d->prev_h = h;
            if (c < d->sync_frac * P) {
                // the sync pair (nominal 0.32 P); data starts with the next half
                if (c >= 0.15f * P) {
                    d->state = ZXD_DATA;
                    d->have_prev = 0;
                    d->nbits = 0;
                    d->nbytes = 0;
                    d->cur = 0;
                    d->xor_ = 0;
                    d->overflow = 0;
                    d->block_start = d->n;
                } else {
                    d->false_syncs++;
                }
            } else if (c >= 0.75f * P && c <= 1.30f * P) {
                d->P += (c - P) * (1.0f / 64.0f);
                d->bad = 0;
                d->run++;
            } else if (++d->bad >= 8) {
                zxd_reset_dec(d);
            }
            return 0;
        }
        default: {  // DATA
            if (!d->have_prev) {
                d->prev_h = h;
                d->have_prev = 1;
                return 0;
            }
            d->have_prev = 0;
            float c = d->prev_h + h;
            if (c < d->min_frac * P || c > d->max_frac * P) {
                return zxd_end_block(d, c);
            }
            d->cur = (d->cur << 1) | (c > d->bit_frac * P ? 1u : 0u);
            if (++d->nbits == 8) {
                if (d->nbytes < d->cap) {
                    out[d->nbytes] = (uint8_t)d->cur;
                } else {
                    d->overflow = 1;
                }
                d->xor_ ^= d->cur;
                d->nbytes++;
                d->nbits = 0;
                d->cur = 0;
            }
            return 0;
        }
    }
}

// Feed samples x[0..n). Decoded bytes go to out[0..cap). Stops right after
// a block finishes (d->done = 1) and returns the number of samples used;
// the caller handles the block, clears done and calls again with the rest.
// ear: if not NULL, gets the Schmitt level of every sample, packed 8 per
// byte MSB first, starting at bit ear_bit0 (ear must hold the bits for n).
static inline uint32_t zxd_feed(zxdec_t *d, const int16_t *x, uint32_t n, uint8_t *out, uint32_t cap,
    uint8_t *ear, uint32_t ear_bit0) {
    d->cap = cap;
    d->done = 0;
    const float hyst = d->hyst, min_th = d->min_th, dck = d->dc_k, decay = d->env_decay;
    const float b0 = d->b0, b1 = d->b1, b2 = d->b2, a1 = d->a1, a2 = d->a2;
    float dc = d->dc, z1 = d->z1, z2 = d->z2, env = d->env, py = d->prev_y;
    const float lfk = d->lf_k, lfl = d->lf_leak;
    float lf = d->lf;
    const float nb0 = d->nb0, nb1 = d->nb1, nb2 = d->nb2, na1 = d->na1, na2 = d->na2;
    float nz1 = d->nz1, nz2 = d->nz2;
    int32_t s = d->s;
    uint32_t i;
    for (i = 0; i < n; i++) {
        float v = (float)x[i];
        dc += (v - dc) * dck;
        v -= dc;
        if (nb0 != 0.0f) {
            float u = nb0 * v + nz1;  // transposed direct form II
            nz1 = nb1 * v - na1 * u + nz2;
            nz2 = nb2 * v - na2 * u;
            v = u;
        }
        if (lfk != 0.0f) {
            lf = lf * lfl + v * lfk;
            v += lf;
        }
        float y;
        if (b0 != 0.0f) {
            y = b0 * v + z1;  // transposed direct form II
            z1 = b1 * v - a1 * y + z2;
            z2 = b2 * v - a2 * y;
        } else {
            y = v;
        }
        float ay = y < 0 ? -y : y;
        env *= decay;
        if (ay > env) {
            env = ay;
        }
        uint32_t idx = d->n;
        // zero crossings (between idx-1 and idx)
        if (py < 0.0f && y >= 0.0f) {
            d->zu_i = idx - 1;
            d->zu_f = -py / (y - py);
        } else if (py >= 0.0f && y < 0.0f) {
            d->zd_i = idx - 1;
            d->zd_f = py / (py - y);
        }
        py = y;
        float th = hyst * env;
        if (th < min_th) {
            th = min_th;
        }
        int32_t ns = s;
        if (y > th) {
            ns = 1;
        } else if (y < -th) {
            ns = -1;
        }
        if (ns != s) {
            uint32_t ei;
            float ef;
            if (ns > 0) {
                ei = d->zu_i;
                ef = d->zu_f;
            } else {
                ei = d->zd_i;
                ef = d->zd_f;
            }
            if (s != 0) {
                float h = (float)(ei - d->e_i) + (ef - d->e_f);
                d->edges++;
                s = ns;
                d->e_i = ei;
                d->e_f = ef;
                d->n = idx + 1;
                if (h > 0.0f && zxd_half(d, h, out)) {
                    if (ear) {
                        uint32_t b = ear_bit0 + i;
                        ear[b >> 3] = (uint8_t)((ear[b >> 3] & ~(0x80u >> (b & 7))) | (s > 0 ? 0x80u >> (b & 7) : 0));
                    }
                    i++;
                    break;
                }
            } else {
                s = ns;
                d->e_i = ei;
                d->e_f = ef;
            }
        }
        if (ear) {
            uint32_t b = ear_bit0 + i;
            ear[b >> 3] = (uint8_t)((ear[b >> 3] & ~(0x80u >> (b & 7))) | (s > 0 ? 0x80u >> (b & 7) : 0));
        }
        d->n = idx + 1;
    }
    d->dc = dc;
    d->lf = lf;
    d->nz1 = nz1;
    d->nz2 = nz2;
    d->z1 = z1;
    d->z2 = z2;
    d->env = env;
    d->prev_y = py;
    d->s = s;
    return i;
}

// Called at the end of the audio: finish a block in progress.
static inline int zxd_flush(zxdec_t *d) {
    d->done = 0;
    if (d->state == ZXD_DATA) {
        return zxd_end_block(d, 0.0f);
    }
    return 0;
}

#endif
