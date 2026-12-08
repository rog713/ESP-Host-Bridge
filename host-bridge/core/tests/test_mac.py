"""macOS pieces: the macmon reader never waits and forgets a stale reading; the Mac's default paths."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from esp_host_bridge import mac, webui_app

import webui_testing  # noqa: F401  (a signed-in browser for the web page)


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class MacmonReaderTests(unittest.TestCase):
    def test_reading_is_kept_until_it_goes_stale(self) -> None:
        clock = FakeClock()
        reader = mac.MacmonReader("/opt/homebrew/bin/macmon", clock=clock)
        self.assertIsNone(reader.latest())
        reader.feed('{"temp": {"cpu_temp_avg": 47.25, "gpu_temp_avg": 40.0}}')
        self.assertEqual(reader.latest(), 47.25)
        clock.t += mac.MACMON_MAX_AGE_S + 0.1
        # A macmon that died must not leave its last temperature on the display forever.
        self.assertIsNone(reader.latest())

    def test_bad_lines_and_impossible_values_are_ignored(self) -> None:
        reader = mac.MacmonReader("macmon", clock=FakeClock())
        for line in ("", "not json", "{broken", '{"temp": {"cpu_temp_avg": 0}}', '{"temp": {"cpu_temp_avg": 400}}', "[1]"):
            reader.feed(line)
        self.assertIsNone(reader.latest())

    def test_default_docker_socket_prefers_docker_desktop(self) -> None:
        fake_home = Path("/tmp/fake-home")
        desktop_sock = fake_home / ".docker" / "run" / "docker.sock"
        with (
            mock.patch.object(mac.Path, "home", return_value=fake_home),
            mock.patch.object(mac.os.path, "exists", side_effect=lambda p: p == str(desktop_sock)),
        ):
            self.assertEqual(mac.default_docker_socket(), str(desktop_sock))

    def test_create_app_uses_package_module_for_agent_handoff(self) -> None:
        captured: dict[str, object] = {}

        class FakeRunnerManager:
            def __init__(self, self_script: Path, python_bin: str, package_module: str | None = None) -> None:
                captured["self_script"] = self_script
                captured["package_module"] = package_module

            def stop_noexcept(self) -> None:
                return None

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            with (
                mock.patch.object(webui_app, "RunnerManager", FakeRunnerManager),
                mock.patch.object(webui_app, "default_webui_config_path", return_value=cfg_path),
                mock.patch.object(webui_app, "load_cfg", return_value={"webui_session_secret": "test-secret"}),
                mock.patch.object(webui_app, "ensure_webui_session_secret", side_effect=lambda cfg: (cfg, False)),
                mock.patch.object(webui_app, "atomic_write_json"),
            ):
                self.assertIsNotNone(webui_app.create_app(autostart_override=False))
        self.assertEqual(captured["self_script"], Path(webui_app.__file__).resolve())
        self.assertEqual(captured["package_module"], "esp_host_bridge")


if __name__ == "__main__":
    unittest.main()
