"""The Unraid plugin: its own launcher and page around the runtime from host-bridge/core.

Run from host-bridge/unraid: python3 -m unittest discover -s tests -q
(The runtime's own tests are core's; core/tests/test_packages.py checks the plugin ships core unchanged.)
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

UNRAID = Path(__file__).resolve().parents[1]
CORE = UNRAID.parent / "core"
sys.path.insert(0, str(CORE))

from esp_host_bridge.telemetry import hostinfo  # noqa: E402

PLUGIN = Path("pkgroot/usr/local/emhttp/plugins/esp-host-bridge")


@unittest.skipUnless(shutil.which("rsync"), "rsync is needed by the plugin build")
class StagedPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp())
        env = dict(os.environ, STAGE_ONLY_DIR=str(cls.tmp / "stage"))
        subprocess.run(
            ["bash", str(UNRAID / "unraid_plugin" / "build_unraid_plugin.sh")], check=True, capture_output=True, env=env
        )
        cls.root = cls.tmp / "stage" / PLUGIN

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_launcher_page_and_hooks_are_installed(self) -> None:
        for rel in ("scripts/run-webui.sh", "scripts/plugin-env.sh", "event/started", "event/stopped",
                    "event/starting_array", "event/stopped_array"):
            path = self.root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertTrue(path.stat().st_mode & stat.S_IXUSR, f"{rel} is not executable")
        self.assertTrue((self.root / "ESPHostBridge.page").is_file())
        self.assertTrue((self.root / "php" / "service.php").is_file())
        self.assertTrue((self.root / "app" / "esp_host_bridge" / "__main__.py").is_file())

    def test_version_comes_from_core(self) -> None:
        raw = (CORE / "pyproject.toml").read_text(encoding="utf-8")
        version = re.search(r'(?m)^version\s*=\s*"([^"\n]+)"\s*$', raw).group(1)
        self.assertEqual((self.root / "plugin.version").read_text(encoding="utf-8").strip(), version)

    def test_the_launcher_makes_the_runtime_an_unraid_host(self) -> None:
        # run-webui.sh is the one place the plugin says what it is; core's hostinfo turns that into everything else.
        text = (self.root / "scripts" / "run-webui.sh").read_text(encoding="utf-8")
        match = re.search(r'(?m)^export ESP_HOST_BRIDGE_PLATFORM_MODE="([^"]+)"$', text)
        self.assertIsNotNone(match)
        host = hostinfo.describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": match.group(1)}, "Linux")
        self.assertTrue(host.is_unraid)
        self.assertEqual(hostinfo.hb1_mode(host), "UNRAID")
        self.assertEqual(hostinfo.platform_label(host.platform), "Unraid")
        self.assertFalse(hostinfo.power_config_overrides(host)["host_cmd_use_sudo"])


if __name__ == "__main__":
    unittest.main()
