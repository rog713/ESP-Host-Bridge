"""The web UI starts the agent again when it exits by itself, with a growing pause, and not after a stop."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from esp_host_bridge import runtime as rt


class AgentRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = rt.RunnerManager(Path(__file__), sys.executable)
        self.starts: list[dict] = []
        self.timers: list[float] = []

    def _fake_start(self, cfg):
        self.starts.append(cfg)
        with self.runner._lock:
            self.runner._want_cfg = dict(cfg)
            self.runner._started_at = time.time()
        return True, "Started"

    def _exit(self, ran_s: float = 1.0) -> None:
        proc = mock.Mock()
        proc.wait.return_value = 1
        with self.runner._lock:
            self.runner._proc = proc
            self.runner._started_at = time.time() - ran_s
        self.runner._on_process_exit(proc)

    def test_exit_by_itself_is_restarted_with_growing_pauses(self) -> None:
        with mock.patch.object(self.runner, "_schedule_restart", side_effect=self.timers.append):
            self._fake_start({"serial_port": "x"})
            self._exit()
            self._exit()
            self._exit()
            self._exit(ran_s=rt.AGENT_RESTART_RESET_AFTER_S + 1)
        self.assertEqual(self.timers[:3], [rt.AGENT_RESTART_FIRST_S, rt.AGENT_RESTART_FIRST_S * 2, rt.AGENT_RESTART_FIRST_S * 4])
        self.assertEqual(self.timers[3], rt.AGENT_RESTART_FIRST_S)   # a long run starts the pause over

    def test_no_restart_after_a_stop(self) -> None:
        with mock.patch.object(self.runner, "_schedule_restart", side_effect=self.timers.append):
            self._fake_start({"serial_port": "x"})
            self.runner.stop()          # no process: still forgets the wish to run
            self._exit()
        self.assertEqual(self.timers, [])

    def test_auto_restart_starts_with_the_last_settings(self) -> None:
        self._fake_start({"serial_port": "x"})
        with mock.patch.object(self.runner, "start", side_effect=self._fake_start) as start:
            self.runner._auto_restart()
        start.assert_called_once_with({"serial_port": "x"})


if __name__ == "__main__":
    unittest.main()
