// SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
//
// SPDX-License-Identifier: MIT
// CircuitPython native module _zxtape: the ZX Spectrum tape decoder (zxtape_dec.h).
//   init(st)                                   st = bytearray(STATE_SIZE)
//   feed(st, x, start, count, out[, ear, ear_bit0]) -> samples used
//        x: int16 buffer (array("h") from USBIn.record); decodes x[start:start+count].
//        Stops right after a finished block (st.done = 1, see zxdec.py).
//        out: bytearray for the block's bytes (flag..xor); ear: optional bit buffer.
//   flush(st) -> 1 if a block in progress was finished
#include "py/dynruntime.h"
#include "zxtape_dec.h"

static zxdec_t *get_st(mp_obj_t o) {
    mp_buffer_info_t bi;
    mp_get_buffer_raise(o, &bi, MP_BUFFER_RW);
    if (bi.len < sizeof(zxdec_t)) {
        mp_raise_ValueError(MP_ERROR_TEXT("state too small"));
    }
    return (zxdec_t *)bi.buf;
}

static mp_obj_t zx_init(mp_obj_t st) {
    zxd_init(get_st(st));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zx_init_obj, zx_init);

static mp_obj_t zx_feed(size_t n_args, const mp_obj_t *args) {
    zxdec_t *d = get_st(args[0]);
    mp_buffer_info_t xb, ob, eb;
    mp_get_buffer_raise(args[1], &xb, MP_BUFFER_READ);
    mp_int_t start = mp_obj_get_int(args[2]);
    mp_int_t count = mp_obj_get_int(args[3]);
    mp_get_buffer_raise(args[4], &ob, MP_BUFFER_WRITE);
    if (start < 0 || count < 0 || (size_t)(start + count) * 2 > xb.len) {
        mp_raise_ValueError(MP_ERROR_TEXT("bad sample range"));
    }
    uint8_t *ear = NULL;
    uint32_t ear_bit0 = 0;
    if (n_args > 5 && args[5] != mp_const_none) {
        mp_get_buffer_raise(args[5], &eb, MP_BUFFER_WRITE);
        ear = (uint8_t *)eb.buf;
        ear_bit0 = n_args > 6 ? (uint32_t)mp_obj_get_int(args[6]) : 0;
        if ((size_t)((ear_bit0 + count + 7) / 8) > eb.len) {
            mp_raise_ValueError(MP_ERROR_TEXT("ear buffer too small"));
        }
    }
    uint32_t used = zxd_feed(d, (const int16_t *)xb.buf + start, (uint32_t)count,
        (uint8_t *)ob.buf, (uint32_t)ob.len, ear, ear_bit0);
    return mp_obj_new_int(used);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zx_feed_obj, 5, 7, zx_feed);

static mp_obj_t zx_flush(mp_obj_t st) {
    return mp_obj_new_int(zxd_flush(get_st(st)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zx_flush_obj, zx_flush);

mp_obj_t mpy_init(mp_obj_fun_bc_t *self, size_t n_args, size_t n_kw, mp_obj_t *args) {
    MP_DYNRUNTIME_INIT_ENTRY
    mp_store_global(MP_QSTR_init, MP_OBJ_FROM_PTR(&zx_init_obj));
    mp_store_global(MP_QSTR_feed, MP_OBJ_FROM_PTR(&zx_feed_obj));
    mp_store_global(MP_QSTR_flush, MP_OBJ_FROM_PTR(&zx_flush_obj));
    mp_store_global(MP_QSTR_STATE_SIZE, MP_OBJ_NEW_SMALL_INT(sizeof(zxdec_t)));
    MP_DYNRUNTIME_INIT_EXIT
}
