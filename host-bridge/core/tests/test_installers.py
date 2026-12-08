from __future__ import annotations

from pathlib import Path
import subprocess
import re
import unittest


CORE_ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def test_installer_shell_syntax(self) -> None:
        for name in ("install-mac.sh", "install-ubuntu.sh"):
            result = subprocess.run(
                ["bash", "-n", str(CORE_ROOT / name)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_installers_no_longer_provision_esphome(self) -> None:
        for name in ("install-mac.sh", "install-ubuntu.sh"):
            source = (CORE_ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("esphome", source.lower())
            self.assertNotIn("ESP_HOST_BRIDGE_ENABLE_FIRMWARE", source)
            self.assertNotIn("FIRMWARE_SOURCE_ROOT", source)

    def test_home_assistant_addon_installs_the_same_esptool(self) -> None:
        pin = re.search(r'"(esptool[^"]*)"', (CORE_ROOT / "pyproject.toml").read_text()).group(1)
        dockerfile = (CORE_ROOT.parent / "home-assistant" / "esp_host_bridge" / "Dockerfile").read_text()
        self.assertIn(f'"{pin}"', dockerfile)

    def test_ubuntu_installer_provisions_usb_access(self) -> None:
        source = (CORE_ROOT / "install-ubuntu.sh").read_text(encoding="utf-8")
        version = re.search(r'(?m)^version = "([^"]+)"', (CORE_ROOT / "pyproject.toml").read_text()).group(1)
        self.assertIn(f'APP_VERSION="${{ESP_HOST_BRIDGE_VERSION:-{version}}}"', source)
        self.assertIn('ATTRS{idVendor}=="303a"', source)
        self.assertIn('ENV{ID_MM_DEVICE_IGNORE}="1"', source)


if __name__ == "__main__":
    unittest.main()
