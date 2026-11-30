# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
# SPDX-License-Identifier: MIT
# Builds z80.mpy (the superzazu Z80 core + modz80.c wrapper) as a CircuitPython native module.
#
#   make MPY_DIR=/path/to/circuitpython
#
# Needs the Arm GNU toolchain (arm-none-eabi-*) on PATH. build.py runs this in a temporary copy
# of the folder and names the output z80.armv7emsp.mpy. MPY_DIR's MPY_VERSION / MPY_SUB_VERSION
# must match the board firmware (6.3 on CircuitPython 11.x).

ifndef MPY_DIR
$(error set MPY_DIR to a CircuitPython checkout: make MPY_DIR=/path/to/circuitpython)
endif
MOD = z80
SRC = modz80.c
# armv7emsp = Fruit Jam (RP2350)
ARCH ?= armv7emsp
OPT ?= -O3
# dynruntime.mk appends -Os after CFLAGS; only CFLAGS_EXTRA comes after it.
CFLAGS_EXTRA += $(OPT)
include $(MPY_DIR)/py/dynruntime.mk
