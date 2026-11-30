# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
# SPDX-License-Identifier: MIT
# Builds _zxtape.mpy (the ZX Spectrum tape decoder) as a CircuitPython native module.
#
#   make MPY_DIR=/path/to/circuitpython
#
# Needs the Arm GNU toolchain (arm-none-eabi-*) on PATH. build.py runs this in a temporary copy
# of the folder and names the output _zxtape.armv7emsp.mpy. MPY_DIR's MPY_VERSION /
# MPY_SUB_VERSION must match the board firmware (6.3 on CircuitPython 11.x).

ifndef MPY_DIR
$(error set MPY_DIR to a CircuitPython checkout: make MPY_DIR=/path/to/circuitpython)
endif
MOD = _zxtape
SRC = zxtape_nm.c
# armv7emsp = Fruit Jam (RP2350)
ARCH ?= armv7emsp
OPT ?= -O2
# dynruntime.mk appends -Os after CFLAGS; only CFLAGS_EXTRA comes after it.
CFLAGS_EXTRA += $(OPT)
include $(MPY_DIR)/py/dynruntime.mk
