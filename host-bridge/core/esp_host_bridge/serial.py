from __future__ import annotations


import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

try:
    import serial  # type: ignore
except Exception:
    serial = None

try:
    from serial.tools import list_ports  # type: ignore
except Exception:
    list_ports = None

from .config import _clean_str
from .runtime import SERIAL_RETRY_SECONDS
from .telemetry.hostinfo import current_host


def get_available_ports() -> list[str]:
    if list_ports is None:
        return []
    try:
        return sorted(p.device for p in list_ports.comports())
    except Exception:
        return []


# Espressif's USB vendor id: the display's chip presents it both as the ESP-IDF firmware's USB-Serial-JTAG and as the
# ESPHome firmware's TinyUSB port.
ESPRESSIF_VID = 0x303A


def get_display_ports() -> list[str]:
    """Ports that can be the display: Espressif USB devices only. Auto-detection never picks anything else, so a Zigbee
    or Z-Wave stick, a USB-serial adapter or the board's own serial port is never opened and written to."""
    if list_ports is None:
        return []
    try:
        return sorted(p.device for p in list_ports.comports() if getattr(p, "vid", None) == ESPRESSIF_VID)
    except Exception:
        return []

USB_SERIAL_JTAG_PID = 0x1001


def get_download_ports() -> list[str]:
    """Espressif USB-Serial-JTAG ports: a display held in download mode (BOOT pressed while it is plugged in) shows up
    as one, and so does a display already running this firmware."""
    if list_ports is None:
        return []
    try:
        return sorted(p.device for p in list_ports.comports()
                      if getattr(p, "vid", None) == ESPRESSIF_VID and getattr(p, "pid", None) == USB_SERIAL_JTAG_PID)
    except Exception:
        return []

def list_serial_port_choices() -> list[str]:
    choices: list[str] = []
    seen: set[str] = set()

    def _add(path: Optional[str]) -> None:
        if not path:
            return
        p = str(path).strip()
        if not p or p in seen:
            return
        seen.add(p)
        choices.append(p)

    # Prefer stable Linux/Unraid symlinks first when present.
    by_id_dir = Path('/dev/serial/by-id')
    try:
        if by_id_dir.is_dir():
            for item in sorted(by_id_dir.iterdir(), key=lambda x: x.name.lower()):
                _add(str(item))
    except Exception:
        pass

    for port in get_available_ports():
        _add(port)

    if current_host().is_macos:
        # On macOS the call-out device (/dev/cu.*) is the one to open from the host; /dev/tty.* waits for carrier.
        cu = [p for p in choices if p.startswith("/dev/cu.")]
        tty = [p for p in choices if p.startswith("/dev/tty.")]
        choices = cu + tty + [p for p in choices if p not in cu and p not in tty]
    return choices

def serial_io_bypassed(port: Optional[str]) -> bool:
    value = _clean_str(port, "")
    return value.upper() in {"NONE", "DEBUG"}

def _open_without_reset(port: str, baud: int):
    """Opens a serial port without pulsing the board's reset.

    An ESP32-S3 on its built-in USB-Serial-JTAG (the ESP-IDF display firmware) resets when it sees RTS on with DTR
    off. Opening a port with pyserial's defaults and then clearing DTR before RTS passes through exactly that state,
    so the lines are set before the port opens instead: DTR on, RTS off. ESPHome displays (TinyUSB CDC) ignore them.
    """
    s = serial.Serial()
    s.port = port
    s.baudrate = baud
    s.timeout = 1
    s.write_timeout = 2
    s.dtr = True
    s.rts = False
    # One opener at a time: a second Host Bridge (another user, an old container) gets "busy" instead of sharing the
    # line and garbling both. (pyserial takes an advisory lock on POSIX.)
    if os.name != "nt":
        s.exclusive = True
    s.open()
    return s


def test_serial_open(port: Optional[str], baud: int) -> tuple[bool, str]:
    if serial_io_bypassed(port):
        return True, "serial bypass mode enabled; no USB serial device will be opened"
    if serial is None:
        return False, 'pyserial is not installed. Install with: pip install pyserial'

    p = (port or '').strip()
    if not p:
        return False, 'serial port is required'

    try:
        baud_i = int(baud)
    except Exception:
        return False, 'invalid baud rate'
    if baud_i <= 0:
        return False, 'invalid baud rate'

    try:
        s = _open_without_reset(p, baud_i)
        try:
            s.close()
        except Exception:
            pass
        return True, f'opened {p} @ {baud_i}'
    except Exception as e:
        return False, f'failed to open {p}: {e}'

def _safe_realpath(path: str) -> str:
    try:
        return os.path.realpath(path)
    except Exception:
        return path

def pick_serial_port(requested: Optional[str], last_port: Optional[str] = None) -> Optional[str]:
    available = get_available_ports()
    if requested:
        req = requested.strip()
        if not req:
            requested = None
        else:
            req_abs = req if req.startswith("/dev/") or re.match(r"^[A-Za-z]+\d+$", req) else f"/dev/{req}"
            req_real = _safe_realpath(req_abs)
            for p in available:
                if req == p or req_abs == p:
                    return p
            if os.path.exists(req_abs):
                return req_abs
            if os.path.exists(req_abs):
                for p in available:
                    if _safe_realpath(p) == req_real:
                        return p
            logging.warning("serial port not found: %s", requested)
            if available:
                logging.warning("available ports:")
                for p in available:
                    logging.warning("  - %s", p)
            else:
                logging.warning("no serial ports detected.")
            return None

    # No port set: only an Espressif USB device is taken (see get_display_ports); with none plugged in, nothing is
    # opened and the agent looks again on its next try. On macOS the call-out device is the one to open.
    candidates = get_display_ports()
    if last_port and last_port in candidates:
        return last_port
    cu = [p for p in candidates if p.startswith("/dev/cu.")]
    others = [p for p in candidates if not p.startswith("/dev/tty.")]
    return (cu or others or candidates or [None])[0]

def open_serial(requested_port: Optional[str], baud: int, last_port: Optional[str] = None):
    if serial is None:
        raise RuntimeError("pyserial is not installed. Install with: pip install pyserial")
    while True:
        s, serial_port = try_open_serial_once(requested_port, baud, last_port=last_port)
        if s is not None:
            return s, serial_port
        time.sleep(SERIAL_RETRY_SECONDS)

def try_open_serial_once(requested_port: Optional[str], baud: int, last_port: Optional[str] = None):
    if serial is None:
        raise RuntimeError("pyserial is not installed. Install with: pip install pyserial")
    serial_port = pick_serial_port(requested_port, last_port=last_port)
    if serial_port is None:
        logging.warning("no serial port available, retrying in %ss", SERIAL_RETRY_SECONDS)
        return None, last_port
    try:
        s = _open_without_reset(serial_port, baud)
        logging.info("serial connected: %s @ %s", serial_port, baud)
        return s, serial_port
    except Exception as e:
        logging.warning("serial open failed on %s (%s), retrying in %ss", serial_port, e, SERIAL_RETRY_SECONDS)
        return None, last_port

__all__ = [
    "get_available_ports",
    "list_serial_port_choices",
    "open_serial",
    "pick_serial_port",
    "serial_io_bypassed",
    "test_serial_open",
    "try_open_serial_once",
]
