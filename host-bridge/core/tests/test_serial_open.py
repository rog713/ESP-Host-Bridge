"""Opening the port must not reset an ESP32-S3 on its USB-Serial-JTAG (the ESP-IDF display firmware).

The chip resets when it sees RTS on with DTR off, so the lines are set before the port opens: DTR on, RTS off.
"""

from __future__ import annotations

import unittest
from unittest import mock

from esp_host_bridge import serial as hb_serial


class FakeSerial:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []
        self.is_open = False
        self._dtr = None
        self._rts = None

    def __setattr__(self, name: str, value: object) -> None:
        if name in ("dtr", "rts"):
            self.events.append((name, value))
            object.__setattr__(self, "_" + name, value)
        else:
            object.__setattr__(self, name, value)

    def open(self) -> None:
        self.events.append(("open", (self._dtr, self._rts)))
        self.is_open = True

    def close(self) -> None:
        self.is_open = False


class SerialOpenTests(unittest.TestCase):
    def test_lines_are_set_before_the_port_opens(self) -> None:
        made: list[FakeSerial] = []

        def factory() -> FakeSerial:
            made.append(FakeSerial())
            return made[-1]

        with mock.patch.object(hb_serial.serial, "Serial", side_effect=factory):
            port = hb_serial._open_without_reset("/dev/cu.usbmodem1", 115200)
        events = made[0].events
        opened = events.index(("open", (True, False)))
        self.assertTrue(port.is_open)
        # Nothing touches the lines after the open, and at no point is RTS on with DTR off.
        self.assertTrue(all(name != "dtr" and name != "rts" for name, _ in events[opened + 1:]))
        self.assertNotIn(("rts", True), events)

    def test_runtime_open_uses_it(self) -> None:
        with mock.patch.object(hb_serial, "pick_serial_port", return_value="/dev/cu.usbmodem1"), \
                mock.patch.object(hb_serial, "_open_without_reset", return_value=object()) as opener:
            port, name = hb_serial.try_open_serial_once(None, 115200)
        opener.assert_called_once_with("/dev/cu.usbmodem1", 115200)
        self.assertEqual(name, "/dev/cu.usbmodem1")


class AutoDetectTests(unittest.TestCase):
    """With no port set, only an Espressif USB device is picked; a Zigbee stick or the board's own serial port never is."""

    def _ports(self, *rows):
        from types import SimpleNamespace
        return [SimpleNamespace(device=d, vid=v) for d, v in rows]

    def _pick(self, rows, last=None):
        fake = mock.Mock()
        fake.comports.return_value = self._ports(*rows)
        with mock.patch.object(hb_serial, "list_ports", fake):
            return hb_serial.pick_serial_port(None, last_port=last)

    def test_only_the_espressif_device(self) -> None:
        rows = [("/dev/ttyACM0", 0x1CF1), ("/dev/ttyS0", None), ("/dev/ttyUSB0", 0x10C4), ("/dev/ttyACM1", 0x303A)]
        self.assertEqual(self._pick(rows), "/dev/ttyACM1")

    def test_nothing_when_no_display_is_plugged_in(self) -> None:
        self.assertIsNone(self._pick([("/dev/ttyACM0", 0x1CF1), ("/dev/ttyS0", None)]))
        self.assertIsNone(self._pick([("/dev/ttyUSB0", 0x10C4)], last="/dev/ttyUSB0"))

    def test_macos_call_out_device_and_last_port(self) -> None:
        rows = [("/dev/tty.usbmodem1101", 0x303A), ("/dev/cu.usbmodem1101", 0x303A)]
        self.assertEqual(self._pick(rows), "/dev/cu.usbmodem1101")
        rows = [("/dev/ttyACM0", 0x303A), ("/dev/ttyACM1", 0x303A)]
        self.assertEqual(self._pick(rows, last="/dev/ttyACM1"), "/dev/ttyACM1")

    def test_a_port_the_user_set_is_used_as_given(self) -> None:
        fake = mock.Mock()
        fake.comports.return_value = self._ports(("/dev/ttyUSB0", 0x10C4))
        with mock.patch.object(hb_serial, "list_ports", fake):
            self.assertEqual(hb_serial.pick_serial_port("/dev/ttyUSB0"), "/dev/ttyUSB0")


if __name__ == "__main__":
    unittest.main()
