"""The status the Docker and VM integrations publish, read from the telemetry store (shared by both)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..telemetry import Telemetry, wall_ts
from ..telemetry.hostinfo import HostDescription
from ..telemetry.model import container_counts, vm_counts

_EMPTY_COUNTS = {
    "containers": {"running": 0, "stopped": 0, "unhealthy": 0},
    "vms": {"running": 0, "stopped": 0, "paused": 0, "other": 0},
}


def workload_status(
    telemetry: Optional[Telemetry],
    *,
    key: str,
    unraid_key: str,
    enabled: bool,
    host: HostDescription,
    counts_of: str,
) -> Dict[str, Any]:
    """{"enabled", "items", "counts", "api_ok", "health"} for one list. A failed or stale list is empty, with the
    reason in health; on Unraid the API's list is used while it answers, the local one otherwise."""
    rows: list[Any] = []
    sample = None
    available: Optional[bool] = None
    error: Optional[str] = None
    source = "not started"
    if enabled and telemetry is not None:
        if telemetry.unraid_ok is not None and telemetry.unraid_ok():
            sample = telemetry.store.fresh("unraid")
            rows = list((sample.value or {}).get(unraid_key) or []) if sample else []
            available, source = True, "unraid_graphql"
        else:
            detection = telemetry.detection(key)
            sample = telemetry.store.fresh(key)
            source = detection.source_id if detection else "none"
            if sample is not None and sample.error is None and isinstance(sample.value, list):
                rows, available = sample.value, True
            else:
                available = False
                if sample is not None and sample.error:
                    error = sample.error
                elif detection is not None and not detection.found:
                    error = detection.detail
                elif telemetry.store.sample(key) is not None:
                    error = "no fresh answer"
                else:
                    available = None  # not asked yet
    counts_fn = container_counts if counts_of == "containers" else vm_counts
    counts = counts_fn(rows) if rows else dict(_EMPTY_COUNTS[counts_of])
    stamp = wall_ts(sample, telemetry.clock) if (telemetry is not None and sample is not None) else None
    api_ok = available if host.is_homeassistant else None  # only the Supervisor's lists have an API to fail
    return {
        "enabled": enabled,
        "items": [row.as_item() for row in rows],
        "counts": counts,
        "api_ok": api_ok,
        "health": {
            "enabled": enabled,
            "available": available if enabled else None,
            "source": source,
            "last_refresh_ts": stamp,
            "last_success_ts": stamp if available else None,
            "last_error": error,
            "last_error_ts": None,
            "api_ok": api_ok,
        },
    }


__all__ = ["workload_status"]
