// SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
//
// SPDX-License-Identifier: MIT
// CircuitPython native module "z80": the superzazu/z80 core (superzazu_z80/, MIT)
// driven over Python-owned buffers. No custom type; all state is in a bytearray.
//
//   state = bytearray(z80.STATE_SIZE); mem = bytearray(65536)
//   z80.init(state)                         reset CPU + wrapper (console ports off, no traps)
//   z80.set_reg(state, z80.PC, 0x100)       registers, flags and pseudo-registers (see R_*)
//   reason = z80.run(state, mem, budget)    run until budget T-states used or a stop event
//   z80.set_trap(state, i, addr)            trap slot i (0..7) at addr; addr < 0 disables
//   z80.set_port_stop(state, port, on)      OUT to port stops run() (STOP_PORT_OUT)
//   z80.set_port_in(state, port, val)       value returned by IN from an unmapped port
//   z80.config(state, key, val)             CFG_CON_STATUS / CFG_CON_DATA ports (-1 = off),
//                                           CFG_STOP_ON_HALT (0/1)
//   z80.con_write(state, buf) -> n          push console input (n accepted)
//   z80.con_read(state) -> bytes            drain console output
//   z80.gen_int(state, data); z80.gen_nmi(state)
//   z80.buf_addr(buf), z80.code_addr()      debug: data / code addresses (SRAM vs PSRAM)
//
// ZX Spectrum support (see zx_machine.py):
//   z80.config(state, z80.CFG_ZX, 1)        ULA on even ports: keyboard/EAR in, border/beeper
//                                           out (logged with frame T-state); Kempston on 1Fh
//   z80.config(state, z80.CFG_ROM_TOP, 0x4000)   writes below are dropped (ROM)
//   z80.zx_run(state, mem, budget)          run the current frame -> STOP_FRAME when complete
//                                           (or STOP_BUDGET / trap / port stop mid-frame)
//   z80.zx_keys(state, rows8)               keyboard half-rows (A8..A15), bits 0-4, 0 = pressed
//   z80.zx_render(state, mem, fb, w, h, flash)   draw screen + border into a w x h 8-bit RGB332
//                                           or 16-bit RGB565 framebuffer (e.g. picodvi's)
//   z80.zx_audio(state, buf, pos, n, fill) -> pos   the frame's beeper as n int16 mono samples
//                                           into the ring buf (array('h')) at pos, plus `fill`
//                                           samples of decay after them; CFG_AUDIO_VOL scales
//   z80.zx_audio_reset(state)               DC blocker at rest (call when the stream starts)
//
// Stop semantics:
//   - STOP_TRAP_PC fires *before* executing the instruction at a trap address. The first
//     instruction of each run() call is never trapped, so resuming without changing PC
//     executes it.
//   - STOP_PORT_OUT / STOP_CON_FULL fire after the OUT instruction completes.
//     R_STOP_PORT / R_STOP_VAL give the port and value.
//   - STOP_HALT fires after a HALT (if CFG_STOP_ON_HALT, default on).
//
// Note for QSTRs: names must appear literally as MP_QSTR_xxx (no ## token pasting), because
// the QSTR scanner doesn't run the preprocessor.
#include "py/dynruntime.h"
#include "z80wrap.h"   // core + wrapper logic, shared with a host (ctypes) build

static wrap_t *get_state(mp_obj_t o) {
    mp_buffer_info_t bi;
    mp_get_buffer_raise(o, &bi, MP_BUFFER_RW);
    if (bi.len < sizeof(wrap_t)) {
        mp_raise_ValueError(MP_ERROR_TEXT("state too small"));
    }
    return (wrap_t *)bi.buf;
}

// ---- Python functions ----

static mp_obj_t mz_init(mp_obj_t st) {
    wrap_init(get_state(st));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mz_init_obj, mz_init);

static mp_obj_t mz_run(mp_obj_t st, mp_obj_t mem_o, mp_obj_t budget_o) {
    wrap_t *w = get_state(st);
    mp_buffer_info_t mb;
    mp_get_buffer_raise(mem_o, &mb, MP_BUFFER_RW);
    if (mb.len < 65536) {
        mp_raise_ValueError(MP_ERROR_TEXT("mem must be 65536 bytes"));
    }
    uint32_t budget = (uint32_t)mp_obj_get_int_truncated(budget_o);
    return MP_OBJ_NEW_SMALL_INT(wrap_run(w, (uint8_t *)mb.buf, budget));
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_run_obj, mz_run);

static mp_obj_t mz_zx_run(mp_obj_t st, mp_obj_t mem_o, mp_obj_t budget_o) {
    wrap_t *w = get_state(st);
    mp_buffer_info_t mb;
    mp_get_buffer_raise(mem_o, &mb, MP_BUFFER_RW);
    if (mb.len < 65536) {
        mp_raise_ValueError(MP_ERROR_TEXT("mem must be 65536 bytes"));
    }
    uint32_t budget = (uint32_t)mp_obj_get_int_truncated(budget_o);
    return MP_OBJ_NEW_SMALL_INT(wrap_zx_run(w, (uint8_t *)mb.buf, budget));
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_zx_run_obj, mz_zx_run);

static mp_obj_t mz_zx_keys(mp_obj_t st, mp_obj_t rows_o) {
    wrap_t *w = get_state(st);
    mp_buffer_info_t bi;
    mp_get_buffer_raise(rows_o, &bi, MP_BUFFER_READ);
    wrap_zx_keys(w, (const uint8_t *)bi.buf, bi.len);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(mz_zx_keys_obj, mz_zx_keys);

// zx_render(state, mem, fb, width, height, flash)
static mp_obj_t mz_zx_render(size_t n_args, const mp_obj_t *args) {
    wrap_t *w = get_state(args[0]);
    mp_buffer_info_t mb, fb;
    mp_get_buffer_raise(args[1], &mb, MP_BUFFER_READ);
    mp_get_buffer_raise(args[2], &fb, MP_BUFFER_WRITE);
    if (mb.len < 65536) {
        mp_raise_ValueError(MP_ERROR_TEXT("mem must be 65536 bytes"));
    }
    if (wrap_zx_render(w, (const uint8_t *)mb.buf, (uint8_t *)fb.buf, fb.len,
        mp_obj_get_int(args[3]), mp_obj_get_int(args[4]), mp_obj_is_true(args[5])) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("bad framebuffer size"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mz_zx_render_obj, 6, 6, mz_zx_render);

// zx_audio(state, buf, pos, n, fill) -> next pos
static mp_obj_t mz_zx_audio(size_t n_args, const mp_obj_t *args) {
    wrap_t *w = get_state(args[0]);
    mp_buffer_info_t bb;
    mp_get_buffer_raise(args[1], &bb, MP_BUFFER_WRITE);
    if ((uintptr_t)bb.buf & 1) {
        mp_raise_ValueError(MP_ERROR_TEXT("buffer not 16-bit aligned"));
    }
    mp_int_t pos = mp_obj_get_int(args[2]), n = mp_obj_get_int(args[3]);
    mp_int_t fill = mp_obj_get_int(args[4]);
    if (pos < 0 || n < 0 || fill < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("negative argument"));
    }
    return mp_obj_new_int_from_uint(wrap_zx_audio(w, (int16_t *)bb.buf, bb.len / 2,
        (uint32_t)pos, (uint32_t)n, (uint32_t)fill));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mz_zx_audio_obj, 5, 5, mz_zx_audio);

static mp_obj_t mz_zx_audio_reset(mp_obj_t st) {
    wrap_zx_audio_reset(get_state(st));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mz_zx_audio_reset_obj, mz_zx_audio_reset);

static mp_obj_t mz_get_reg(mp_obj_t st, mp_obj_t r_o) {
    uint32_t v;
    if (wrap_get_reg(get_state(st), mp_obj_get_int(r_o), &v) != WRAP_OK) {
        mp_raise_ValueError(MP_ERROR_TEXT("bad register"));
    }
    return mp_obj_new_int_from_uint(v);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mz_get_reg_obj, mz_get_reg);

static mp_obj_t mz_set_reg(mp_obj_t st, mp_obj_t r_o, mp_obj_t v_o) {
    wrap_t *w = get_state(st);
    uint32_t v = (uint32_t)mp_obj_get_int_truncated(v_o);
    if (wrap_set_reg(w, mp_obj_get_int(r_o), v) != WRAP_OK) {
        mp_raise_ValueError(MP_ERROR_TEXT("bad register"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_set_reg_obj, mz_set_reg);

static mp_obj_t mz_set_trap(mp_obj_t st, mp_obj_t i_o, mp_obj_t a_o) {
    wrap_t *w = get_state(st);
    if (wrap_set_trap(w, mp_obj_get_int(i_o), mp_obj_get_int(a_o)) != WRAP_OK) {
        mp_raise_ValueError(MP_ERROR_TEXT("trap index 0..7"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_set_trap_obj, mz_set_trap);

static mp_obj_t mz_set_port_stop(mp_obj_t st, mp_obj_t p_o, mp_obj_t on_o) {
    wrap_set_port_stop(get_state(st), (uint8_t)mp_obj_get_int(p_o), mp_obj_get_int(on_o) != 0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_set_port_stop_obj, mz_set_port_stop);

static mp_obj_t mz_set_port_in(mp_obj_t st, mp_obj_t p_o, mp_obj_t v_o) {
    wrap_t *w = get_state(st);
    w->port_in_val[(uint8_t)mp_obj_get_int(p_o)] = (uint8_t)mp_obj_get_int(v_o);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_set_port_in_obj, mz_set_port_in);

static mp_obj_t mz_config(mp_obj_t st, mp_obj_t k_o, mp_obj_t v_o) {
    if (wrap_config(get_state(st), mp_obj_get_int(k_o), mp_obj_get_int(v_o)) != WRAP_OK) {
        mp_raise_ValueError(MP_ERROR_TEXT("bad config key"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mz_config_obj, mz_config);

static mp_obj_t mz_con_write(mp_obj_t st, mp_obj_t buf_o) {
    wrap_t *w = get_state(st);
    mp_buffer_info_t bi;
    mp_get_buffer_raise(buf_o, &bi, MP_BUFFER_READ);
    return MP_OBJ_NEW_SMALL_INT(wrap_con_write(w, (const uint8_t *)bi.buf, bi.len));
}
static MP_DEFINE_CONST_FUN_OBJ_2(mz_con_write_obj, mz_con_write);

static mp_obj_t mz_con_read(mp_obj_t st) {
    wrap_t *w = get_state(st);
    mp_obj_t r = mp_obj_new_bytes(w->out_buf, w->out_len);
    w->out_len = 0;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mz_con_read_obj, mz_con_read);

static mp_obj_t mz_gen_int(mp_obj_t st, mp_obj_t d_o) {
    z80_gen_int(&get_state(st)->cpu, (uint8_t)mp_obj_get_int(d_o));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(mz_gen_int_obj, mz_gen_int);

static mp_obj_t mz_gen_nmi(mp_obj_t st) {
    z80_gen_nmi(&get_state(st)->cpu);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mz_gen_nmi_obj, mz_gen_nmi);

// Debug: address of a buffer's data / of this module's code (to see SRAM vs PSRAM placement).
static mp_obj_t mz_buf_addr(mp_obj_t o) {
    mp_buffer_info_t bi;
    mp_get_buffer_raise(o, &bi, MP_BUFFER_READ);
    return mp_obj_new_int_from_uint((uintptr_t)bi.buf);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mz_buf_addr_obj, mz_buf_addr);

static mp_obj_t mz_code_addr(void) {
    return mp_obj_new_int_from_uint((uintptr_t)&z80_step);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mz_code_addr_obj, mz_code_addr);

mp_obj_t mpy_init(mp_obj_fun_bc_t *self, size_t n_args, size_t n_kw, mp_obj_t *args) {
    MP_DYNRUNTIME_INIT_ENTRY
    mp_store_global(MP_QSTR_init, MP_OBJ_FROM_PTR(&mz_init_obj));
    mp_store_global(MP_QSTR_run, MP_OBJ_FROM_PTR(&mz_run_obj));
    mp_store_global(MP_QSTR_get_reg, MP_OBJ_FROM_PTR(&mz_get_reg_obj));
    mp_store_global(MP_QSTR_set_reg, MP_OBJ_FROM_PTR(&mz_set_reg_obj));
    mp_store_global(MP_QSTR_set_trap, MP_OBJ_FROM_PTR(&mz_set_trap_obj));
    mp_store_global(MP_QSTR_set_port_stop, MP_OBJ_FROM_PTR(&mz_set_port_stop_obj));
    mp_store_global(MP_QSTR_set_port_in, MP_OBJ_FROM_PTR(&mz_set_port_in_obj));
    mp_store_global(MP_QSTR_config, MP_OBJ_FROM_PTR(&mz_config_obj));
    mp_store_global(MP_QSTR_con_write, MP_OBJ_FROM_PTR(&mz_con_write_obj));
    mp_store_global(MP_QSTR_con_read, MP_OBJ_FROM_PTR(&mz_con_read_obj));
    mp_store_global(MP_QSTR_gen_int, MP_OBJ_FROM_PTR(&mz_gen_int_obj));
    mp_store_global(MP_QSTR_gen_nmi, MP_OBJ_FROM_PTR(&mz_gen_nmi_obj));
    mp_store_global(MP_QSTR_buf_addr, MP_OBJ_FROM_PTR(&mz_buf_addr_obj));
    mp_store_global(MP_QSTR_code_addr, MP_OBJ_FROM_PTR(&mz_code_addr_obj));
    mp_store_global(MP_QSTR_zx_run, MP_OBJ_FROM_PTR(&mz_zx_run_obj));
    mp_store_global(MP_QSTR_zx_keys, MP_OBJ_FROM_PTR(&mz_zx_keys_obj));
    mp_store_global(MP_QSTR_zx_render, MP_OBJ_FROM_PTR(&mz_zx_render_obj));
    mp_store_global(MP_QSTR_zx_audio, MP_OBJ_FROM_PTR(&mz_zx_audio_obj));
    mp_store_global(MP_QSTR_zx_audio_reset, MP_OBJ_FROM_PTR(&mz_zx_audio_reset_obj));

    mp_store_global(MP_QSTR_STATE_SIZE, MP_OBJ_NEW_SMALL_INT(sizeof(wrap_t)));
    mp_store_global(MP_QSTR_STOP_BUDGET, MP_OBJ_NEW_SMALL_INT(STOP_BUDGET));
    mp_store_global(MP_QSTR_STOP_HALT, MP_OBJ_NEW_SMALL_INT(STOP_HALT));
    mp_store_global(MP_QSTR_STOP_TRAP_PC, MP_OBJ_NEW_SMALL_INT(STOP_TRAP_PC));
    mp_store_global(MP_QSTR_STOP_PORT_OUT, MP_OBJ_NEW_SMALL_INT(STOP_PORT_OUT));
    mp_store_global(MP_QSTR_STOP_CON_FULL, MP_OBJ_NEW_SMALL_INT(STOP_CON_FULL));
    mp_store_global(MP_QSTR_STOP_FRAME, MP_OBJ_NEW_SMALL_INT(STOP_FRAME));

    mp_store_global(MP_QSTR_PC, MP_OBJ_NEW_SMALL_INT(R_PC));
    mp_store_global(MP_QSTR_SP, MP_OBJ_NEW_SMALL_INT(R_SP));
    mp_store_global(MP_QSTR_IX, MP_OBJ_NEW_SMALL_INT(R_IX));
    mp_store_global(MP_QSTR_IY, MP_OBJ_NEW_SMALL_INT(R_IY));
    mp_store_global(MP_QSTR_AF, MP_OBJ_NEW_SMALL_INT(R_AF));
    mp_store_global(MP_QSTR_BC, MP_OBJ_NEW_SMALL_INT(R_BC));
    mp_store_global(MP_QSTR_DE, MP_OBJ_NEW_SMALL_INT(R_DE));
    mp_store_global(MP_QSTR_HL, MP_OBJ_NEW_SMALL_INT(R_HL));
    mp_store_global(MP_QSTR_AF_, MP_OBJ_NEW_SMALL_INT(R_AF_));
    mp_store_global(MP_QSTR_BC_, MP_OBJ_NEW_SMALL_INT(R_BC_));
    mp_store_global(MP_QSTR_DE_, MP_OBJ_NEW_SMALL_INT(R_DE_));
    mp_store_global(MP_QSTR_HL_, MP_OBJ_NEW_SMALL_INT(R_HL_));
    mp_store_global(MP_QSTR_A, MP_OBJ_NEW_SMALL_INT(R_A));
    mp_store_global(MP_QSTR_F, MP_OBJ_NEW_SMALL_INT(R_F));
    mp_store_global(MP_QSTR_I, MP_OBJ_NEW_SMALL_INT(R_I));
    mp_store_global(MP_QSTR_R, MP_OBJ_NEW_SMALL_INT(R_R));
    mp_store_global(MP_QSTR_WZ, MP_OBJ_NEW_SMALL_INT(R_WZ));
    mp_store_global(MP_QSTR_IFF1, MP_OBJ_NEW_SMALL_INT(R_IFF1));
    mp_store_global(MP_QSTR_IFF2, MP_OBJ_NEW_SMALL_INT(R_IFF2));
    mp_store_global(MP_QSTR_IM, MP_OBJ_NEW_SMALL_INT(R_IM));
    mp_store_global(MP_QSTR_HALTED, MP_OBJ_NEW_SMALL_INT(R_HALTED));
    mp_store_global(MP_QSTR_STOP_PORT, MP_OBJ_NEW_SMALL_INT(R_STOP_PORT));
    mp_store_global(MP_QSTR_STOP_VAL, MP_OBJ_NEW_SMALL_INT(R_STOP_VAL));
    mp_store_global(MP_QSTR_TRAP_INDEX, MP_OBJ_NEW_SMALL_INT(R_TRAP_INDEX));
    mp_store_global(MP_QSTR_SLICE_T, MP_OBJ_NEW_SMALL_INT(R_SLICE_T));
    mp_store_global(MP_QSTR_TOTAL_T_LO, MP_OBJ_NEW_SMALL_INT(R_TOTAL_T_LO));
    mp_store_global(MP_QSTR_TOTAL_T_HI, MP_OBJ_NEW_SMALL_INT(R_TOTAL_T_HI));
    mp_store_global(MP_QSTR_FRAME_T, MP_OBJ_NEW_SMALL_INT(R_FRAME_T));
    mp_store_global(MP_QSTR_FE, MP_OBJ_NEW_SMALL_INT(R_FE));
    mp_store_global(MP_QSTR_FE_N, MP_OBJ_NEW_SMALL_INT(R_FE_N));
    mp_store_global(MP_QSTR_FRAMES, MP_OBJ_NEW_SMALL_INT(R_FRAMES));
    mp_store_global(MP_QSTR_AUD_PEAK, MP_OBJ_NEW_SMALL_INT(R_AUD_PEAK));

    mp_store_global(MP_QSTR_CFG_CON_STATUS, MP_OBJ_NEW_SMALL_INT(CFG_CON_STATUS));
    mp_store_global(MP_QSTR_CFG_CON_DATA, MP_OBJ_NEW_SMALL_INT(CFG_CON_DATA));
    mp_store_global(MP_QSTR_CFG_STOP_ON_HALT, MP_OBJ_NEW_SMALL_INT(CFG_STOP_ON_HALT));
    mp_store_global(MP_QSTR_CFG_ROM_TOP, MP_OBJ_NEW_SMALL_INT(CFG_ROM_TOP));
    mp_store_global(MP_QSTR_CFG_ZX, MP_OBJ_NEW_SMALL_INT(CFG_ZX));
    mp_store_global(MP_QSTR_CFG_FRAME_LEN, MP_OBJ_NEW_SMALL_INT(CFG_FRAME_LEN));
    mp_store_global(MP_QSTR_CFG_KEMPSTON, MP_OBJ_NEW_SMALL_INT(CFG_KEMPSTON));
    mp_store_global(MP_QSTR_CFG_EAR, MP_OBJ_NEW_SMALL_INT(CFG_EAR));
    mp_store_global(MP_QSTR_CFG_INT_LEN, MP_OBJ_NEW_SMALL_INT(CFG_INT_LEN));
    mp_store_global(MP_QSTR_CFG_AUDIO_VOL, MP_OBJ_NEW_SMALL_INT(CFG_AUDIO_VOL));
    MP_DYNRUNTIME_INIT_EXIT
}
