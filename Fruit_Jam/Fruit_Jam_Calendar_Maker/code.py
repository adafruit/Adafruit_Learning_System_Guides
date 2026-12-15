# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""Calendar Maker for the Fruit Jam: make a wall calendar and print it from the board.

Copy this project's files and its ``art/`` folder to the CIRCUITPY drive, and the libraries
to ``/lib``. Settings are saved to ``/saves/calendar_data.json``.
"""

import os

import cal_display

# Make the display before the app's imports fill internal RAM (see cal_display.py)
cal_display.setup_display()

import cal_ui  # pylint: disable=wrong-import-position

cal_ui.main(os.getcwd())
