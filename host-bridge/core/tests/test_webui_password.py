"""The web page's password: set at the first visit, asked for on every new browser, changed (never removed) in
Setup; Home Assistant's own panel (Ingress, from its proxy only) is let through."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask.testing import FlaskClient

from esp_host_bridge.config import webui_default_cfg
from esp_host_bridge.telemetry.hostinfo import describe_host, using_host

HA_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")


class PasswordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = Path(self.tmp.name) / "config.json"
        seed = webui_default_cfg()
        seed["webui_session_secret"] = "test-session-secret"
        self.cfg_path.write_text(json.dumps(seed))
        env = mock.patch.dict(os.environ, {"WEBUI_CONFIG": str(self.cfg_path),
                                           "FIRMWARE_DATA_ROOT": os.path.join(self.tmp.name, "data")})
        env.start()
        self.addCleanup(env.stop)
        from esp_host_bridge.webui_app import create_app

        self.app = create_app(autostart_override=False)
        self.app.test_client_class = FlaskClient   # a plain browser, not the tests' signed-in one
        self.client = self.app.test_client()

    def cfg(self) -> dict:
        return json.loads(self.cfg_path.read_text())

    def test_first_visit_sets_a_password(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/set-password", resp.headers["Location"])
        self.assertEqual(self.client.get("/api/layout").status_code, 401)
        page = self.client.get("/set-password").get_data(as_text=True)
        self.assertIn("Set a password", page)
        short = self.client.post("/set-password", data={"password": "short", "password_again": "short"})
        self.assertIn("at least 8", short.get_data(as_text=True))
        differ = self.client.post("/set-password", data={"password": "longenough1", "password_again": "longenough2"})
        self.assertIn("not the same", differ.get_data(as_text=True))
        self.assertEqual(self.cfg().get("webui_password_hash", ""), "")
        done = self.client.post("/set-password", data={"password": "longenough1", "password_again": "longenough1"})
        self.assertEqual(done.status_code, 302)
        self.assertTrue(self.cfg()["webui_password_hash"])
        self.assertEqual(self.client.get("/api/layout").status_code, 200)   # signed in by setting it
        # Once set, the set-password page only leads to sign-in: nobody else can set it again.
        other = self.app.test_client()
        self.assertIn("/login", other.post("/set-password", data={"password": "attacker123", "password_again": "attacker123"}).headers["Location"])
        self.assertIn("/login", other.get("/").headers["Location"])
        self.assertEqual(other.get("/api/layout").status_code, 401)
        self.assertEqual(other.post("/login", data={"password": "wrong-one"}).status_code, 200)
        self.assertEqual(other.get("/api/layout").status_code, 401)
        other.post("/login", data={"password": "longenough1"})
        self.assertEqual(other.get("/api/layout").status_code, 200)

    def test_changing_the_password_signs_other_browsers_out(self) -> None:
        self.client.post("/set-password", data={"password": "longenough1", "password_again": "longenough1"})
        other = self.app.test_client()
        other.post("/login", data={"password": "longenough1"})
        self.assertEqual(other.get("/api/layout").status_code, 200)
        cfg = self.cfg()
        from werkzeug.security import generate_password_hash
        cfg["webui_password_hash"] = generate_password_hash("another-one")
        self.cfg_path.write_text(json.dumps(cfg))
        self.assertEqual(other.get("/api/layout").status_code, 401)

    def test_status_and_assets_need_no_password(self) -> None:
        self.assertEqual(self.client.get("/api/status").status_code, 200)
        self.assertEqual(self.client.get("/favicon.ico").status_code, 200)

    def test_ingress_only_from_home_assistants_proxy(self) -> None:
        headers = {"X-Ingress-Path": "/api/hassio_ingress/token"}
        with using_host(HA_HOST):
            self.assertEqual(self.client.get("/api/layout", headers=headers,
                                             environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code, 200)
            self.assertEqual(self.client.get("/api/layout", headers=headers,
                                             environ_overrides={"REMOTE_ADDR": "192.0.2.50"}).status_code, 401)
        # Not on Home Assistant, the header means nothing.
        self.assertEqual(self.client.get("/api/layout", headers=headers,
                                         environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code, 401)


class ResetPasswordTests(unittest.TestCase):
    def test_reset_clears_only_the_password(self) -> None:
        from esp_host_bridge import cli

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = webui_default_cfg()
            cfg.update({"webui_password_hash": "x" * 40, "serial_port": "/dev/ttyACM0"})
            path.write_text(json.dumps(cfg))
            self.assertEqual(cli.main(["esp-host-bridge", "reset-password", "--config", str(path)]), 0)
            after = json.loads(path.read_text())
            self.assertEqual(after["webui_password_hash"], "")
            self.assertEqual(after["serial_port"], "/dev/ttyACM0")


if __name__ == "__main__":
    unittest.main()
