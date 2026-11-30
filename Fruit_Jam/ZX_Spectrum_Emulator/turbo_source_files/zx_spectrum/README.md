# ZX Spectrum Emulator: the native modules' source

This folder is the source of the two native modules in `../../zx_spectrum/`:

- `z80.armv7emsp.mpy`: the Z80 CPU, the ZX Spectrum ULA (keyboard matrix, EAR, border and
  beeper, Kempston joystick), the 50 Hz frame loop with its interrupt, the screen drawing into
  the HDMI framebuffer, and the beeper sound.
- `_zxtape.armv7emsp.mpy`: the cassette tape decoder. It turns audio from a USB audio adapter
  into TAP blocks, for loading from a real cassette player.

Everything else the emulator runs is a Python file in `zx_spectrum/`.

**Credits:** the Z80 core is [superzazu/z80](https://github.com/superzazu/z80) by Nicolas
Allemand (MIT license, see `z80_natmod/superzazu_z80/LICENSE`), commit
`d64fe10a2274e5e40019b1086bf7d8990cbc5f23`, with the two patches in `z80_natmod/patches/` applied.

```
build.py                         builds both .mpy files (runs each folder's Makefile)
z80_natmod/Makefile              builds z80.mpy
z80_natmod/modz80.c              CircuitPython bindings (module z80)
z80_natmod/z80wrap.h             state, ports, ZX Spectrum ULA, frame loop, rendering, audio
z80_natmod/superzazu_z80/        the Z80 core, patched (z80.c, z80.h, LICENSE)
z80_natmod/patches/              the changes made to the upstream core (already applied)
zxtape_natmod/Makefile           builds _zxtape.mpy
zxtape_natmod/zxtape_nm.c        CircuitPython bindings (module _zxtape)
zxtape_natmod/zxtape_dec.h       the tape decoder (the header comment describes the algorithm)
```

## Building

You need:

- A CircuitPython checkout at the same `.mpy` version as the firmware. The shipped modules
  were built against CircuitPython 11.x sources (`.mpy` format 6.3, arch armv7emsp) and run on
  the Fruit Jam with 11.0.0-beta.0. Loading `name.armv7emsp.mpy` as `import name` needs
  CircuitPython 11.0.0-alpha.1 or later.
- `pyelftools` for the checkout's `tools/mpy_ld.py` (`pip install pyelftools`).
- The Arm GNU toolchain (`arm-none-eabi-gcc`), e.g. 15.2.rel1 from developer.arm.com.

```
python3 build.py --circuitpython /path/to/circuitpython \
    --toolchain /path/to/arm-gnu-toolchain-15.2.rel1/bin
```

This writes `z80.armv7emsp.mpy` and `_zxtape.armv7emsp.mpy`. Copy them next to `code.py`.
Building from this folder with toolchain 15.2.rel1 gives modules byte-identical to the ones
in `zx_spectrum/`.

Notes:

- The patches add three opt-in macros to the core and change nothing without them.
  `Z80_DIRECT_MEM` makes memory accesses index the 64 KB Python `bytearray` directly instead
  of calling a function per byte. `Z80_PORT16` passes the full 16-bit port address, which the
  Spectrum keyboard needs (the half-row is picked by A8-A15). `Z80_WRITE_OK` drops writes to
  the ROM.
- `z80.c` is compiled into `modz80.c`'s translation unit through `z80wrap.h`, with `printf`
  compiled out (native modules have no libc).
- `z80` is built at `-O3`: on the Fruit Jam that ran the Z80 instruction tests about 9%
  faster than `-O2` (10.1 vs 9.2 million T-states per second; a real Spectrum needs 3.5).
- `code.py` imports `z80` right after the HDMI framebuffer is made and before the large Python
  modules load. Its code then still goes to internal SRAM. When it loaded later it landed in
  PSRAM, and BASIC ran about 2 ms per frame slower.
- The ROM is never patched. The tape routines (LD-BYTES, SA-BYTES, SA-CONTRL) are trapped by
  address in the frame loop, so `.tap` files load at once and SAVE writes to a file.
- The tape decoder filters out 120 Hz mains hum (a notch, Q 25) before it looks for pulses.
  Some cassette decks add hum at twice the mains frequency; when it is within about 20 dB of
  the tape signal the pilot tone never locks. In 50 Hz countries, `zxdec.Decoder.set_notch(100)`
  retunes it; `set_notch(0)` turns it off.
