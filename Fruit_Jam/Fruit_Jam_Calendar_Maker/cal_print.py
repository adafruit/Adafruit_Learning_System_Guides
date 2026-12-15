# SPDX-FileCopyrightText: Copyright (c) 2026 Tim Cocks for Adafruit Industries
#
# SPDX-License-Identifier: MIT
# pylint: disable=import-outside-toplevel,broad-except
"""Calendar Maker printing: connect to the printer, check it, send the months, follow the job.

Runs on the Fruit Jam (AirLift through the core's ``_airlift`` when web workflow is set up, so
``ESP_SPIcontrol()`` with no pins) and on CPython (``socket``).

Two transports (the settings' ``printer.transport``):
* ``wifi``: the printer is always reached by its saved IP address. ``find_network_printers``
  (a one-shot mDNS query, ``adafruit_paperprint.discover``) only lists printers for the user
  to choose from; the chosen one's IP, port and path are saved;
* ``usb``: IPP over USB (USB printer class 7/1/4, ``adafruit_paperprint.ipp_usb``) to the one
  printer with the saved VID/PID + serial number on the Fruit Jam's USB host.

Nothing here retries a print by itself.
"""

PRINTER_STATES = {3: "idle", 4: "printing", 5: "stopped"}
JOB_STATES = {
    3: "pending",
    4: "held",
    5: "printing",
    6: "stopped",
    7: "canceled",
    8: "aborted",
    9: "completed",
}
QUERY = (
    "printer-make-and-model",
    "printer-state",
    "printer-state-reasons",
    "document-format-supported",
    "media-ready",
    "media-supported",
    "urf-supported",  # "SRGB24" in it: the printer takes colour pages
)


class Cancelled(Exception):
    """Raised from the progress callback to stop sending."""


def connect(host, port=631):
    """An open ``adafruit_paperprint`` connection to ``host:port``: native Wi-Fi, AirLift,
    or CPython."""
    try:
        import socketpool
        import wifi

        from adafruit_paperprint.tcp import TcpConnection

        return TcpConnection(host, port, pool=socketpool.SocketPool(wifi.radio))
    except ImportError:
        pass
    try:
        from adafruit_esp32spi import adafruit_esp32spi
    except ImportError:  # CPython
        from adafruit_paperprint.tcp import TcpConnection

        return TcpConnection(host, port)
    from adafruit_paperprint.esp32spi import EspSpiConnection

    return EspSpiConnection(adafruit_esp32spi.ESP_SPIcontrol(), host, port)


def _udp():
    """A ``adafruit_paperprint.discover`` UDP transport: native Wi-Fi, AirLift, or CPython."""
    from adafruit_paperprint import discover

    try:
        import socketpool
        import wifi

        return discover.SocketUdp(socketpool.SocketPool(wifi.radio))
    except ImportError:
        pass
    try:
        from adafruit_esp32spi import adafruit_esp32spi
    except ImportError:  # CPython
        return discover.SocketUdp()
    return discover.EspSpiUdp(adafruit_esp32spi.ESP_SPIcontrol())


def find_network_printers(timeout=3.0):
    """The IPP printers that answer a one-shot mDNS query within ``timeout`` seconds, as
    ``adafruit_paperprint.discover`` dicts (``name``, ``ip``, ``port``, ``path``, ``urf`` ...),
    sorted by name. Printers shared through avahi (Linux) may not answer.
    """
    from adafruit_paperprint import discover

    return discover.find_printers(_udp(), timeout)


def _usb_text(dev, name):
    try:
        v = getattr(dev, name)
    except Exception:  # a string read is a USB transfer; it can fail
        return None
    return v.strip() if isinstance(v, str) and v.strip() else None


def find_usb_printers(devices=None):
    """The IPP-over-USB printers on the USB host, as dicts ``vid``, ``pid``, ``serial`` (may be
    ``None``) and ``name``. ``devices``: the devices to look at; default every ``usb.core``
    device. Other devices (mouse, keyboard) only have their configuration descriptor read, as
    the mouse finder does too."""
    from adafruit_paperprint import ipp_usb

    if devices is None:
        import usb.core

        devices = usb.core.find(find_all=True)
    found = []
    for dev in devices:
        try:
            if not ipp_usb.ipp_usb_interfaces(dev):
                continue
            vid, pid = dev.idVendor, dev.idProduct
        except Exception:  # a device that won't answer is not our printer
            continue
        maker, product = _usb_text(dev, "manufacturer"), _usb_text(dev, "product")
        if maker and product and product.startswith(maker):
            maker = None  # "HP" + "HP ENVY 4500" -> "HP ENVY 4500"
        name = " ".join(t for t in (maker, product) if t) or "%04x:%04x" % (vid, pid)
        found.append(
            {
                "vid": vid,
                "pid": pid,
                "serial": _usb_text(dev, "serial_number"),
                "name": name,
            }
        )
    return found


def connect_usb(vid, pid, serial=None):
    """An IPP-over-USB ``adafruit_paperprint`` connection to the one matching printer (opened
    on first use). Raises ``RuntimeError`` if it isn't connected (or matches more than one device).
    """
    from adafruit_paperprint import ipp_usb

    return ipp_usb.IppUsbConnection(ipp_usb.find_device(vid, pid, serial))


def _first(attrs, key, default=None):
    v = attrs.get(key)
    if isinstance(v, (list, tuple)):
        return v[0] if v else default
    return default if v is None else v


def _list(attrs, key):
    v = attrs.get(key)
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def supports_color(attrs):
    """``True`` if the printer takes colour URF pages (``SRGB24`` in ``urf-supported``)."""
    return "SRGB24" in _list(attrs, "urf-supported")


def summarize(attrs, media=None):
    """Printer attributes -> ``(lines, problem)``: short status lines for the screen, and an
    error message if the printer can't take this job (``None`` if it can)."""
    model = _first(attrs, "printer-make-and-model", "unknown printer")
    state = _first(attrs, "printer-state")
    reasons = [r for r in _list(attrs, "printer-state-reasons") if r != "none"]
    formats = _list(attrs, "document-format-supported")
    ready = _list(attrs, "media-ready")
    lines = [
        str(model),
        "State: %s" % PRINTER_STATES.get(state, state),
        "Reasons: %s" % (", ".join(reasons) if reasons else "none"),
        "Paper loaded: %s" % (", ".join(ready) if ready else "not reported"),
    ]
    problem = None
    if "image/urf" not in formats:
        problem = "This printer doesn't take image/urf (AirPrint raster)"
    elif state == 5:
        problem = "The printer is stopped: " + (", ".join(reasons) or "check it")
    elif media is not None and ready and media not in ready:
        lines.append("Note: %s is not the paper loaded" % media)
    return lines, problem


def open_printer(host, port=631, path="/ipp/print"):
    """A ``adafruit_paperprint`` ``IppPrinter`` on a new connection (opened on first use)."""
    from adafruit_paperprint.printer import IppPrinter

    return IppPrinter(connect(host, port), path=path)


def open_usb_printer(vid, pid, serial=None):
    """A ``adafruit_paperprint`` ``IppPrinter`` over IPP-over-USB
    (``ipp://localhost/ipp/print``)."""
    from adafruit_paperprint.printer import IppPrinter

    return IppPrinter(connect_usb(vid, pid, serial))


def open_for(printer_settings):
    """The printer the settings' ``printer`` dict names, by its transport."""
    p = printer_settings
    if p.get("transport") == "usb":
        if p.get("usb_vid") is None or p.get("usb_pid") is None:
            raise RuntimeError("no USB printer chosen")
        return open_usb_printer(p["usb_vid"], p["usb_pid"], p.get("usb_serial"))
    return open_printer(p["host"], int(p["port"]), p.get("path") or "/ipp/print")


def close(printer):
    try:
        printer.conn.close()
    except Exception:  # closing a dead connection must not hide the real error
        pass


def query(printer):
    """Get-Printer-Attributes for :data:`QUERY`. Returns the attributes dict."""
    return printer.get_attributes(QUERY)


def send(printer, pages, media="na_letter_8.5x11in", job_name="Calendar", color=False):
    """Print-Job with ``urf_document(pages)``; ``pages`` is a lazy generator (``App.pages``),
    so each page is drawn and encoded only as it is sent. Its ``on_page`` callback reports
    progress; raise :class:`Cancelled` there to stop sending. ``color``: the pages are colour
    (SRGB24), sent with ``print-color-mode`` ``color``. Returns the job id."""
    from adafruit_paperprint.page import urf_document

    job = printer.print_job(
        urf_document(pages),
        job_name=job_name,
        job_attrs=printer.job_attributes_for(
            media=media, color_mode="color" if color else "monochrome"
        ),
    )
    return _first(job, "job-id")


def job_state(printer, job_id):
    """``(state name, reasons, done)`` for ``job_id`` (one Get-Job-Attributes)."""
    attrs = printer.job(job_id)
    state = _first(attrs, "job-state")
    reasons = [r for r in _list(attrs, "job-state-reasons") if r != "none"]
    return JOB_STATES.get(state, str(state)), reasons, state is not None and state >= 7


def cancel(printer, job_id):
    printer.cancel(job_id)
