// SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
//
// SPDX-License-Identifier: MIT
// Pure-C part of the z80 wrapper: state layout, port handling, the run loop and register
// access. No MicroPython dependencies, so the same code builds into
//   - modz80.c (the CircuitPython native module; MP glue only), and
//   - a host shared library driven from CPython via ctypes, so the Python machines can be
//     tested on a PC.
// Include this file exactly once per program; it compiles the vendored core in.
#ifndef Z80WRAP_H
#define Z80WRAP_H

#include <stdio.h>   // z80.h includes it; pull it in before the macros below
#include <stdint.h>
#include <stddef.h>

// The vendored core is compiled as part of this translation unit. Its only libc use is
// printf/fprintf for debug output and "can't happen" errors: compile those out.
#define printf(...) ((void)0)
#define fprintf(...) ((void)0)
// Memory accesses index the 64 KiB mem buffer directly (patches/01_direct_mem.patch).
// cpu.userdata holds the mem pointer, set by every run().
#define Z80_DIRECT_MEM(z) ((uint8_t *)(z)->userdata)
// Ports see the full 16-bit address (patch 02): the Spectrum keyboard is selected by A8-A15.
#define Z80_PORT16
// ROM write protection (patch 02): writes below wrap_t.rom_top are dropped. Defined below.
struct z80;
static inline int wrap_write_ok(const struct z80 *z, uint16_t addr);
#define Z80_WRITE_OK(z, addr) wrap_write_ok((z), (addr))
#include "superzazu_z80/z80.c"
#undef printf
#undef fprintf

#define N_TRAPS 8
#define OUT_SIZE 512
#define IN_SIZE 256
#define FE_LOG 2048                // ZX: port FE changes logged per frame (border/beeper)

enum {
    STOP_BUDGET = 0, STOP_HALT = 1, STOP_TRAP_PC = 2, STOP_PORT_OUT = 3, STOP_CON_FULL = 4,
    STOP_FRAME = 5,               // zx_run: the frame is complete
};

enum {
    R_PC, R_SP, R_IX, R_IY, R_AF, R_BC, R_DE, R_HL, R_AF_, R_BC_, R_DE_, R_HL_,
    R_A, R_F, R_I, R_R, R_WZ, R_IFF1, R_IFF2, R_IM, R_HALTED,
    R_STOP_PORT, R_STOP_VAL, R_TRAP_INDEX, R_SLICE_T, R_TOTAL_T_LO, R_TOTAL_T_HI,
    R_FRAME_T, R_FE, R_FE_N, R_FRAMES,
    R_AUD_PEAK,       // largest |sample| of the last zx_audio() frame (0 = silent)
    R_COUNT
};

enum {
    CFG_CON_STATUS, CFG_CON_DATA, CFG_STOP_ON_HALT,
    CFG_ROM_TOP,      // writes to addresses below this are dropped (0 = all RAM)
    CFG_ZX,           // 1 = Spectrum ULA on even ports (keyboard/EAR in, border/beeper out)
    CFG_FRAME_LEN,    // zx_run frame length in T-states (69888 = 48K Spectrum)
    CFG_KEMPSTON,     // value returned by IN from port 1Fh in ZX mode (bits: R L D U Fire)
    CFG_EAR,          // ZX: EAR input level (0/1), read on port FE bit 6
    CFG_INT_LEN,      // ZX: T-states the frame interrupt stays asserted (32)
    CFG_AUDIO_VOL,    // ZX: zx_audio peak amplitude for a full beeper swing (0-32767)
};

// Error codes returned by the wrap_* helpers (the caller turns them into exceptions).
enum { WRAP_OK = 0, WRAP_EBADREG = -1, WRAP_EBADTRAP = -2, WRAP_EBADCFG = -3 };

typedef struct {
    z80 cpu;                      // must be first: port callbacks get a z80*
    uint8_t *mem;                 // set by each run() call
    uint32_t total_lo, total_hi;  // 64-bit T-state total (cpu.cyc is 32-bit here)
    uint32_t slice_t;             // T-states used by the last run()
    int32_t con_status, con_data; // console ports, -1 = disabled
    uint8_t stop_on_halt;
    uint8_t stop;                 // stop reason requested from inside an instruction
    uint8_t stop_port, stop_val;
    uint8_t trap_index;
    uint8_t n_traps_used;         // highest used slot + 1
    uint8_t trap_on[N_TRAPS];
    uint16_t trap_addr[N_TRAPS];
    uint8_t trap_lo[32];          // bitmap of trap address low bytes: cheap per-step reject
    uint8_t port_stop[32];        // 256-bit mask
    uint8_t port_in_val[256];
    uint16_t out_len;
    uint16_t in_head, in_tail;    // in ring: head = next read, tail = next write
    uint8_t out_buf[OUT_SIZE];
    uint8_t in_buf[IN_SIZE];
    // ---- ZX Spectrum ULA
    uint16_t rom_top;             // writes below are dropped
    uint8_t zx;                   // ULA on
    uint8_t zx_ear;               // EAR input bit (0/1)
    uint8_t zx_kempston;
    uint8_t zx_fe;                // last value written to port FE
    uint8_t zx_fe_start;          // ... as it was at the start of the current frame
    uint8_t zx_in_frame;          // a frame is in progress (zx_run resumes it)
    uint8_t zx_int_open;          // frame interrupt still asserted
    uint8_t zx_kbd[8];            // half-rows A8..A15, bits 0-4, 0 = pressed
    uint16_t zx_int_len;
    uint16_t fe_n;                // FE log entries this frame
    uint32_t frame_len;
    uint32_t frame_c0;            // cpu.cyc at frame start (frame T = cyc - frame_c0)
    uint32_t frames;              // completed frames
    uint32_t fe_log[FE_LOG];      // (frame T << 8) | value, only writes that change bits 0-4
    // ---- beeper audio (zx_audio)
    int32_t aud_x, aud_y;         // DC blocker state: last input level and output
    int32_t aud_vol;              // output scale, Q15 of the full beeper swing
    uint32_t aud_frames;          // `frames` when zx_audio last ran (a frame is used once)
    uint32_t aud_peak;            // largest |sample| written by the last zx_audio (not the fill)
} wrap_t;

static inline int wrap_write_ok(const struct z80 *z, uint16_t addr) {
    return addr >= ((const wrap_t *)z)->rom_top;
}

static uint8_t w_in(z80 *const z, uint16_t addr) {
    wrap_t *w = (wrap_t *)z;
    const uint8_t port = addr & 0xFF;
    if ((int32_t)port == w->con_status) {
        return w->in_head != w->in_tail ? 0xFF : 0x00;
    }
    if ((int32_t)port == w->con_data) {
        if (w->in_head == w->in_tail) {
            return 0;
        }
        uint8_t c = w->in_buf[w->in_head];
        w->in_head = (w->in_head + 1) % IN_SIZE;
        return c;
    }
    if (w->zx) {
        if (!(port & 1)) {
            // ULA: keyboard half-rows selected by zero bits in A8-A15 are ANDed together.
            uint8_t k = 0x1F;
            const uint8_t hi = addr >> 8;
            for (int i = 0; i < 8; i++) {
                if (!(hi & (1 << i))) {
                    k &= w->zx_kbd[i];
                }
            }
            uint8_t v = 0xA0 | k;
            // Bit 6 = EAR in. Issue 3 board: also reads 1 while EAR out (bit 4) is high.
            if (w->zx_ear || (w->zx_fe & 0x10)) {
                v |= 0x40;
            }
            return v;
        }
        if (port == 0x1F) {
            return w->zx_kempston;
        }
    }
    return w->port_in_val[port];
}

static void w_out(z80 *const z, uint16_t addr, uint8_t val) {
    wrap_t *w = (wrap_t *)z;
    const uint8_t port = addr & 0xFF;
    if (w->zx && !(port & 1)) {
        // Only border (bits 0-2) and MIC/EAR (bits 3-4) changes matter to render / zx_audio,
        // so a write that repeats them isn't logged (beeper loops write FE constantly).
        if (((val ^ w->zx_fe) & 0x1F) && w->fe_n < FE_LOG) {
            w->fe_log[w->fe_n++] = (((uint32_t)z->cyc - w->frame_c0) << 8) | val;
        }
        w->zx_fe = val;
    }
    if ((int32_t)port == w->con_data) {
        w->out_buf[w->out_len++] = val;
        if (w->out_len >= OUT_SIZE) {
            w->stop = STOP_CON_FULL;
            w->stop_port = port;
            w->stop_val = val;
        }
        return;
    }
    if (w->port_stop[port >> 3] & (1 << (port & 7))) {
        w->stop = STOP_PORT_OUT;
        w->stop_port = port;
        w->stop_val = val;
    }
}

static void wrap_bind(wrap_t *w) {
    // Function addresses are only known after the .mpy is relocated at load: set every run.
    // read_byte/write_byte stay NULL: memory goes through Z80_DIRECT_MEM.
    w->cpu.port_in = w_in;
    w->cpu.port_out = w_out;
    w->cpu.userdata = w->mem;
}

// get_f()/set_f() come from z80.c.

static void wrap_init(wrap_t *w) {
    uint8_t *p = (uint8_t *)w;
    for (size_t i = 0; i < sizeof(wrap_t); i++) {
        p[i] = 0;
    }
    z80_init(&w->cpu);
    wrap_bind(w);
    w->con_status = -1;
    w->con_data = -1;
    w->stop_on_halt = 1;
    for (int i = 0; i < 256; i++) {
        w->port_in_val[i] = 0xFF;
    }
    for (int i = 0; i < 8; i++) {
        w->zx_kbd[i] = 0x1F;
    }
    w->frame_len = 69888;
    w->zx_int_len = 32;
    w->aud_vol = 12000;
}

// After one z80_step(): the reason to stop, or STOP_BUDGET to keep going.
static inline int after_step(wrap_t *w) {
    if (w->stop) {
        return w->stop;
    }
    if (w->cpu.halted && w->stop_on_halt) {
        return STOP_HALT;
    }
    return STOP_BUDGET;
}

static inline int trap_hit(wrap_t *w, uint16_t pc) {
    for (int i = 0; i < w->n_traps_used; i++) {
        if (w->trap_on[i] && w->trap_addr[i] == pc) {
            w->trap_index = i;
            return 1;
        }
    }
    return 0;
}

static inline void account(wrap_t *w, uint32_t start) {
    uint32_t used = (uint32_t)w->cpu.cyc - start;
    w->slice_t = used;
    uint32_t lo = w->total_lo + used;
    if (lo < w->total_lo) {
        w->total_hi++;
    }
    w->total_lo = lo;
}

static int wrap_run(wrap_t *w, uint8_t *mem, uint32_t budget) {
    w->mem = mem;
    wrap_bind(w);
    w->stop = STOP_BUDGET;

    z80 *const z = &w->cpu;
    const uint32_t start = (uint32_t)z->cyc;
    const uint8_t *const trap_lo = w->trap_lo;
    int reason = STOP_BUDGET;
    // The first instruction is never trapped, so resuming at a trap address continues.
    if (budget) {
        z80_step(z);
        reason = after_step(w);
    }
    while (reason == STOP_BUDGET && (uint32_t)((uint32_t)z->cyc - start) < budget) {
        const uint16_t pc = z->pc;
        if ((trap_lo[(pc & 0xFF) >> 3] & (1 << (pc & 7))) && trap_hit(w, pc)) {
            reason = STOP_TRAP_PC;
            break;
        }
        z80_step(z);
        reason = after_step(w);
    }
    account(w, start);
    return reason;
}

// ---- ZX Spectrum frame loop
//
// zx_run() runs the current frame until it is complete (STOP_FRAME), the budget is used up
// (STOP_BUDGET, call again to continue the frame), or a trap / stop port fires (same
// semantics as run()). A new frame starts on the next call after STOP_FRAME: the FE log is
// cleared and INT is asserted for zx_int_len T-states (data bus 0xFF for IM 2). HALT with no
// interrupt coming skips straight to the end of the frame. Frame T-state overshoot carries
// over, so long-term timing is exact. The FE log stays valid after STOP_FRAME until the next
// zx_run(), so render the frame in between.
static int wrap_zx_run(wrap_t *w, uint8_t *mem, uint32_t budget) {
    w->mem = mem;
    wrap_bind(w);
    w->stop = STOP_BUDGET;

    z80 *const z = &w->cpu;
    const uint32_t start = (uint32_t)z->cyc;
    const uint8_t *const trap_lo = w->trap_lo;
    if (!w->zx_in_frame) {
        w->zx_in_frame = 1;
        w->fe_n = 0;
        w->zx_fe_start = w->zx_fe;
        z80_gen_int(z, 0xFF);
        w->zx_int_open = 1;
    }
    int reason = STOP_BUDGET;
    int first = 1;
    while (reason == STOP_BUDGET && (uint32_t)((uint32_t)z->cyc - start) < budget) {
        const uint32_t ft = (uint32_t)z->cyc - w->frame_c0;
        if (ft >= w->frame_len) {
            w->frame_c0 += w->frame_len;
            w->zx_in_frame = 0;
            w->frames++;
            reason = STOP_FRAME;
            break;
        }
        if (w->zx_int_open && ft >= w->zx_int_len) {
            z->int_pending = 0;   // INT is only asserted at the start of the frame
            w->zx_int_open = 0;
        }
        if (z->halted && !(z->int_pending && (z->iff1 || z->iff_delay))) {
            // Nothing happens until the next frame's interrupt: skip ahead.
            uint32_t skip = w->frame_len - ft;
            uint32_t left = budget - ((uint32_t)z->cyc - start);
            if (skip > left) {
                skip = left;
            }
            skip = (skip + 3) & ~3u;   // whole NOPs
            z->cyc += skip;
            z->r = (z->r & 0x80) | ((z->r + (skip >> 2)) & 0x7F);
            continue;
        }
        const uint16_t pc = z->pc;
        if (!first && (trap_lo[(pc & 0xFF) >> 3] & (1 << (pc & 7))) && trap_hit(w, pc)) {
            reason = STOP_TRAP_PC;
            break;
        }
        first = 0;
        z80_step(z);
        if (w->stop) {
            reason = w->stop;
        }
    }
    account(w, start);
    return reason;
}

// Palettes: index = bright << 3 | GRB colour (ink/paper/border number 0-7).
// RGB332 on picodvi (RP2350 HSTX): each field is sent as the top bits of the 8-bit channel,
// low bits 0, so red/green 3-bit 6 = 0xC0, 7 = 0xE0, but blue 2-bit 2 = 0x80, 3 = 0xC0.
// Normal colours that mix blue with red/green use blue 3 (0xC0) so white is a neutral grey
// (C0,C0,C0); blue 2 made it (C0,C0,80), visibly yellow (2026-11-25 HDMI capture). Normal
// pure blue keeps 2 (0x80) so it stays darker than bright blue. Bright = 0xE0 (blue 0xC0).
static const uint8_t zx_pal332[16] = {
    0x00, 0x02, 0xC0, 0xC3, 0x18, 0x1B, 0xD8, 0xDB,
    0x00, 0x03, 0xE0, 0xE3, 0x1C, 0x1F, 0xFC, 0xFF,
};
static const uint16_t zx_pal565[16] = {
    0x0000, 0x001A, 0xD000, 0xD01A, 0x0680, 0x069A, 0xD680, 0xD69A,
    0x0000, 0x001F, 0xF800, 0xF81F, 0x07E0, 0x07FF, 0xFFE0, 0xFFFF,
};

// First paper pixel of line 64 is drawn at T = 14336 on a 48K; 224 T per line, 2 px per T.
#define ZX_PAPER_T 14336
#define ZX_LINE_T 224

// 8-bit: for a 4-pixel nibble (MSB = leftmost), byte mask in memory order (little-endian word).
static const uint32_t zx_nib_mask[16] = {
    0x00000000, 0xFF000000, 0x00FF0000, 0xFFFF0000, 0x0000FF00, 0xFF00FF00, 0x00FFFF00, 0xFFFFFF00,
    0x000000FF, 0xFF0000FF, 0x00FF00FF, 0xFFFF00FF, 0x0000FFFF, 0xFF00FFFF, 0x00FFFFFF, 0xFFFFFFFF,
};

typedef struct {
    uint8_t *fb;
    int bpp16, width;
    const uint32_t *log;
    uint32_t n, li;
    uint8_t col;
} zx_border_t;

// Fill pixels [x0, x1) of row y with the border colours in effect at their T-states.
static void zx_border_span(zx_border_t *b, int y, int32_t t_row, int x0, int x1) {
    int x = x0;
    while (x < x1) {
        int x_end = x1;
        while (b->li < b->n) {
            const int32_t t = (int32_t)(b->log[b->li] >> 8);
            if (t <= t_row + x / 2) {
                b->col = b->log[b->li] & 7;
                b->li++;
                continue;
            }
            const int32_t xe = (t - t_row) * 2;
            if (xe < x_end) {
                x_end = xe;
            }
            break;
        }
        if (b->bpp16) {
            const uint16_t c = zx_pal565[b->col];
            uint16_t *p = (uint16_t *)b->fb + (uint32_t)y * b->width;
            if ((x & 1) && x < x_end) {
                p[x++] = c;
            }
            uint32_t *q = (uint32_t *)(p + x);
            const uint32_t cc = c | ((uint32_t)c << 16);
            for (; x + 2 <= x_end; x += 2) {
                *q++ = cc;
            }
            for (; x < x_end; x++) {
                p[x] = c;
            }
        } else {
            const uint8_t c = zx_pal332[b->col];
            uint8_t *p = b->fb + (uint32_t)y * b->width;
            for (; (x & 3) && x < x_end; x++) {
                p[x] = c;
            }
            uint32_t *q = (uint32_t *)(p + x);
            const uint32_t cc = c * 0x01010101u;
            for (; x + 4 <= x_end; x += 4) {
                *q++ = cc;
            }
            for (; x < x_end; x++) {
                p[x] = c;
            }
        }
    }
}

// Draw the frame just completed: the 256x192 screen at mem[0x4000] centred in a width x height
// framebuffer (8-bit RGB332 or 16-bit RGB565, row pitch = width; width a multiple of 8), with
// the border drawn from the FE log (colour changes land on the right pixel of the right line).
// flash = 1 swaps ink and paper of FLASH cells. Uses aligned 32-bit stores.
static int wrap_zx_render(wrap_t *w, const uint8_t *mem, uint8_t *fb, size_t fb_len,
    int width, int height, int flash) {
    int bpp16;
    if (fb_len >= (size_t)width * height * 2) {
        bpp16 = 1;
    } else if (fb_len >= (size_t)width * height) {
        bpp16 = 0;
    } else {
        return -1;
    }
    if (width < 256 || height < 192 || (width & 7) || ((uintptr_t)fb & 3)) {
        return -1;
    }
    const int left = ((width - 256) / 2) & ~7;
    const int top = (height - 192) / 2;
    zx_border_t b = { fb, bpp16, width, w->fe_log, w->fe_n, 0, (uint8_t)(w->zx_fe_start & 7) };
    for (int y = 0; y < height; y++) {
        const int32_t t_row = ZX_PAPER_T + (y - top) * ZX_LINE_T - left / 2;
        const int sy = y - top;
        if (sy < 0 || sy >= 192) {
            zx_border_span(&b, y, t_row, 0, width);
            continue;
        }
        zx_border_span(&b, y, t_row, 0, left);
        // paper row
        const uint8_t *pix = mem + 0x4000 + (((sy & 0xC0) << 5) | ((sy & 7) << 8) | ((sy & 0x38) << 2));
        const uint8_t *att = mem + 0x5800 + (sy >> 3) * 32;
        uint32_t *q = (uint32_t *)(fb + ((uint32_t)y * width + left) * (bpp16 ? 2 : 1));
        for (int cx = 0; cx < 32; cx++) {
            const uint8_t a = att[cx];
            uint8_t px = pix[cx];
            if ((a & 0x80) && flash) {
                px = ~px;
            }
            const uint8_t br = (a & 0x40) >> 3;
            const uint8_t ink = br | (a & 7), paper = br | ((a >> 3) & 7);
            if (bpp16) {
                const uint32_t ci = zx_pal565[ink], cp = zx_pal565[paper];
                // pixel pair (left, right) -> word: left pixel in the low half
                const uint32_t pair[4] = { cp | (cp << 16), ci | (cp << 16), cp | (ci << 16), ci | (ci << 16) };
                q[0] = pair[((px >> 7) & 1) | ((px >> 5) & 2)];
                q[1] = pair[((px >> 5) & 1) | ((px >> 3) & 2)];
                q[2] = pair[((px >> 3) & 1) | ((px >> 1) & 2)];
                q[3] = pair[((px >> 1) & 1) | ((px << 1) & 2)];
                q += 4;
            } else {
                const uint32_t ci = zx_pal332[ink] * 0x01010101u, cp = zx_pal332[paper] * 0x01010101u;
                const uint32_t m0 = zx_nib_mask[px >> 4], m1 = zx_nib_mask[px & 15];
                q[0] = (ci & m0) | (cp & ~m0);
                q[1] = (ci & m1) | (cp & ~m1);
                q += 2;
            }
        }
        zx_border_span(&b, y, t_row, left + 256, width);
    }
    return 0;
}

// ---- Beeper audio
//
// Speaker input level for a port FE value: EAR (bit 4) is the beeper, MIC (bit 3) adds a
// little, as on the real ULA. The ROM keeps MIC at 1 outside SAVE, so it's mostly DC.
#define ZX_AUD_EAR 24576
#define ZX_AUD_MIC 2048
// DC blocker pole (Q15): y = x - x1 + p*y1. 32700 = -3 dB at ~16 Hz for 48 kHz output.
// It also makes a level held after the sound stops decay to 0 (no DC on HDMI, no click
// when the stream stops).
#define ZX_AUD_POLE 32700
#define ZX_AUD_MAX_N 4096

static inline int32_t zx_aud_level(uint32_t v) {
    return ((v & 0x10) ? ZX_AUD_EAR : 0) + ((v & 0x08) ? ZX_AUD_MIC : 0);
}

// One output sample from input level x through the DC blocker, scaled by vol.
static inline int16_t zx_aud_sample(int32_t x, int32_t *x1, int32_t *y1, int32_t vol) {
    // divide, not >> 15: rounding toward zero lets a held level decay all the way to 0
    int32_t y = x - *x1 + (*y1 * ZX_AUD_POLE) / 32768;
    *x1 = x;
    *y1 = y;
    int32_t s = (y * vol) >> 15;
    return s > 32767 ? 32767 : (s < -32768 ? -32768 : s);
}

// zx_audio(): the beeper of the frame just completed (call after zx_run() returned
// STOP_FRAME, before the next zx_run(), like zx_render) as n signed 16-bit mono samples,
// written to the ring buf[0..len) from sample pos on (wrapping). Each sample is the average
// speaker level over its 1/n of the frame (a box filter: edges between samples come out as
// in-between values instead of aliasing). Then `fill` more samples continue the final level
// through the filter without keeping that filter state: if the next frame comes late, the ring
// plays a short decay instead of old audio. Returns the position after the n samples.
// If no frame has completed since the last call (e.g. the machine is held at a tape trap),
// the samples just continue the current level: the old FE log isn't played twice.
static uint32_t wrap_zx_audio(wrap_t *w, int16_t *buf, uint32_t len, uint32_t pos,
    uint32_t n, uint32_t fill) {
    if (len == 0) {
        return 0;
    }
    pos %= len;
    if (n == 0 || n > ZX_AUD_MAX_N) {
        return pos;
    }
    if (fill > len - n) {
        fill = len - n;
    }
    const uint32_t L = w->frame_len;      // sample i covers [i*L, (i+1)*L) in T*n units
    const uint32_t *log = w->fe_log;
    const int fresh = w->frames != w->aud_frames;
    w->aud_frames = w->frames;
    const uint32_t ne = fresh ? w->fe_n : 0;
    const int32_t vol = w->aud_vol;
    int32_t x1 = w->aud_x, y1 = w->aud_y;
    uint32_t li = 0;
    int32_t level = zx_aud_level(fresh ? w->zx_fe_start : w->zx_fe);
    uint32_t t = 0;
    uint32_t peak = 0;
    uint32_t next = UINT32_MAX;
    if (li < ne) {
        uint32_t et = log[li] >> 8;
        next = (et < L ? et : L) * n;
    }
    if (ne == 0 && x1 == level && y1 == 0) {
        // no change and the filter at rest: all zeros (the usual case when nothing plays)
        for (uint32_t i = 0; i < n + fill; i++) {
            buf[pos] = 0;
            if (++pos == len) {
                pos = 0;
            }
        }
        w->aud_peak = 0;
        return (pos + len - fill) % len;
    }
    for (uint32_t i = 0; i < n; i++) {
        const uint32_t end = (i + 1) * L;
        uint32_t acc = 0;                 // level x duration; < 26624 * L, fits in 32 bits
        while (next < end) {
            acc += (uint32_t)level * (next - t);
            t = next;
            level = zx_aud_level(log[li]);
            li++;
            next = UINT32_MAX;
            if (li < ne) {
                uint32_t et = log[li] >> 8;
                next = (et < L ? et : L) * n;
            }
        }
        acc += (uint32_t)level * (end - t);
        t = end;
        const int16_t smp = zx_aud_sample((int32_t)(acc / L), &x1, &y1, vol);
        const uint32_t mag = smp < 0 ? -(int32_t)smp : smp;
        if (mag > peak) {
            peak = mag;
        }
        buf[pos] = smp;
        if (++pos == len) {
            pos = 0;
        }
    }
    // remaining events (at T >= L: an instruction that ran past the frame end) set the level
    while (li < ne) {
        level = zx_aud_level(log[li++]);
    }
    w->aud_x = x1;
    w->aud_y = y1;
    w->aud_peak = peak;
    uint32_t p = pos;
    for (uint32_t i = 0; i < fill; i++) {
        buf[p] = zx_aud_sample(level, &x1, &y1, vol);
        if (++p == len) {
            p = 0;
        }
    }
    return pos;
}

// Reset the DC blocker to rest at the current speaker level (no thump when audio starts).
static void wrap_zx_audio_reset(wrap_t *w) {
    w->aud_x = zx_aud_level(w->zx_fe);
    w->aud_y = 0;
}

static void wrap_zx_keys(wrap_t *w, const uint8_t *rows, size_t n) {
    for (size_t i = 0; i < 8; i++) {
        w->zx_kbd[i] = i < n ? (rows[i] & 0x1F) : 0x1F;
    }
}

static int wrap_get_reg(wrap_t *w, int r, uint32_t *out) {
    z80 *z = &w->cpu;
    uint32_t v;
    switch (r) {
        case R_PC: v = z->pc; break;
        case R_SP: v = z->sp; break;
        case R_IX: v = z->ix; break;
        case R_IY: v = z->iy; break;
        case R_AF: v = (z->a << 8) | get_f(z); break;
        case R_BC: v = (z->b << 8) | z->c; break;
        case R_DE: v = (z->d << 8) | z->e; break;
        case R_HL: v = (z->h << 8) | z->l; break;
        case R_AF_: v = (z->a_ << 8) | z->f_; break;
        case R_BC_: v = (z->b_ << 8) | z->c_; break;
        case R_DE_: v = (z->d_ << 8) | z->e_; break;
        case R_HL_: v = (z->h_ << 8) | z->l_; break;
        case R_A: v = z->a; break;
        case R_F: v = get_f(z); break;
        case R_I: v = z->i; break;
        case R_R: v = z->r; break;
        case R_WZ: v = z->mem_ptr; break;
        case R_IFF1: v = z->iff1; break;
        case R_IFF2: v = z->iff2; break;
        case R_IM: v = z->interrupt_mode; break;
        case R_HALTED: v = z->halted; break;
        case R_STOP_PORT: v = w->stop_port; break;
        case R_STOP_VAL: v = w->stop_val; break;
        case R_TRAP_INDEX: v = w->trap_index; break;
        case R_SLICE_T: v = w->slice_t; break;
        case R_TOTAL_T_LO: v = w->total_lo; break;
        case R_TOTAL_T_HI: v = w->total_hi; break;
        case R_FRAME_T: v = (uint32_t)z->cyc - w->frame_c0; break;
        case R_FE: v = w->zx_fe; break;
        case R_FE_N: v = w->fe_n; break;
        case R_FRAMES: v = w->frames; break;
        case R_AUD_PEAK: v = w->aud_peak; break;
        default: return WRAP_EBADREG;
    }
    *out = v;
    return WRAP_OK;
}

static int wrap_set_reg(wrap_t *w, int r, uint32_t v) {
    z80 *z = &w->cpu;
    uint8_t hi = (v >> 8) & 0xFF, lo = v & 0xFF;
    switch (r) {
        case R_PC: z->pc = v; break;
        case R_SP: z->sp = v; break;
        case R_IX: z->ix = v; break;
        case R_IY: z->iy = v; break;
        case R_AF: z->a = hi; set_f(z, lo); break;
        case R_BC: z->b = hi; z->c = lo; break;
        case R_DE: z->d = hi; z->e = lo; break;
        case R_HL: z->h = hi; z->l = lo; break;
        case R_AF_: z->a_ = hi; z->f_ = lo; break;
        case R_BC_: z->b_ = hi; z->c_ = lo; break;
        case R_DE_: z->d_ = hi; z->e_ = lo; break;
        case R_HL_: z->h_ = hi; z->l_ = lo; break;
        case R_A: z->a = lo; break;
        case R_F: set_f(z, lo); break;
        case R_I: z->i = lo; break;
        case R_R: z->r = lo; break;
        case R_WZ: z->mem_ptr = v; break;
        case R_IFF1: z->iff1 = v & 1; break;
        case R_IFF2: z->iff2 = v & 1; break;
        case R_IM: z->interrupt_mode = lo; break;
        case R_HALTED: z->halted = v & 1; break;
        case R_TOTAL_T_LO: w->total_lo = v; break;
        case R_TOTAL_T_HI: w->total_hi = v; break;
        case R_FE: w->zx_fe = lo; break;
        case R_FRAMES: w->frames = v; break;
        default: return WRAP_EBADREG;
    }
    return WRAP_OK;
}

static int wrap_set_trap(wrap_t *w, long i, long a) {
    if (i < 0 || i >= N_TRAPS) {
        return WRAP_EBADTRAP;
    }
    w->trap_on[i] = a >= 0;
    w->trap_addr[i] = (uint16_t)a;
    int n = 0;
    for (int k = 0; k < 32; k++) {
        w->trap_lo[k] = 0;
    }
    for (int k = 0; k < N_TRAPS; k++) {
        if (w->trap_on[k]) {
            n = k + 1;
            uint8_t lo = w->trap_addr[k] & 0xFF;
            w->trap_lo[lo >> 3] |= 1 << (lo & 7);
        }
    }
    w->n_traps_used = n;
    return WRAP_OK;
}

static void wrap_set_port_stop(wrap_t *w, uint8_t p, int on) {
    if (on) {
        w->port_stop[p >> 3] |= 1 << (p & 7);
    } else {
        w->port_stop[p >> 3] &= ~(1 << (p & 7));
    }
}

static int wrap_config(wrap_t *w, int key, long v) {
    switch (key) {
        case CFG_CON_STATUS: w->con_status = v < 0 ? -1 : (v & 0xFF); break;
        case CFG_CON_DATA: w->con_data = v < 0 ? -1 : (v & 0xFF); break;
        case CFG_STOP_ON_HALT: w->stop_on_halt = v != 0; break;
        case CFG_ROM_TOP: w->rom_top = v < 0 ? 0 : (v > 0xFFFF ? 0xFFFF : v); break;
        case CFG_ZX: w->zx = v != 0; break;
        case CFG_FRAME_LEN: w->frame_len = v < 1000 ? 1000 : v; break;
        case CFG_KEMPSTON: w->zx_kempston = v & 0xFF; break;
        case CFG_EAR: w->zx_ear = v != 0; break;
        case CFG_INT_LEN: w->zx_int_len = v & 0xFFFF; break;
        case CFG_AUDIO_VOL: w->aud_vol = v < 0 ? 0 : (v > 32767 ? 32767 : v); break;
        default: return WRAP_EBADCFG;
    }
    return WRAP_OK;
}

// Push console input; returns the number of bytes accepted (the ring holds IN_SIZE - 1).
static size_t wrap_con_write(wrap_t *w, const uint8_t *src, size_t len) {
    size_t n = 0;
    while (n < len) {
        uint16_t next = (w->in_tail + 1) % IN_SIZE;
        if (next == w->in_head) {
            break;  // full
        }
        w->in_buf[w->in_tail] = src[n++];
        w->in_tail = next;
    }
    return n;
}

#endif // Z80WRAP_H
