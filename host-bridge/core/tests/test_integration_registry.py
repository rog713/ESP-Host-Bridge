from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from esp_host_bridge.config import REDACTED_SECRET_TEXT, cfg_to_agent_args, preserve_secret_fields, redact_cfg
from esp_host_bridge.integrations import (
    command_registry_snapshot,
    dispatch_integration_command,
    get_integration_spec,
    get_registered_config_fields,
    integration_dashboard_snapshot,
    integration_health_snapshot,
    monitor_dashboard_snapshot,
    monitor_detail_payload_snapshot,
    monitor_detail_snapshot,
    redact_agent_command_args,
)
from esp_host_bridge.integrations import registry as registry_mod
from esp_host_bridge.integrations.base import CommandContext, CommandSpec, ConfigFieldSpec, IntegrationSpec
from esp_host_bridge.runtime import RunnerManager, build_host_power_command_defaults, detect_host_power_command_defaults, resolve_host_command_argv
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


class IntegrationRegistryTests(unittest.TestCase):
    def test_registered_field_names_include_v3_integrations(self) -> None:
        names = {field.name for field in get_registered_config_fields()}
        self.assertTrue(
            {
                "iface",
                "disk_device",
                "disk_temp_device",
                "cpu_temp_sensor",
                "docker_socket",
                "docker_polling_enabled",
                "docker_interval",
                "virsh_binary",
                "virsh_uri",
                "vm_polling_enabled",
                "vm_interval",
                "unraid_api_enabled",
                "unraid_api_url",
                "unraid_api_key",
                "unraid_api_interval",
            }.issubset(names)
        )
        self.assertFalse(any(name.startswith(("plex_", "jellyfin_", "sab_", "pihole_", "umbrel_", "zimaos_")) for name in names))

    def test_host_docker_and_vm_specs_expose_setup_ui_metadata(self) -> None:
        host = get_integration_spec("host")
        docker = get_integration_spec("docker")
        vms = get_integration_spec("vms")
        self.assertIsNotNone(host)
        self.assertIsNotNone(docker)
        self.assertIsNotNone(vms)
        assert host is not None
        assert docker is not None
        assert vms is not None
        self.assertEqual(host.section_key, "telemetry_sources")
        self.assertEqual(docker.section_key, "docker")
        self.assertEqual(vms.section_key, "virtual_machines")
        self.assertEqual({field.name: field for field in host.config_fields}["cpu_temp_sensor"].chip_id, "cpuTempSensorChip")
        self.assertEqual({choice.label: choice for choice in docker.setup_choices}["Detected Docker Sockets"].select_id, "dockerSocketSelect")
        self.assertEqual({choice.label: choice for choice in vms.setup_choices}["Detected Virsh URIs"].select_id, "virshUriSelect")

    def test_command_registry_snapshot_exposes_expected_owners(self) -> None:
        snapshot = command_registry_snapshot()
        ids = {row["command_id"] for row in snapshot}
        owners = {row["owner_id"] for row in snapshot}
        self.assertEqual(owners, {"host", "docker", "vms"})
        self.assertTrue(
            {
                "host_shutdown",
                "host_restart",
                "docker_start",
                "docker_stop",
                "vm_start",
                "vm_stop",
                "vm_force_stop",
                "vm_restart",
            }.issubset(ids)
        )

    def test_integration_dashboard_snapshot_exposes_labels_and_action_groups(self) -> None:
        default_rows = integration_dashboard_snapshot(host=LINUX_HOST)
        homeassistant_rows = integration_dashboard_snapshot(host=HA_HOST)

        self.assertEqual([row["integration_id"] for row in default_rows], ["host", "docker", "vms"])
        self.assertEqual(default_rows[0]["label"], "Telemetry Sources")
        self.assertEqual(default_rows[1]["action_group_title"], "Docker Controls")
        self.assertEqual(default_rows[2]["action_group_title"], "VM Controls")

        by_id_ha = {row["integration_id"]: row for row in homeassistant_rows}
        self.assertEqual(by_id_ha["docker"]["label"], "Add-ons")
        self.assertEqual(by_id_ha["docker"]["action_group_title"], "Add-on Controls")
        self.assertEqual(by_id_ha["vms"]["label"], "Integrations")
        self.assertEqual(by_id_ha["vms"]["action_group_title"], "Integration Controls")

    def test_monitor_dashboard_snapshot_exposes_grouped_cards(self) -> None:
        default_rows = monitor_dashboard_snapshot(host=LINUX_HOST)
        homeassistant_rows = monitor_dashboard_snapshot(host=HA_HOST)
        self.assertEqual([row["group_id"] for row in default_rows], ["host_system", "host_network_storage"])
        self.assertEqual([row["group_id"] for row in homeassistant_rows], ["host_system", "host_network_storage"])
        self.assertEqual(default_rows[0]["cards"][0]["card_id"], "CPU")
        self.assertEqual(default_rows[0]["cards"][0]["spark_keys"], ["CPU"])
        self.assertEqual(default_rows[1]["cards"][0]["card_id"], "NET")

    def test_monitor_detail_snapshot_exposes_workload_sections(self) -> None:
        default_rows = monitor_detail_snapshot(host=LINUX_HOST)
        homeassistant_rows = monitor_detail_snapshot(host=HA_HOST)
        self.assertEqual([row["detail_id"] for row in default_rows], ["docker_list", "vm_list"])
        self.assertEqual(default_rows[0]["title"], "Containers")
        self.assertEqual(default_rows[0]["icon_class"], "mdi-docker")
        self.assertEqual(default_rows[1]["title"], "Virtual Machines")
        self.assertEqual(default_rows[1]["icon_class"], "mdi-monitor-multiple")
        self.assertEqual(homeassistant_rows[0]["title"], "Add-ons")
        self.assertEqual(homeassistant_rows[0]["icon_class"], "mdi-puzzle-outline")
        self.assertEqual(homeassistant_rows[1]["title"], "Integrations")
        self.assertEqual(homeassistant_rows[1]["icon_class"], "mdi-devices")

    def test_monitor_detail_payload_snapshot_normalizes_workload_rows(self) -> None:
        payloads = monitor_detail_payload_snapshot(
            {
                "DOCKER": "nginx|up;db|down",
                "VMS": "ubuntu|running|2|4096|Running;test|paused|2|2048|Paused",
            },
        )
        self.assertEqual([row["name"] for row in payloads["docker_list"]["items"]], ["nginx", "db"])
        self.assertEqual(payloads["docker_list"]["items"][0]["state_class"], "up")
        self.assertEqual(payloads["docker_list"]["hint"], "2 containers detected")
        self.assertEqual([row["name"] for row in payloads["vm_list"]["items"]], ["ubuntu", "test"])
        self.assertEqual(payloads["vm_list"]["items"][0]["state_class"], "running")

    def test_command_registry_snapshot_hides_vm_commands_in_homeassistant_mode(self) -> None:
        ids = {row["command_id"] for row in command_registry_snapshot(host=HA_HOST)}
        self.assertIn("docker_start", ids)
        self.assertNotIn("vm_start", ids)
        self.assertNotIn("vm_stop", ids)

    def test_cfg_to_agent_args_and_redaction_cover_registered_integrations(self) -> None:
        cfg = {
            "baud": 115200,
            "interval": 1.0,
            "timeout": 2.0,
            "serial_port": "/dev/ttyUSB0",
            "iface": "eth0",
            "disk_device": "/dev/nvme0n1",
            "disk_temp_device": "/dev/nvme0n1",
            "cpu_temp_sensor": "/tmp/cpu.temp",
            "docker_socket": "/var/run/docker.sock",
            "docker_polling_enabled": True,
            "docker_interval": 2.0,
            "virsh_binary": "virsh",
            "vm_polling_enabled": True,
            "vm_interval": 5.0,
            "unraid_api_enabled": False,
            "unraid_api_url": "http://127.0.0.1/graphql",
            "unraid_api_key": "secret",
            "unraid_api_interval": 5.0,
            "allow_host_cmds": False,
            "host_cmd_use_sudo": False,
            "shutdown_cmd": "",
            "restart_cmd": "",
            "webui_auth_enabled": False,
            "webui_password_hash": "",
            "webui_session_secret": "",
        }
        argv = cfg_to_agent_args(cfg)
        self.assertIn("--iface", argv)
        self.assertIn("eth0", argv)
        self.assertIn("--docker-socket", argv)
        self.assertIn("/var/run/docker.sock", argv)
        self.assertIn("--virsh-binary", argv)
        self.assertIn("virsh", argv)
        self.assertNotIn("--poll-profile", argv)
        fake_secret_field = ConfigFieldSpec("demo_secret", "str", "", secret=True, cli_flag="--demo-secret")
        with mock.patch("esp_host_bridge.integrations.registry.get_registered_secret_config_fields", return_value=(fake_secret_field,)):
            redacted = redact_agent_command_args(["python3", "-m", "esp_host_bridge", "agent", "--demo-secret", "secret"], mask=REDACTED_SECRET_TEXT)
        self.assertEqual(redacted[-1], REDACTED_SECRET_TEXT)

    def test_secret_preserve_and_redact_helpers_keep_masked_values(self) -> None:
        fake_secret_field = ConfigFieldSpec("demo_secret", "str", "", secret=True, cli_flag="--demo-secret")
        existing = {"webui_session_secret": "session-secret", "webui_password_hash": "password-hash", "demo_secret": "integration-secret"}
        candidate = {"webui_session_secret": "...", "webui_password_hash": "", "demo_secret": "xxx"}
        base_fields = tuple(get_registered_config_fields())
        with (
            mock.patch("esp_host_bridge.config.get_registered_secret_config_field_names", return_value=("demo_secret",)),
            mock.patch("esp_host_bridge.config.get_registered_config_fields", return_value=base_fields + (fake_secret_field,)),
        ):
            preserved = preserve_secret_fields(candidate, existing, include_builtin=True)
            redacted = redact_cfg(existing)
        self.assertEqual(preserved["webui_session_secret"], "session-secret")
        self.assertEqual(preserved["webui_password_hash"], "password-hash")
        self.assertEqual(preserved["demo_secret"], "integration-secret")
        self.assertEqual(redacted["webui_session_secret"], REDACTED_SECRET_TEXT)
        self.assertEqual(redacted["webui_password_hash"], REDACTED_SECRET_TEXT)
        self.assertEqual(redacted["demo_secret"], REDACTED_SECRET_TEXT)

    def test_runner_manager_refreshes_health_from_metric_frames(self) -> None:
        mgr = RunnerManager(self_script=Path("/tmp/fake.py"), python_bin="python3", package_module="esp_host_bridge")
        mgr._integration_health_cache = {
            "host": {"enabled": True, "available": True, "last_refresh_ts": 0.0, "last_success_ts": 0.0},
            "docker": {"enabled": True, "available": True, "last_refresh_ts": 0.0, "last_success_ts": 0.0},
            "vms": {"enabled": True, "available": True, "last_refresh_ts": 0.0, "last_success_ts": 0.0},
        }
        mgr._refresh_integration_health_from_metrics({"CPU": "7.1", "DOCKRUN": "1", "VMSRUN": "0"}, 123.45)
        self.assertEqual(mgr._integration_health_cache["host"]["last_metric_seen_ts"], 123.45)
        self.assertEqual(mgr._integration_health_cache["docker"]["last_metric_seen_ts"], 123.45)
        self.assertEqual(mgr._integration_health_cache["vms"]["last_metric_seen_ts"], 123.45)

    def test_runner_manager_start_blocks_when_serial_lock_is_held(self) -> None:
        mgr = RunnerManager(self_script=Path("/tmp/fake.py"), python_bin="python3", package_module="esp_host_bridge")
        cfg = {"serial_port": "/dev/cu.test"}
        with (
            mock.patch("esp_host_bridge.runtime.validate_cfg", return_value=(True, "")),
            mock.patch("esp_host_bridge.runtime.describe_agent_lock_conflict", return_value="Another esp-host-bridge agent is already using /dev/cu.test"),
            mock.patch("subprocess.Popen") as popen,
        ):
            ok, msg = mgr.start(cfg)
        self.assertFalse(ok)
        self.assertIn("already using", msg)
        popen.assert_not_called()

    def test_dispatch_integration_command_routes_to_matching_owner(self) -> None:
        calls: list[tuple[str, str]] = []

        def _docker_handler(cmd: str, ctx: CommandContext) -> bool:
            calls.append(("docker", cmd))
            return True

        def _vms_handler(cmd: str, ctx: CommandContext) -> bool:
            calls.append(("vms", cmd))
            return True

        fake_integrations = (
            IntegrationSpec(integration_id="docker", commands=(CommandSpec("docker_start", "docker", ("docker_start:",), match_kind="prefix"),), handle_command=_docker_handler),
            IntegrationSpec(integration_id="vms", commands=(CommandSpec("vm_start", "vms", ("vm_start:",), match_kind="prefix"),), handle_command=_vms_handler),
        )
        ctx = CommandContext(args=object(), state=object(), timeout=2.0, host=LINUX_HOST)
        with mock.patch.object(registry_mod, "_REGISTERED_INTEGRATIONS", fake_integrations):
            self.assertTrue(dispatch_integration_command("docker_start:nginx", ctx))
            self.assertTrue(dispatch_integration_command("vm_start:ubuntu", ctx))
            self.assertFalse(dispatch_integration_command("unknown:thing", ctx))
        self.assertEqual(calls, [("docker", "docker_start:nginx"), ("vms", "vm_start:ubuntu")])

    def test_integration_health_snapshot_prefers_polled_health_payloads(self) -> None:
        snapshot = integration_health_snapshot(
            {
                "host": {
                    "enabled": True,
                    "metrics": {"cpu_pct": 7.1},
                    "health": {
                        "integration_id": "host",
                        "enabled": True,
                        "available": True,
                        "source": "local_probes",
                        "last_refresh_ts": 10.0,
                        "last_success_ts": 10.0,
                        "last_error": None,
                        "last_error_ts": None,
                        "commands": ["host_shutdown", "host_restart"],
                        "api_ok": None,
                    },
                }
            }
        )
        self.assertEqual(snapshot["host"]["source"], "local_probes")
        self.assertEqual(snapshot["host"]["commands"], ["host_shutdown", "host_restart"])

    def test_host_power_defaults_follow_registered_host_commands(self) -> None:
        with mock.patch(
            "esp_host_bridge.runtime.detect_host_power_command_defaults",
            return_value={"os": "linux", "shutdown_cmd": "systemctl poweroff", "restart_cmd": "systemctl reboot", "host_cmd_use_sudo": False},
        ):
            defaults = build_host_power_command_defaults()
        by_id = {row["command_id"]: row for row in defaults["items"]}
        self.assertEqual(by_id["host_shutdown"]["default_command"], "systemctl poweroff")
        self.assertEqual(by_id["host_restart"]["default_command"], "systemctl reboot")
        self.assertFalse(defaults["host_cmd_use_sudo"])

    def test_unraid_host_power_defaults_use_unraid_commands_without_sudo(self) -> None:
        with (
            using_host(LINUX_HOST),
            using_host(UNRAID_HOST),
        ):
            defaults = detect_host_power_command_defaults()

        self.assertEqual(defaults["os"], "unraid")
        self.assertIn(defaults["shutdown_cmd"], {"/usr/local/sbin/powerdown", "/sbin/poweroff", "poweroff"})
        self.assertIn(defaults["restart_cmd"], {"/sbin/reboot", "reboot"})
        self.assertFalse(defaults["host_cmd_use_sudo"])

    def test_unraid_host_power_resolution_ignores_sudo_for_defaults(self) -> None:
        with (
            using_host(UNRAID_HOST),
        ):
            argv, err = resolve_host_command_argv("restart", use_sudo=True)

        self.assertIsNone(err)
        self.assertIsNotNone(argv)
        self.assertNotEqual(argv[0], "sudo")
        self.assertIn(argv[0], {"/sbin/reboot", "reboot"})

    def test_unraid_agent_args_override_stale_generic_power_commands(self) -> None:
        with using_host(UNRAID_HOST):
            argv = cfg_to_agent_args(
                {
                    "allow_host_cmds": True,
                    "host_cmd_use_sudo": True,
                    "shutdown_cmd": "systemctl poweroff",
                    "restart_cmd": "systemctl reboot",
                }
            )

        self.assertIn("--allow-host-cmds", argv)
        self.assertNotIn("--host-cmd-use-sudo", argv)
        self.assertNotIn("systemctl poweroff", argv)
        self.assertNotIn("systemctl reboot", argv)
        self.assertTrue(any(cmd in argv for cmd in ("/usr/local/sbin/powerdown", "/sbin/poweroff", "poweroff")))
        self.assertTrue(any(cmd in argv for cmd in ("/sbin/reboot", "reboot")))

    def test_homeassistant_agent_args_strip_local_power_commands(self) -> None:
        with using_host(HA_HOST):
            argv = cfg_to_agent_args(
                {
                    "allow_host_cmds": True,
                    "host_cmd_use_sudo": True,
                    "shutdown_cmd": "systemctl poweroff",
                    "restart_cmd": "systemctl reboot",
                }
            )

        self.assertIn("--allow-host-cmds", argv)
        self.assertNotIn("--host-cmd-use-sudo", argv)
        self.assertNotIn("--shutdown-cmd", argv)
        self.assertNotIn("--restart-cmd", argv)


if __name__ == "__main__":
    unittest.main()
