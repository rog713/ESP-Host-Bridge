from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from esp_host_bridge.config import webui_default_cfg
from esp_host_bridge.webui_app import create_app
from esp_host_bridge.telemetry.hostinfo import describe_host, using_host

import webui_testing  # noqa: F401  (a signed-in browser for the web page)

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


class HomeAssistantIngressTests(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cfg_path = os.path.join(self._tmpdir.name, "config.json")
        seed_cfg = webui_default_cfg()
        seed_cfg["webui_session_secret"] = "test-session-secret"
        with open(self._cfg_path, "w", encoding="utf-8") as fh:
            json.dump(seed_cfg, fh)
        self._firmware_data_root = os.path.join(self._tmpdir.name, "data")
        self._env_patch = patch.dict(
            os.environ,
            {
                "WEBUI_CONFIG": self._cfg_path,
                "FIRMWARE_DATA_ROOT": self._firmware_data_root,
            },
            clear=False,
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmpdir.cleanup()
        super().tearDown()

    def test_host_mode_renders_v3_setup_sections_without_removed_media_sections(self) -> None:
        app = create_app(autostart_override=False)
        text = app.test_client().get("/").get_data(as_text=True)

        self.assertIn('id="dockerSocketSelect"', text)
        self.assertIn('id="virshBinarySelect"', text)
        self.assertIn('id="virshUriSelect"', text)
        self.assertNotIn('name="unraid_api_url"', text)
        self.assertNotIn('data-setup-panel="sabnzbd"', text)
        self.assertNotIn('name="sab_url"', text)
        self.assertNotIn('data-setup-panel="pihole"', text)
        self.assertNotIn('name="pihole_url"', text)
        self.assertNotIn('name="plex_url"', text)
        self.assertNotIn('name="jellyfin_url"', text)
        self.assertNotIn("Home Assistant mode", text)
        self.assertNotIn('data-setup-nav="firmware"', text)
        self.assertIn('id="viewFirmwareBtn"', text)
        self.assertIn('id="firmwareView"', text)
        # The ESPHome builder is gone (step 7): the firmware manager and the display's controls are in its place.
        self.assertNotIn('firmwareEsphomeVersion', text)
        self.assertNotIn('buildFirmwareBtn', text)
        self.assertNotIn('API Encryption Key', text)
        for element in ("fwInstallBtn", "fwReleaseFile", "fwCoreBtn", "fwRecoverBtn", "fwSettingsSaveBtn",
                        "fwWifiSaveBtn", "fwWakeBtn", "fwSetBRIGHT", "fwSetSSAVER", "fwSetSLEEP"):
            self.assertIn(f'id="{element}"', text)
        self.assertIn('id="fwSetBRIGHT" data-setting="BRIGHT" type="range" min="10" max="255"', text)
        self.assertIn('<option value="300">5 minutes</option>', text)
        self.assertNotIn("PARTICLES", text)

    def test_webui_password_field_is_masked(self) -> None:
        cfg = webui_default_cfg()
        cfg.update(
            {
                "webui_auth_enabled": False,
                "webui_password_hash": "password-hash",
                "webui_session_secret": "test-session-secret",
            }
        )
        with patch("esp_host_bridge.webui_app.load_cfg", return_value=cfg):
            client = webui_testing.sign_in(create_app(autostart_override=False).test_client(), "password-hash")
            text = client.get("/").get_data(as_text=True)

        self.assertIn("Leave blank to keep the current password.", text)
        self.assertIn('data-secret-toggle="webui_password"', text)
        self.assertNotIn("password-hash", text)

    def test_config_secret_endpoint_rejects_unknown_or_nonsecret_fields(self) -> None:
        client = create_app(autostart_override=False).test_client()
        self.assertEqual(client.get("/api/config-secret/serial_port").status_code, 404)
        self.assertEqual(client.get("/api/config-secret/unknown_secret").status_code, 404)

    def test_homeassistant_mode_hides_local_discovery_controls(self) -> None:
        with using_host(HA_HOST):
            text = create_app(autostart_override=False).test_client().get("/").get_data(as_text=True)

        self.assertNotIn('id="dockerSocketSelect"', text)
        self.assertNotIn('id="virshBinarySelect"', text)
        self.assertNotIn('id="virshUriSelect"', text)
        self.assertNotIn('name="sab_url"', text)
        self.assertNotIn('name="pihole_url"', text)
        self.assertNotIn('data-setup-nav="firmware"', text)
        # The Firmware tab works over the add-on's USB link like anywhere else.
        self.assertIn('id="viewFirmwareBtn"', text)
        self.assertIn('id="firmwareView"', text)

    def test_homeassistant_power_checkbox_renders_saved_state(self) -> None:
        cfg = webui_default_cfg()
        cfg.update({"allow_host_cmds": True, "webui_session_secret": "test-session-secret",
                    "webui_password_hash": "password-hash"})
        with (
            patch("esp_host_bridge.webui_app.load_cfg", return_value=cfg),
            using_host(HA_HOST),
        ):
            client = webui_testing.sign_in(create_app(autostart_override=False).test_client(), "password-hash")
            text = client.get("/").get_data(as_text=True)

        self.assertIn('name="allow_host_cmds" type="checkbox" checked', text)
        self.assertNotIn("{'checked' if cfg.get('allow_host_cmds') else ''}", text)

    def test_index_routes_use_ingress_prefix(self) -> None:
        app = create_app(autostart_override=False)
        resp = app.test_client().get("/", environ_overrides={"SCRIPT_NAME": "/api/hassio_ingress/testtoken"})
        text = resp.get_data(as_text=True)

        self.assertIn('href="/api/hassio_ingress/testtoken/static/host/host_ui.css?v=', text)
        self.assertIn('src="/api/hassio_ingress/testtoken/static/host/host_ui.js?v=', text)
        self.assertIn('action="/api/hassio_ingress/testtoken/save"', text)
        self.assertIn('action="/api/hassio_ingress/testtoken/start"', text)
        self.assertIn('"status": "/api/hassio_ingress/testtoken/api/status"', text)
        self.assertIn('"logs": "/api/hassio_ingress/testtoken/api/logs"', text)

    def test_index_routes_use_ingress_header_prefix(self) -> None:
        app = create_app(autostart_override=False)
        resp = app.test_client().get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/testtoken"})
        text = resp.get_data(as_text=True)

        self.assertIn('href="/api/hassio_ingress/testtoken/static/host/host_ui.css?v=', text)
        self.assertIn('src="/api/hassio_ingress/testtoken/static/host/host_ui.js?v=', text)
        self.assertIn('action="/api/hassio_ingress/testtoken/save"', text)
        self.assertIn('"status": "/api/hassio_ingress/testtoken/api/status"', text)

    def test_homeassistant_mode_inlines_assets(self) -> None:
        with using_host(HA_HOST):
            text = create_app(autostart_override=False).test_client().get("/", headers={"X-Ingress-Path": "/4df2a2d2_esp_host_bridge"}).get_data(as_text=True)

        self.assertIn("<style>", text)
        self.assertIn("<script>", text)
        self.assertIn("window.__HOST_METRICS_BOOT__", text)
        self.assertNotIn('host_ui.css?v=', text)
        self.assertNotIn('host_ui.js?v=', text)


if __name__ == "__main__":
    unittest.main()
