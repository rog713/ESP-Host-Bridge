from __future__ import annotations

import unittest
from unittest import mock

from esp_host_bridge import metrics as metrics_mod


class SourceChoiceDetectionTests(unittest.TestCase):
    def test_list_docker_socket_choices_prefers_existing_unix_sockets(self) -> None:
        fake_home = "/tmp/fake-home"
        desktop_sock = f"{fake_home}/.docker/run/docker.sock"
        orb_sock = f"{fake_home}/.orbstack/run/docker.sock"

        def fake_stat(path: str):
            if path in {desktop_sock, orb_sock}:
                class _Stat:
                    st_mode = 0o140777
                return _Stat()
            raise FileNotFoundError(path)

        with (
            mock.patch.dict(metrics_mod.os.environ, {"DOCKER_HOST": f"unix://{desktop_sock}"}, clear=False),
            mock.patch.object(metrics_mod.os.path, "expanduser", side_effect=lambda p: p.replace("~", fake_home, 1)),
            mock.patch.object(metrics_mod.os, "stat", side_effect=fake_stat),
        ):
            rows = metrics_mod.list_docker_socket_choices()

        self.assertEqual(rows, [desktop_sock, orb_sock])

    def test_list_virsh_binary_choices_returns_existing_executables(self) -> None:
        with (
            mock.patch.object(metrics_mod.shutil, "which", side_effect=lambda cmd: "/usr/bin/virsh" if cmd == "virsh" else None),
            mock.patch.object(metrics_mod.os.path, "exists", side_effect=lambda p: p == "/usr/bin/virsh"),
            mock.patch.object(metrics_mod.os, "access", return_value=True),
        ):
            rows = metrics_mod.list_virsh_binary_choices()

        self.assertEqual(rows, ["/usr/bin/virsh"])

    def test_list_virsh_uri_choices_returns_supported_qemu_uris(self) -> None:
        with (
            mock.patch.object(metrics_mod, "list_virsh_binary_choices", return_value=["/usr/bin/virsh"]),
            mock.patch.object(metrics_mod, "_run_command_capture") as run_capture,
        ):
            run_capture.side_effect = [
                mock.Mock(returncode=0, stdout="", stderr=""),
                mock.Mock(returncode=1, stdout="", stderr="failed"),
            ]
            rows = metrics_mod.list_virsh_uri_choices()

        self.assertEqual(rows, ["qemu:///system"])


if __name__ == "__main__":
    unittest.main()
