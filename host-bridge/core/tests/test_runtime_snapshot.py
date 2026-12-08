from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
import unittest
from unittest import mock

from esp_host_bridge.integrations.base import ConfigFieldSpec, effective_poll_interval, poll_due_for_view, view_matches
from esp_host_bridge.runtime import (
    RunnerManager,
    RuntimeState,
    _detect_app_version,
    build_browser_only_metric_snapshot,
    build_browser_status_payload,
    build_runtime_snapshot,
    build_runtime_metric_snapshot,
    handle_display_state_command,
)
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


class RuntimeSnapshotTests(unittest.TestCase):
    def _polled(self) -> dict:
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
                    "active_iface": "en13",
                    "active_disk": "/dev/disk3",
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
                "counts": {"running": 1, "stopped": 2, "unhealthy": 3},
                "compact": "alpha|up;bravo|down",
                "api_ok": None,
            },
            "vms": {
                "enabled": True,
                "counts": {"running": 4, "stopped": 5, "paused": 6, "other": 7},
                "compact": "vm-a|running|2|2048|Running",
                "api_ok": None,
            },
        }

    def test_detect_app_version_prefers_local_pyproject_over_installed_metadata(self) -> None:
        pyproject_text = Path(__file__).resolve().parents[1].joinpath("pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject_text)
        self.assertIsNotNone(match)
        expected_version = str(match.group(1))
        with mock.patch.dict("os.environ", {}, clear=False):
            with mock.patch("importlib.metadata.version", return_value="2026.4.3.dev6"):
                self.assertEqual(_detect_app_version(), expected_version)

    def test_metric_snapshot_uses_docker_vm_keys_outside_homeassistant_mode(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()
        with (
            using_host(LINUX_HOST),
            mock.patch("esp_host_bridge.runtime.SUPERVISOR_TOKEN", ""),
        ):
            metrics = build_runtime_metric_snapshot(args, state, self._polled())

        self.assertNotIn("HAMODE", metrics)
        self.assertNotIn("UNRAID", metrics)
        self.assertIn("DOCKER", metrics)
        self.assertIn("DOCKEREN", metrics)
        self.assertIn("DOCKRUN", metrics)
        self.assertIn("VMS", metrics)
        self.assertIn("VMSEN", metrics)
        self.assertIn("VMSRUN", metrics)
        for key in (
            "ADDONS",
            "ADDONSEN",
            "ADDONSRUN",
            "ADDONSSTOP",
            "ADDONSISSUE",
            "INTEGRATIONS",
            "INTEGRATIONSEN",
            "INTEGRATIONSRUN",
            "INTEGRATIONSSTOP",
            "INTEGRATIONSPAUSE",
            "INTEGRATIONSOTHER",
        ):
            self.assertNotIn(key, metrics)

    def test_metric_snapshot_keeps_homeassistant_alias_keys_in_homeassistant_mode(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()
        with (
            using_host(HA_HOST),
            mock.patch("esp_host_bridge.runtime.SUPERVISOR_TOKEN", "token"),
        ):
            metrics = build_runtime_metric_snapshot(args, state, self._polled())

        self.assertNotIn("HAMODE", metrics)
        self.assertEqual(metrics["ADDONS"], metrics["DOCKER"])
        self.assertEqual(metrics["ADDONSRUN"], metrics["DOCKRUN"])
        self.assertEqual(metrics["INTEGRATIONS"], metrics["VMS"])
        self.assertEqual(metrics["INTEGRATIONSRUN"], metrics["VMSRUN"])

    def test_view_matches_uses_hb1_active_page(self) -> None:
        state = RuntimeState(hb1_active_page="INFO_1")
        self.assertTrue(view_matches(state, "INFO_1"))
        self.assertTrue(view_matches(state, "info_1"))
        self.assertFalse(view_matches(state, "DOCKER"))

    def test_effective_poll_interval_applies_display_sleep_multiplier(self) -> None:
        cache = {"consecutive_failures": 0}
        self.assertEqual(
            effective_poll_interval(cache, base_interval=10.0, sleeping=True, sleep_throttle_multiplier=3.0),
            30.0,
        )
        self.assertEqual(
            effective_poll_interval(
                cache,
                base_interval=10.0,
                active=True,
                active_interval=3.0,
                sleeping=True,
                sleep_throttle_multiplier=3.0,
            ),
            9.0,
        )

    def test_poll_due_for_view_prefers_active_page_interval(self) -> None:
        cache = {"last_refresh_ts": 96.0, "consecutive_failures": 0}
        ctx = mock.Mock()
        ctx.now = 100.0
        ctx.state = RuntimeState(hb1_active_page="DOCKER")
        self.assertTrue(poll_due_for_view(cache, ctx, base_interval=10.0, active_pages=("DOCKER",), active_interval=3.0))

        cache = {"last_refresh_ts": 96.0, "consecutive_failures": 0}
        ctx.state = RuntimeState(hb1_active_page="HOME")
        self.assertFalse(poll_due_for_view(cache, ctx, base_interval=10.0, active_pages=("DOCKER",), active_interval=3.0))

    def test_display_wake_forces_integration_refresh(self) -> None:
        state = RuntimeState(
            display_sleeping=True,
            integration_cache={
                "docker": {"last_refresh_ts": 123.0, "effective_interval": 10.0, "consecutive_failures": 2},
                "vms": {"last_refresh_ts": 456.0, "effective_interval": 30.0},
            },
        )
        self.assertTrue(handle_display_state_command("display_wake", state))
        self.assertFalse(state.display_sleeping)
        self.assertTrue(state.display_refresh_pending)
        self.assertEqual(state.tx_frame_index, 0)
        self.assertEqual(state.integration_cache["docker"]["last_refresh_ts"], 0.0)
        self.assertEqual(state.integration_cache["docker"]["effective_interval"], 0.0)
        self.assertEqual(state.integration_cache["docker"]["consecutive_failures"], 2)
        self.assertEqual(state.integration_cache["vms"]["last_refresh_ts"], 0.0)
        self.assertEqual(state.integration_cache["vms"]["effective_interval"], 0.0)

    def test_build_runtime_snapshot_normalizes_metrics_and_usb_frames(self) -> None:
        args = argparse.Namespace(disable_docker_polling=False, disable_vm_polling=False)
        state = RuntimeState()
        with (
            mock.patch("esp_host_bridge.runtime.poll_integrations", return_value=self._polled()),
            mock.patch("esp_host_bridge.runtime._iface_ipv4_address", return_value="192.168.6.2"),
            mock.patch("esp_host_bridge.runtime._iface_mac_address", return_value=""),
        ):
            snapshot = build_runtime_snapshot(args, state, now=100.0)

        self.assertEqual(snapshot["metric_snapshot"]["CPU"], "12.3")
        self.assertEqual(snapshot["metric_snapshot"]["IFACE"], "en13")
        self.assertEqual(snapshot["metric_snapshot"]["DOCKER"], "alpha|up;bravo|down")
        self.assertEqual(snapshot["metric_snapshot"]["VMS"], "vm-a|running|2|2048|Running")
        self.assertEqual(len(snapshot["usb_frames"]), 3)
        hello, system, workloads = snapshot["usb_frames"]
        self.assertTrue(hello.startswith(f"HB1|T=HELLO|SEQ=1|SESSION={state.hb1_session_id}|HOSTNAME="))
        self.assertIn("|PWR=RUNNING|REQ=VIEW|HOSTIP=192.168.6.2", hello)
        self.assertIn("|MODE=LINUX", system)
        self.assertIn("|CPU=12.3|MEM=67.8|TEMP=45.6|TEMPAV=1", system)
        self.assertIn("|DISK=51.2|DISKTAV=1|DISKPCT=73.4", system)
        self.assertNotIn("|DISKR=", system)
        self.assertNotIn("|DISKW=", system)
        self.assertIn("|DOCKEN=1|DOCKTXT=alpha/up;bravo/down", workloads)
        self.assertIn("|VMSEN=1|VMSTXT=vm-a/running/2/2048/Running", workloads)

    def test_build_browser_status_payload_exposes_redacted_agent_cmd_alias(self) -> None:
        fake_secret_field = ConfigFieldSpec("demo_secret", "str", "", secret=True, cli_flag="--demo-secret")
        with mock.patch(
            "esp_host_bridge.integrations.registry.get_registered_secret_config_fields",
            return_value=(fake_secret_field,),
        ):
            payload = build_browser_status_payload(
                {
                    "cmd": ["python3", "-m", "esp_host_bridge", "agent", "--demo-secret", "secret"],
                    "command_registry": [],
                    "integration_health": {},
                    "last_metrics": {},
                },
                redact_mask="***",
            )
        self.assertEqual(payload["cmd"][-1], "***")
        self.assertEqual(payload["agent_cmd"][-1], "***")

    def test_build_browser_status_payload_restores_status_aliases(self) -> None:
        payload = build_browser_status_payload(
            {
                "comm_status": {"serial_connected": True},
                "esp_status": {"wifi_ip": "192.0.2.9"},
                "command_registry": [],
                "integration_health": {"host": {"integration_id": "host", "enabled": True, "available": True}},
            },
        )
        self.assertTrue(payload["serial_connected"])
        self.assertNotIn("ready_text", payload)
        self.assertEqual(payload["wifi_ip"], "192.0.2.9")
        self.assertTrue(payload["comm_status"]["connected"])
        self.assertNotIn("ready_text", payload["comm_status"])
        self.assertTrue(payload["esp_status"]["serial_connected"])
        self.assertNotIn("ready_text", payload["esp_status"])

    def test_build_browser_only_metric_snapshot_excludes_usb_keys(self) -> None:
        browser_only = build_browser_only_metric_snapshot(
            {"CPU": "12.3", "RX": "10", "DOCKER": "alpha|up", "POWER": "RUNNING", "BROWSER_ONLY": "1"},
            (
                "HB1|T=HELLO|SEQ=1|SESSION=ABC|PWR=RUNNING\n",
                "HB1|T=SYS|SEQ=2|MODE=GENERIC|CPU=12.3|RX=10\n",
                "HB1|T=WORK|SEQ=3|DOCKTXT=alpha/up\n",
            ),
        )
        self.assertNotIn("CPU", browser_only)
        self.assertNotIn("RX", browser_only)
        self.assertNotIn("DOCKER", browser_only)
        self.assertEqual(browser_only["BROWSER_ONLY"], "1")

    def test_runner_captures_hb1_and_ignores_legacy_metric_frames(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")
        runner._try_capture_metrics(
            "INFO: HB1|T=SYS|SEQ=2|MODE=GENERIC|CPU=12.3|MEM=67.8|PWR=RUNNING"
        )
        runner._try_capture_metrics(
            "INFO: HB1|T=WORK|SEQ=3|DOCKEN=1|DOCKTXT=alpha/up;bravo/down|"
            "VMSEN=1|VMSTXT=vm-a/stopped/2/1024/Stopped"
        )
        runner._try_capture_metrics("INFO: CPU=99.9,MEM=88.8,POWER=STOPPED")

        self.assertEqual(runner._last_metrics["CPU"], "12.3")
        self.assertEqual(runner._last_metrics["MEM"], "67.8")
        self.assertEqual(runner._last_metrics["POWER"], "RUNNING")
        self.assertEqual(runner._last_metrics["DOCKER"], "alpha|up;bravo|down")
        self.assertEqual(runner._last_metrics["VMS"], "vm-a|stopped|2|1024|Stopped")

    def test_runner_reports_auto_selected_serial_port(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")

        runner._update_comm_state_from_line(
            "2026-08-10 16:48:33 INFO: serial connected: /dev/ttyACM0 @ 115200"
        )

        self.assertEqual(runner.status()["comm_status"]["active_serial_port"], "/dev/ttyACM0")

    def test_runner_browser_metrics_do_not_create_wrapper_metric(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")
        payload = json.dumps({"DISKR": "30", "DISKW": "40"}, separators=(",", ":"))
        line = f"INFO: BROWSER_METRICS={payload}"

        runner._try_capture_metrics(line)
        runner._try_capture_browser_metrics(line)

        self.assertEqual(runner._last_metrics["DISKR"], "30")
        self.assertEqual(runner._last_metrics["DISKW"], "40")
        self.assertNotIn("BROWSER_METRICS", runner._last_metrics)

    def test_runner_captures_firmware_identity(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")
        build_id = "a" * 64

        runner._try_capture_esp_firmware(
            f"INFO usb_rx: ESP=FIRMWARE,NAME=ost-key,DISPLAY=V3.5,BUILD={build_id}"
        )

        status = runner.status()["esp_status"]
        self.assertEqual(status["firmware_name"], "ost-key")
        self.assertEqual(status["firmware_display_version"], "V3.5")
        self.assertEqual(status["firmware_build_id"], build_id)
        self.assertLess(status["firmware_age_s"], 1.0)

    def test_build_browser_status_payload_derives_v3_contract_from_base_status(self) -> None:
        base_status = {
            "cmd": ["python3", "-m", "esp_host_bridge", "agent", "--demo-secret", "secret"],
            "last_metrics": {
                "CPU": "10.0",
                "TEMP": "45.0",
                "MEM": "50.0",
                "UP": "123",
                "RX": "1",
                "TX": "2",
                "IFACE": "en13",
                "TEMPAV": "1",
                "HATOKEN": "0",
                "HADOCKAPI": "-1",
                "HAVMSAPI": "-1",
                "DOCKEREN": "1",
                "VMSEN": "1",
                "POWER": "RUNNING",
                "DOCKRUN": "1",
                "DOCKSTOP": "1",
                "DOCKUNH": "0",
                "DOCKER": "alpha|up;bravo|down",
                "VMSRUN": "1",
                "VMSSTOP": "0",
                "VMSPAUSE": "0",
                "VMSOTHER": "0",
                "VMS": "vm-a|running|2|2048|Running",
            },
            "integration_health": {
                "host": {"integration_id": "host", "enabled": True, "available": True, "source": "local", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": ["host_shutdown", "host_restart"]},
                "docker": {"integration_id": "docker", "enabled": True, "available": True, "source": "docker_socket", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": ["docker_start", "docker_stop"]},
                "vms": {"integration_id": "vms", "enabled": True, "available": True, "source": "virsh", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": ["vm_start", "vm_stop", "vm_force_stop", "vm_restart"]},
            },
            "command_registry": [
                {"command_id": "host_shutdown", "owner_id": "host", "patterns": ["shutdown"]},
                {"command_id": "docker_start", "owner_id": "docker", "patterns": ["docker_start:"]},
                {"command_id": "vm_start", "owner_id": "vms", "patterns": ["vm_start:"]},
            ],
        }

        with mock.patch("esp_host_bridge.runtime.redact_agent_command_args", side_effect=lambda argv, mask: list(argv[:-1]) + [mask]):
            payload = build_browser_status_payload(base_status, redact_mask="***")

        self.assertEqual(payload["cmd"][-1], "***")
        self.assertNotIn("preview_ui", payload)
        self.assertNotIn("preview_cards", payload)
        self.assertNotIn("summary_bar", payload)
        self.assertIn("monitor_dashboard", payload)
        self.assertIn("monitor_detail_payloads", payload)
        self.assertEqual(payload["monitor_detail_payloads"]["docker_list"]["items"][0]["name"], "alpha")
        self.assertNotIn("integration_overview", payload)

    def test_build_browser_status_payload_omits_internal_command_registry(self) -> None:
        with using_host(HA_HOST):
            payload = build_browser_status_payload(
                {
                    "cmd": ["python3", "-m", "esp_host_bridge", "agent"],
                    "last_metrics": {"POWER": "RUNNING"},
                    "integration_health": {
                        "host": {"integration_id": "host", "enabled": True, "available": True, "source": "local", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": ["host_shutdown", "host_restart"]},
                        "docker": {"integration_id": "docker", "enabled": True, "available": True, "source": "home_assistant_supervisor", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": ["docker_start", "docker_stop"]},
                        "vms": {"integration_id": "vms", "enabled": True, "available": True, "source": "home_assistant_core_websocket", "last_refresh_age_s": 1.0, "last_success_age_s": 1.0, "last_error": None, "commands": []},
                    },
                    "command_registry": [
                        {"command_id": "host_shutdown", "owner_id": "host", "patterns": ["shutdown"], "homeassistant_enabled": True},
                        {"command_id": "docker_start", "owner_id": "docker", "patterns": ["docker_start:"], "homeassistant_enabled": True},
                        {"command_id": "vm_start", "owner_id": "vms", "patterns": ["vm_start:"], "homeassistant_enabled": False},
                    ],
                },
            )

        self.assertNotIn("command_registry", payload)
        self.assertNotIn("integration_overview", payload)


if __name__ == "__main__":
    unittest.main()
