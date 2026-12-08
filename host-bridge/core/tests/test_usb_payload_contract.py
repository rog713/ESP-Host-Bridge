from __future__ import annotations

import argparse
import unittest
from unittest import mock

from esp_host_bridge.runtime import RuntimeState, build_status_line, build_usb_status_frames, process_usb_commands, should_write_usb_frame
from esp_host_bridge.telemetry.hostinfo import describe_host, using_host

LINUX_HOST = describe_host({}, "Linux")
HA_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")
UNRAID_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "unraid"}, "Linux")


def setUpModule() -> None:
    # Every test here runs on a plain Linux host unless it says otherwise with using_host(...).
    global _HOST_CM
    _HOST_CM = using_host(LINUX_HOST)
    _HOST_CM.__enter__()


def tearDownModule() -> None:
    _HOST_CM.__exit__(None, None, None)


class UsbPayloadContractTests(unittest.TestCase):
    def _polled(self, *, homeassistant: bool = False) -> dict:
        return {
            "host": {
                "enabled": True,
                "metrics": {
                    "cpu_pct": 12.3,
                    "mem_pct": 67.8,
                    "uptime_s": 1234,
                    "cpu_temp_c": 45.6,
                    "cpu_temp_available": True,
                    "disk_temp_available": True,
                    "active_iface": "eth0" if homeassistant else "en13",
                    "active_disk": "/dev/nvme0n1" if homeassistant else "/dev/disk3",
                    "rx_kbps": 10,
                    "tx_kbps": 20,
                    "disk_r_kbs": 30,
                    "disk_w_kbs": 40,
                    "disk_temp_c": 51.2,
                    "disk_usage_pct": 73.4,
                },
            },
            "docker": {
                "enabled": True,
                "counts": {"running": 11, "stopped": 4, "unhealthy": 1} if homeassistant else {"running": 1, "stopped": 2, "unhealthy": 3},
                "compact": "ESP Home Bridge|up;File Editor|down" if homeassistant else "alpha|up;bravo|down",
                "api_ok": True if homeassistant else None,
            },
            "vms": {
                "enabled": True,
                "counts": {"running": 46, "stopped": 0, "paused": 0, "other": 0} if homeassistant else {"running": 4, "stopped": 5, "paused": 6, "other": 7},
                "compact": "ESPHome|running|0|0|Running;MQTT|running|0|0|Running" if homeassistant else "vm-a|running|2|2048|Running",
                "api_ok": True if homeassistant else None,
            },
        }

    def test_sleeping_display_still_allows_hb1_hello_recovery_frame(self) -> None:
        state = RuntimeState(display_sleeping=True)
        self.assertTrue(should_write_usb_frame("HB1|T=HELLO|SEQ=1|PWR=RUNNING\n", state))
        self.assertFalse(should_write_usb_frame("HB1|T=SYS|SEQ=2|PWR=RUNNING\n", state))
        self.assertFalse(should_write_usb_frame("CPU=12.3,POWER=RUNNING\n", state))

    def test_process_usb_commands_allows_workload_commands_when_host_cmds_disabled(self) -> None:
        state = RuntimeState()
        command_args = argparse.Namespace(docker_socket="/tmp/docker.sock", virsh_binary="virsh", virsh_uri="qemu:///session")

        class FakeSerial:
            in_waiting = 23

            @staticmethod
            def read(_n: int) -> bytes:
                return b"CMD=docker_start:nginx\n"

        command_spec = mock.Mock()
        command_spec.owner_id = "docker"
        command_spec.command_id = "docker_start"

        with (
            mock.patch("esp_host_bridge.runtime.match_registered_command", return_value=command_spec),
            mock.patch("esp_host_bridge.runtime.handle_display_state_command", return_value=False),
            mock.patch("esp_host_bridge.runtime.dispatch_integration_command", return_value=True) as dispatch_mock,
        ):
            process_usb_commands(FakeSerial(), "", state, command_args=command_args, allow_host_cmds=False)

        dispatch_mock.assert_called_once()
        self.assertEqual(dispatch_mock.call_args.args[0], "docker_start:nginx")
        self.assertEqual(dispatch_mock.call_args.args[1].args.docker_socket, "/tmp/docker.sock")

    def test_process_usb_commands_keeps_host_power_commands_disabled_when_host_cmds_disabled(self) -> None:
        state = RuntimeState()

        class FakeSerial:
            in_waiting = 13

            @staticmethod
            def read(_n: int) -> bytes:
                return b"CMD=shutdown\n"

        command_spec = mock.Mock()
        command_spec.owner_id = "host"
        command_spec.command_id = "host_shutdown"

        with (
            mock.patch("esp_host_bridge.runtime.match_registered_command", return_value=command_spec),
            mock.patch("esp_host_bridge.runtime.handle_display_state_command", return_value=False),
            mock.patch("esp_host_bridge.runtime.dispatch_integration_command") as dispatch_mock,
            mock.patch("esp_host_bridge.runtime.execute_host_command") as host_cmd_mock,
        ):
            process_usb_commands(FakeSerial(), "", state, allow_host_cmds=False)

        dispatch_mock.assert_not_called()
        host_cmd_mock.assert_not_called()

    def test_host_power_command_acknowledgement_uses_hb1_hello(self) -> None:
        state = RuntimeState(hb1_proto_seen=True)

        class FakeSerial:
            in_waiting = 13
            written = b""

            @staticmethod
            def read(_n: int) -> bytes:
                return b"CMD=shutdown\n"

            @classmethod
            def write(cls, payload: bytes) -> None:
                cls.written += payload

            @staticmethod
            def flush() -> None:
                return None

        command_spec = mock.Mock()
        command_spec.owner_id = "host"
        command_spec.command_id = "host_shutdown"

        with (
            mock.patch("esp_host_bridge.runtime.match_registered_command", return_value=command_spec),
            mock.patch("esp_host_bridge.runtime.handle_display_state_command", return_value=False),
            mock.patch("esp_host_bridge.runtime.execute_host_command") as host_cmd_mock,
            mock.patch("esp_host_bridge.runtime.time.sleep"),
        ):
            process_usb_commands(FakeSerial(), "", state, allow_host_cmds=True)

        ack = FakeSerial.written.decode()
        self.assertTrue(ack.startswith("HB1|T=HELLO|"))
        self.assertIn("|HOSTNAME=", ack)
        self.assertIn("|PWR=SHUTTING_DOWN", ack)
        self.assertNotIn("POWER=", ack)
        host_cmd_mock.assert_called_once()

    def test_host_mode_status_line_rotation_is_hb1_only(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()
        with (
            mock.patch("esp_host_bridge.runtime.poll_integrations", return_value=self._polled()),
            using_host(LINUX_HOST),
            mock.patch("esp_host_bridge.runtime.SUPERVISOR_TOKEN", ""),
            mock.patch("esp_host_bridge.runtime._iface_ipv4_address", return_value="192.168.6.2"),
            mock.patch("esp_host_bridge.runtime._iface_mac_address", return_value=""),
        ):
            lines = [build_status_line(args, state) for _ in range(6)]

        self.assertTrue(all(line.startswith("HB1|") for line in lines))
        self.assertEqual([line.split("|", 2)[1] for line in lines], ["T=HELLO", "T=SYS", "T=WORK"] * 2)
        self.assertIn("|HOSTNAME=", lines[0])
        self.assertIn("|HOSTIP=192.168.6.2", lines[0])
        self.assertIn("|PWR=RUNNING", lines[0])
        self.assertIn("|MODE=LINUX", lines[1])
        self.assertNotIn("|HAMODE=", lines[1])
        self.assertNotIn("|UNRAID=", lines[1])
        self.assertNotIn("|DISKR=", lines[1])
        self.assertNotIn("|DISKW=", lines[1])
        self.assertNotIn("|PWR=", lines[1])
        self.assertNotIn("|PWR=", lines[2])

    def test_hb1_view_handshake_uses_three_frame_contract(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()

        class FakeSerial:
            in_waiting = 24

            @staticmethod
            def read(_n: int) -> bytes:
                return b"HB1|T=VIEW|PAGE=DOCKER\n"

        process_usb_commands(FakeSerial(), "", state)
        with (
            mock.patch("esp_host_bridge.runtime.poll_integrations", return_value=self._polled()),
            using_host(LINUX_HOST),
            mock.patch("esp_host_bridge.runtime.SUPERVISOR_TOKEN", ""),
            mock.patch("esp_host_bridge.runtime._iface_mac_address", return_value=""),
        ):
            lines = [build_status_line(args, state) for _ in range(3)]

        self.assertTrue(state.hb1_proto_seen)
        self.assertEqual(state.hb1_active_page, "DOCKER")
        self.assertTrue(lines[0].startswith("HB1|T=HELLO|"))
        self.assertTrue(any("|T=SYS|" in line for line in lines))
        self.assertTrue(any("|T=WORK|" in line for line in lines))
        self.assertFalse(any("|T=SVCS|" in line for line in lines))
        self.assertFalse(any("|T=DET|" in line for line in lines))
        self.assertFalse(any(line.startswith(prefix) for line in lines for prefix in ("SABEN=", "PLEXEN=", "JELLYEN=", "PIHOLEEN=")))

    def test_homeassistant_mode_status_line_rotation_is_hb1_only(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()
        with (
            mock.patch("esp_host_bridge.runtime.poll_integrations", return_value=self._polled(homeassistant=True)),
            using_host(HA_HOST),
            mock.patch("esp_host_bridge.runtime.SUPERVISOR_TOKEN", "token"),
        ):
            lines = [build_status_line(args, state) for _ in range(3)]

        self.assertTrue(all(line.startswith("HB1|") for line in lines))
        self.assertIn("|MODE=HOMEASSISTANT", lines[1])
        self.assertIn("|DOCKTXT=ESP Home Bridge/up;File Editor/down", lines[2])
        self.assertIn("|VMSTXT=ESPHome/running/0/0/Running;MQTT/running/0/0/Running", lines[2])

    def test_homeassistant_mode_uses_hb1_frames_after_hb1_handshake(self) -> None:
        state = RuntimeState(hb1_proto_seen=True, hb1_active_page="HOME")
        frames = build_usb_status_frames(
            {
                "CPU": "12.3",
                "MEM": "67.8",
                "TEMP": "45.6",
                "TEMPAV": "1",
                "UP": "1234",
                "RX": "10",
                "TX": "20",
                "POWER": "RUNNING",
            },
            state,
        )

        self.assertTrue(frames)
        self.assertTrue(all(frame.startswith("HB1|") for frame in frames))
        self.assertTrue(frames[0].startswith("HB1|T=HELLO|"))
        self.assertNotIn("|REQ=VIEW|", frames[0])
        self.assertTrue(any("|T=SYS|" in frame for frame in frames))
        self.assertFalse(any(frame.startswith("CPU=") for frame in frames))


if __name__ == "__main__":
    unittest.main()
