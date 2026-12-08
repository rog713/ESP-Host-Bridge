"""macOS pieces: the macmon streaming reader (CPU temperature on Apple silicon) and the Mac's default paths.

Nothing here replaces functions elsewhere any more; the macOS telemetry provider (telemetry/providers.py) uses the
reader, and config / metrics ask for the defaults when the host is a Mac.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

MACMON_INTERVAL_MS = 1000
# A reading older than this is not shown: macmon stopped or hangs, and its last temperature would be stale.
MACMON_MAX_AGE_S = 5.0


def macmon_binary(which: Callable[[str], Optional[str]] = shutil.which) -> Optional[str]:
    found = which("macmon")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/macmon", "/usr/local/bin/macmon"):
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def macmon_cpu_temp(row: Dict[str, Any]) -> Optional[float]:
    temp = row.get("temp")
    if not isinstance(temp, dict):
        return None
    try:
        value = float(temp.get("cpu_temp_avg"))
    except (TypeError, ValueError):
        return None
    return value if 0.0 < value <= 150.0 else None


class MacmonReader:
    """Runs "macmon pipe" for the life of the agent and keeps its newest CPU temperature.

    latest() never waits: it answers from the last line read, or None when there is none newer than MACMON_MAX_AGE_S.
    A macmon that exits is started again after 2 s.
    """

    def __init__(
        self,
        binary: str,
        *,
        popen: Callable[..., Any] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.binary = binary
        self.popen = popen
        self.clock = clock
        self._lock = threading.Lock()
        self._value: Optional[float] = None
        self._ts = 0.0
        self._stop = threading.Event()
        self._proc: Any = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="macmon-reader", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def latest(self) -> Optional[float]:
        with self._lock:
            if self._value is None or self.clock() - self._ts > MACMON_MAX_AGE_S:
                return None
            return self._value

    def feed(self, line: str) -> None:
        """Takes one line of macmon's output."""
        text = (line or "").strip()
        if not text.startswith("{"):
            return
        try:
            row = json.loads(text)
        except Exception:
            return
        if not isinstance(row, dict):
            return
        value = macmon_cpu_temp(row)
        if value is not None:
            with self._lock:
                self._value, self._ts = value, self.clock()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._proc = self.popen(
                    [self.binary, "pipe", "--samples", "0", "--interval", str(MACMON_INTERVAL_MS)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                )
                for line in self._proc.stdout:
                    if self._stop.is_set():
                        break
                    self.feed(line)
            except Exception:
                pass
            finally:
                proc, self._proc = self._proc, None
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
            self._stop.wait(2.0)


def default_docker_socket() -> str:
    home = str(Path.home())
    for candidate in (os.path.join(home, ".docker", "run", "docker.sock"), "/var/run/docker.sock"):
        if os.path.exists(candidate):
            return candidate
    return os.path.join(home, ".docker", "run", "docker.sock")


def default_virsh_binary() -> str:
    for candidate in ("/opt/homebrew/bin/virsh", "/usr/local/bin/virsh"):
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "virsh"


def mac_default_cfg_overrides() -> dict[str, Any]:
    return {"virsh_binary": default_virsh_binary(), "docker_socket": default_docker_socket()}


def main() -> int:
    from . import cli

    return cli.main()


__all__ = [
    "MACMON_MAX_AGE_S",
    "MacmonReader",
    "default_docker_socket",
    "default_virsh_binary",
    "mac_default_cfg_overrides",
    "macmon_binary",
    "macmon_cpu_temp",
]


if __name__ == "__main__":
    raise SystemExit(main())
