"""How Host Bridge reads the host: sources chosen per platform, each sampled on its own thread into one store.

The integrations (integrations/host.py, docker.py, vms.py, unraid.py) read the store; they never poll themselves.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from .core import LatestValues, RateTracker, Source, Telemetry, ViewState, run_command
from .hostinfo import HostDescription, current_host, describe_host
from .model import Container, Detection, Sample, VirtualMachine


def telemetry_of(state: Any) -> Optional[Telemetry]:
    """The running telemetry the agent attached to its RuntimeState, or None (then every reading is unknown)."""
    value = getattr(state, "telemetry", None)
    return value if isinstance(value, Telemetry) else None


def wall_ts(sample: Optional[Sample], clock: Any = time.monotonic) -> Optional[float]:
    """A sample's time as wall-clock seconds, for the web page's "last refresh" fields."""
    if sample is None:
        return None
    return time.time() - max(0.0, clock() - sample.ts)


__all__ = [
    "Container",
    "Detection",
    "HostDescription",
    "LatestValues",
    "RateTracker",
    "Sample",
    "Source",
    "Telemetry",
    "ViewState",
    "VirtualMachine",
    "current_host",
    "describe_host",
    "run_command",
    "telemetry_of",
    "wall_ts",
]
