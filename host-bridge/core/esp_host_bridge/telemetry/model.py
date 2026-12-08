"""What sources produce: samples, detection results, and one model for containers and VMs.

Containers and VMs come from five places (Docker Engine, Unraid GraphQL, Home Assistant add-ons and integrations,
virsh). Each is mapped once, here, to a fixed set of states; the counts, the version 1 compact text, the version 2
lists and the web page all read that state, so a paused container is "not running" everywhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional


@dataclass(frozen=True)
class Sample:
    value: Any  # the reading, or None when it could not be read
    ts: float  # time.monotonic() when it was taken
    source_id: str  # which source took it, e.g. "procfs:/proc/stat"
    error: Optional[str] = None  # why value is None, when it failed


@dataclass(frozen=True)
class Detection:
    """What a source found when the provider looked: found or not, and in plain words why."""

    key: str  # the reading it feeds, e.g. "cpu_temp"
    source_id: str
    found: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "source": self.source_id, "found": self.found, "detail": self.detail}


# ---- containers -------------------------------------------------------------------------------------------------

CONTAINER_STATES = ("running", "paused", "restarting", "created", "exited", "dead", "other")


@dataclass(frozen=True)
class Container:
    id: str
    name: str  # full name, no leading "/"
    state: str  # one of CONTAINER_STATES
    status: str  # the source's own words ("Up 3 days (healthy)", "running issue")
    health: str = ""  # healthy, unhealthy, starting or empty

    @property
    def running(self) -> bool:
        return self.state == "running"

    def as_item(self) -> dict[str, Any]:
        """The dict the integrations publish (and the web page and frame builders read)."""
        return {
            "id": self.id,
            "name": self.name,
            "state": self.state,
            "status": self.status,
            "health": self.health,
            "running": self.running,
        }


def _container_state(text: Any) -> str:
    raw = str(text or "").strip().lower()
    if raw in CONTAINER_STATES:
        return raw
    if raw in ("up", "started"):
        return "running"
    if raw in ("stopped", "exit"):
        return "exited"
    if raw == "removing":
        return "dead"
    return "other"


def _health_of(status: str) -> str:
    match = re.search(r"\((healthy|unhealthy|health: starting)\)", status.lower())
    if not match:
        return ""
    return "starting" if "starting" in match.group(1) else match.group(1)


def container_from_engine(row: Mapping[str, Any]) -> Optional[Container]:
    """A row of Docker Engine's GET /containers/json."""
    names = row.get("Names")
    raw_name = names[0] if isinstance(names, list) and names else row.get("Name") or row.get("name") or ""
    name = str(raw_name or "").strip().lstrip("/")
    if not name:
        return None
    status = str(row.get("Status") or "").strip()
    state = _container_state(row.get("State"))
    return Container(str(row.get("Id") or row.get("id") or ""), name, state, status, _health_of(status))


def container_from_unraid(row: Mapping[str, Any]) -> Optional[Container]:
    """A container of Unraid's GraphQL docker { containers { id names state status } } (state RUNNING, EXITED...)."""
    names = row.get("names")
    raw_name = names[0] if isinstance(names, list) and names else row.get("name") or ""
    name = str(raw_name or "").strip().lstrip("/")
    if not name:
        return None
    status = str(row.get("status") or "").strip()
    return Container(str(row.get("id") or ""), name, _container_state(row.get("state")), status, _health_of(status))


def container_from_addon(row: Mapping[str, Any], self_slug: str = "") -> Optional[Container]:
    """A Home Assistant add-on from the Supervisor's /addons, shown as a container."""
    slug = str(row.get("slug") or "").strip()
    if slug and slug == self_slug:
        return None
    name = str(row.get("name") or slug or "").strip()
    if not name:
        return None
    running = str(row.get("state") or "").strip().lower() == "started"
    status = "running" if running else "stopped"
    if bool(row.get("update_available")) or not bool(row.get("available", True)):
        status = f"{status} issue"
    return Container(slug, name, "running" if running else "exited", status)


def item_running(item: Mapping[str, Any]) -> bool:
    """Whether a published container item is running: its own flag, else its state words (older item shapes)."""
    flag = item.get("running")
    if isinstance(flag, bool):
        return flag
    state = _container_state(item.get("State") or item.get("state"))
    if state == "other":
        status = str(item.get("Status") or item.get("status") or "").strip().lower()
        return status.startswith(("up", "running"))
    return state == "running"


def container_counts(rows: Iterable[Container]) -> dict[str, int]:
    counts = {"running": 0, "stopped": 0, "unhealthy": 0}
    for row in rows:
        counts["running" if row.running else "stopped"] += 1
        if row.health == "unhealthy":
            counts["unhealthy"] += 1
    return counts


# ---- virtual machines ------------------------------------------------------------------------------------------

# The version 2 contract's VM states; version 1 shows shutoff and crashed as "stopped".
VM_STATES = ("running", "paused", "shutoff", "crashed", "other")
VM_STATE_LABELS = {"running": "Running", "paused": "Paused", "shutoff": "Shut off", "crashed": "Crashed"}
_VM_V1_STATE = {"running": "running", "paused": "paused", "shutoff": "stopped", "crashed": "stopped"}


@dataclass(frozen=True)
class VirtualMachine:
    id: str
    name: str
    state: str  # one of VM_STATES
    vcpus: Optional[int] = None
    mem_mib: Optional[int] = None
    label: str = ""  # shown beside the state ("Running", "12 entities")

    def as_item(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "state": self.state,
            "state_label": self.label or VM_STATE_LABELS.get(self.state, self.state.title()),
            "vcpus": self.vcpus or 0,
            "max_mem_mib": self.mem_mib or 0,
        }


def vm_state(text: Any) -> str:
    """libvirt's or Unraid's state words to VM_STATES. "in shutdown" is a guest still running while it stops."""
    raw = str(text or "").strip().lower().replace("_", " ")
    if raw in VM_STATES:
        return raw
    if "crash" in raw:
        return "crashed"
    if not raw or "shut off" in raw or "shutoff" in raw:
        return "shutoff"
    if any(token in raw for token in ("paused", "pmsuspended", "suspended", "blocked")):
        return "paused"
    if any(token in raw for token in ("running", "idle", "shutdown", "no state", "nostate")):
        return "running"
    return "other"


def vm_v1_state(state: str) -> tuple[str, str]:
    """The version 1 state key and label (running, paused, stopped, other)."""
    key = _VM_V1_STATE.get(state, "other")
    return key, {"running": "Running", "paused": "Paused", "stopped": "Stopped"}.get(key, state.title() or "Other")


def vm_counts(rows: Iterable[VirtualMachine]) -> dict[str, int]:
    counts = {"running": 0, "stopped": 0, "paused": 0, "other": 0}
    for row in rows:
        counts[vm_v1_state(row.state)[0]] += 1
    return counts


def vm_from_unraid(row: Mapping[str, Any]) -> Optional[VirtualMachine]:
    """A domain of Unraid's GraphQL vms { domain { id name state uuid } } (state RUNNING, SHUTOFF, PAUSED...)."""
    name = str(row.get("name") or "").strip()
    if not name:
        return None
    state = vm_state(row.get("state"))
    return VirtualMachine(str(row.get("uuid") or row.get("id") or ""), name, state, label=VM_STATE_LABELS.get(state, ""))


def vm_from_ha_integration(platform_slug: str, label: str, entity_count: int) -> VirtualMachine:
    """A Home Assistant integration, shown in the VM list as running with its entity count."""
    text = f"{entity_count} entity" if entity_count == 1 else f"{entity_count} entities"
    return VirtualMachine(platform_slug, label, "running", label=text)


__all__ = [
    "CONTAINER_STATES",
    "VM_STATES",
    "Container",
    "Detection",
    "Sample",
    "VirtualMachine",
    "container_counts",
    "container_from_addon",
    "container_from_engine",
    "container_from_unraid",
    "item_running",
    "vm_counts",
    "vm_from_ha_integration",
    "vm_from_unraid",
    "vm_state",
    "vm_v1_state",
]
