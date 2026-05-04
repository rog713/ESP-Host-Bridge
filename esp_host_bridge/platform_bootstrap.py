from __future__ import annotations

import atexit
import platform
import threading

_BOOTSTRAP_LOCK = threading.Lock()
_BOOTSTRAP_APPLIED = False


def apply_platform_overrides() -> None:
    global _BOOTSTRAP_APPLIED
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAP_APPLIED:
            return
        if platform.system() == "Darwin":
            from . import mac

            atexit.register(mac._stop_macmon_reader)
            mac._apply_mac_overrides()
        _BOOTSTRAP_APPLIED = True


__all__ = ["apply_platform_overrides"]
