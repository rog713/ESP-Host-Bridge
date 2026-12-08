"""The Unraid plugin and the Home Assistant add-on are built from this package (host-bridge/core), never from copies.

Each package keeps only its own launcher and packaging files. These tests build each package's runtime the way its
build script does and fail when what it would ship differs from core, and they fail when a stale copy sits in either
package's folder (a generated add-on app/ left behind from an older core, or a copy put back under unraid/).
"""

from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
PACKAGES = CORE.parent
RUNTIME = CORE / "esp_host_bridge"
ADDON = PACKAGES / "home-assistant" / "esp_host_bridge"
UNRAID = PACKAGES / "unraid"
IGNORED = {"__pycache__", "config.json", ".DS_Store"}


def runtime_differences(copy: Path, source: Path = RUNTIME) -> list[str]:
    """Paths (relative) that are missing, extra or different in copy compared with source."""
    out: list[str] = []

    def walk(cmp: filecmp.dircmp, prefix: str) -> None:
        out.extend(f"{prefix}{name} (missing)" for name in cmp.left_only if name not in IGNORED)
        out.extend(f"{prefix}{name} (extra)" for name in cmp.right_only if name not in IGNORED)
        out.extend(f"{prefix}{name} (differs)" for name in cmp.diff_files if name not in IGNORED)
        out.extend(f"{prefix}{name} (unreadable)" for name in cmp.funny_files if name not in IGNORED)
        for name, sub in cmp.subdirs.items():
            if name not in IGNORED:
                walk(sub, f"{prefix}{name}/")

    walk(filecmp.dircmp(source, copy, ignore=list(IGNORED)), "")
    # dircmp compares by size and time first; compare the bytes so an edit of the same size is caught too.
    for path in source.rglob("*"):
        if path.is_file() and not (IGNORED & set(path.relative_to(source).parts)):
            other = copy / path.relative_to(source)
            if other.is_file() and other.read_bytes() != path.read_bytes():
                rel = str(path.relative_to(source))
                if f"{rel} (differs)" not in out:
                    out.append(f"{rel} (differs)")
    return sorted(out)


class PackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @unittest.skipUnless(shutil.which("rsync"), "rsync is needed by the package builds")
    def test_home_assistant_addon_ships_core(self) -> None:
        out = self.tmp / "app"
        subprocess.run(["sh", str(ADDON / "build_app.sh"), str(out)], check=True, capture_output=True)
        self.assertEqual(runtime_differences(out / "esp_host_bridge"), [])
        self.assertEqual((out / "pyproject.toml").read_bytes(), (CORE / "pyproject.toml").read_bytes())

    @unittest.skipUnless(shutil.which("rsync"), "rsync is needed by the package builds")
    def test_unraid_plugin_ships_core(self) -> None:
        env = dict(os.environ, STAGE_ONLY_DIR=str(self.tmp / "stage"))
        subprocess.run(
            ["bash", str(UNRAID / "unraid_plugin" / "build_unraid_plugin.sh")], check=True, capture_output=True, env=env
        )
        app = self.tmp / "stage" / "pkgroot" / "usr" / "local" / "emhttp" / "plugins" / "esp-host-bridge" / "app"
        self.assertEqual(runtime_differences(app / "esp_host_bridge"), [])

    def test_a_generated_addon_app_left_in_the_tree_matches_core(self) -> None:
        # app/ is git-ignored; if build_app.sh ran against an older core, building the add-on now would ship that.
        app = ADDON / "app" / "esp_host_bridge"
        if not app.exists():
            self.skipTest("no generated add-on app/ in this checkout")
        self.assertEqual(runtime_differences(app), [], "stale add-on app/: rerun host-bridge/home-assistant/esp_host_bridge/build_app.sh")

    def test_packages_keep_only_their_own_files(self) -> None:
        self.assertFalse((UNRAID / "esp_host_bridge").exists(), "unraid/ must not hold a copy of the runtime")
        self.assertFalse((UNRAID / "pyproject.toml").exists(), "the Unraid build reads core's pyproject.toml")
        stray = sorted(
            str(path.relative_to(PACKAGES))
            for package in (UNRAID, ADDON)
            for path in package.rglob("*.py")
            if "app" not in path.relative_to(package).parts[:1]
            and "build" not in path.relative_to(package).parts
            and path.parent.name != "tests"
            and path.name != "start_addon.py"
        )
        self.assertEqual(stray, [], "Python files outside core other than a package's launcher")

    def test_the_copy_check_catches_a_difference(self) -> None:
        copy = self.tmp / "copy"
        shutil.copytree(RUNTIME, copy, ignore=shutil.ignore_patterns(*IGNORED))
        self.assertEqual(runtime_differences(copy), [])
        target = copy / "telemetry" / "hostinfo.py"
        data = bytearray(target.read_bytes())
        data[-2] = ord("#") if data[-2] != ord("#") else ord(" ")  # same size, different bytes
        target.write_bytes(bytes(data))
        (copy / "platform_bootstrap.py").write_text("# stale\n", encoding="utf-8")
        (copy / "hb1_v2.py").unlink()
        self.assertEqual(
            runtime_differences(copy),
            ["hb1_v2.py (missing)", "platform_bootstrap.py (extra)", "telemetry/hostinfo.py (differs)"],
        )


if __name__ == "__main__":
    unittest.main()
