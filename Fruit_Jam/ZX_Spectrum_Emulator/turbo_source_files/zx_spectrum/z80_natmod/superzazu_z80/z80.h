// SPDX-FileCopyrightText: Copyright (c) 2019 Nicolas Allemand
//
// SPDX-License-Identifier: MIT
// superzazu/z80 (https://github.com/superzazu/z80, commit d64fe10a), with the patches in
// ../patches/ applied. Full license text: LICENSE in this folder.
#ifndef Z80_Z80_H_
#define Z80_Z80_H_

#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>

typedef struct z80 z80;

// [z80_emulator patch 02] Z80_PORT16: port_in/port_out get the full 16-bit port address
// (A or B in the high byte, as on the real bus) instead of only the low 8 bits.
#ifdef Z80_PORT16
typedef uint16_t z80_port_t;
#else
typedef uint8_t z80_port_t;
#endif

struct z80 {
  uint8_t (*read_byte)(void*, uint16_t);
  void (*write_byte)(void*, uint16_t, uint8_t);
  uint8_t (*port_in)(z80*, z80_port_t);
  void (*port_out)(z80*, z80_port_t, uint8_t);
  void* userdata;

  unsigned long cyc; // cycle count (t-states)

  uint16_t pc, sp, ix, iy; // special purpose registers
  uint16_t mem_ptr; // "wz" register
  uint8_t a, b, c, d, e, h, l; // main registers
  uint8_t a_, b_, c_, d_, e_, h_, l_, f_; // alternate registers
  uint8_t i, r; // interrupt vector, memory refresh

  // flags: sign, zero, yf, half-carry, xf, parity/overflow, negative, carry
  bool sf : 1, zf : 1, yf : 1, hf : 1, xf : 1, pf : 1, nf : 1, cf : 1;

  uint8_t iff_delay;
  uint8_t interrupt_mode;
  uint8_t int_data;
  bool iff1 : 1, iff2 : 1;
  bool halted : 1;
  bool int_pending : 1, nmi_pending : 1;
};

void z80_init(z80* const z);
void z80_step(z80* const z);
void z80_debug_output(z80* const z);
void z80_gen_nmi(z80* const z);
void z80_gen_int(z80* const z, uint8_t data);

#endif // Z80_Z80_H_
