from __future__ import annotations

import types
import unittest
from unittest import mock

from esp_host_bridge import runtime as runtime_mod


class AgentLockTests(unittest.TestCase):
    def test_run_agent_exits_when_serial_lock_conflicts(self) -> None:
        args = types.SimpleNamespace(serial_port="/dev/cu.test")
        with mock.patch.object(runtime_mod, "acquire_agent_process_lock", side_effect=RuntimeError("lock conflict")):
            rc = runtime_mod.run_agent(args)
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
