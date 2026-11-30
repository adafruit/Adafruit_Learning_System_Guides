# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""Build z80.armv7emsp.mpy and _zxtape.armv7emsp.mpy from a CircuitPython checkout.

python3 build.py --circuitpython /path/to/circuitpython

Both are C, built as CircuitPython native modules for armv7emsp (RP2350: the
Fruit Jam) with the Makefile in each folder:

- z80_natmod/     the Z80 CPU (superzazu/z80), the ZX Spectrum ULA, frame loop,
                  screen drawing and beeper sound: z80.armv7emsp.mpy
- zxtape_natmod/  the cassette tape decoder (USB audio in -> TAP blocks):
                  _zxtape.armv7emsp.mpy

It needs:

- a CircuitPython checkout at the same .mpy version as the firmware
  (CircuitPython 11.x),
- pyelftools for the checkout's tools/mpy_ld.py (pip install pyelftools),
- the Arm GNU toolchain (arm-none-eabi-gcc) on PATH, or its bin folder
  passed with --toolchain.

The build runs in a temporary copy of each folder, so no build files are
left here. Copy the two .mpy files next to code.py: `import z80` and
`import _zxtape` load them on a board whose microcontroller.cpu.architecture
is armv7emsp.
"""

from pathlib import Path
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

MODULES = (("z80_natmod", "z80"), ("zxtape_natmod", "_zxtape"))  # (folder, module name)

p = argparse.ArgumentParser()
p.add_argument("--circuitpython", required=True, type=Path)
p.add_argument(
    "--toolchain",
    type=Path,
    help="folder with arm-none-eabi-gcc (default: find it on PATH)",
)
p.add_argument(
    "--output-dir",
    default=Path("."),
    type=Path,
    help="where to write the .mpy files (default: the current folder)",
)
a = p.parse_args()
here = Path(__file__).resolve().parent

env = dict(os.environ)
if a.toolchain:
    env["PATH"] = str(a.toolchain.resolve()) + os.pathsep + env["PATH"]
if not shutil.which("arm-none-eabi-gcc", path=env["PATH"]):
    sys.exit("arm-none-eabi-gcc not found: put it on PATH or use --toolchain")

for folder, mod in MODULES:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / folder
        shutil.copytree(
            here / folder,
            work,
            ignore=shutil.ignore_patterns("build", "build-*", "*.mpy", "__pycache__"),
        )
        subprocess.run(
            [
                "make",
                "MPY_DIR=" + str(a.circuitpython.resolve()),
                "PYTHON=" + sys.executable,
            ],
            cwd=work,
            env=env,
            check=True,
        )
        out = a.output_dir / (mod + ".armv7emsp.mpy")
        shutil.copyfile(work / (mod + ".mpy"), out)
        print("wrote", out)
