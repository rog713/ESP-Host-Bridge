"""The web page's hardware choices (interfaces, disks, sensors, Docker sockets, virsh) and the Home Assistant
clients the telemetry provider uses. Reading the host itself lives in telemetry/."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
from typing import Any, Dict, Optional

from .runtime import (
    HOME_ASSISTANT_SELF_SLUG,
    SUPERVISOR_TOKEN,
    SUPERVISOR_WS_URL,
    _humanize_home_assistant_slug,
    _supervisor_request_json,
    psutil,
    safe_float,
)
from .telemetry import hostinfo
from .telemetry.local import psutil_temp_sensors, read_net_dev, thermal_zones
from .telemetry.model import container_from_addon
from .telemetry.workloads import UnixHTTPConnection  # noqa: F401  (kept importable for older callers)


def humanize_home_assistant_slug(slug: str) -> str:
    return _humanize_home_assistant_slug(slug)


def home_assistant_self_slug() -> str:
    return HOME_ASSISTANT_SELF_SLUG


def get_home_assistant_addon_rows(timeout: float) -> list[dict[str, Any]]:
    """The Supervisor's /addons rows as it sends them."""
    payload = _supervisor_request_json("/addons", timeout=timeout)
    rows = payload.get("addons") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise RuntimeError("Supervisor /addons answered without a list")
    return [row for row in rows if isinstance(row, dict)]


def get_home_assistant_addons(timeout: float) -> list[dict[str, Any]]:
    """Add-ons as name/slug/state rows (the add-on commands look their target up here)."""
    out = []
    for row in get_home_assistant_addon_rows(timeout):
        container = container_from_addon(row, HOME_ASSISTANT_SELF_SLUG)
        if container is not None:
            out.append(dict(container.as_item(), slug=container.id))
    return out


async def _fetch_home_assistant_entity_counts(timeout: float) -> Dict[str, int]:
    try:
        import websockets  # type: ignore
    except Exception as e:
        raise RuntimeError("websockets package is unavailable") from e

    async with websockets.connect(SUPERVISOR_WS_URL, open_timeout=timeout, close_timeout=timeout, max_size=8 * 1024 * 1024) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if not isinstance(hello, dict) or hello.get("type") != "auth_required":
            raise RuntimeError("unexpected Home Assistant websocket greeting")
        await ws.send(json.dumps({"type": "auth", "access_token": SUPERVISOR_TOKEN}))
        auth = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if not isinstance(auth, dict) or auth.get("type") != "auth_ok":
            raise RuntimeError("Home Assistant websocket auth failed")
        await ws.send(json.dumps({"id": 1, "type": "config/entity_registry/list_for_display"}))
        result = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if not isinstance(result, dict) or not result.get("success"):
            raise RuntimeError("entity registry query failed")
        payload = result.get("result")
        entities = payload.get("entities") if isinstance(payload, dict) else None
        counts: Dict[str, int] = {}
        for row in entities if isinstance(entities, list) else []:
            if isinstance(row, dict):
                slug = str(row.get("pl") or "").strip().lower()
                if slug:
                    counts[slug] = counts.get(slug, 0) + 1
        return counts


def get_home_assistant_integration_counts(timeout: float) -> Dict[str, int]:
    """Entities per integration platform from Home Assistant's entity registry."""
    if not SUPERVISOR_TOKEN:
        raise RuntimeError("SUPERVISOR_TOKEN is not available")
    return asyncio.run(_fetch_home_assistant_entity_counts(timeout))


def normalize_docker_data(v: Any) -> list[dict[str, Any]]:
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        for key in ("containers", "docker", "items"):
            candidate = v.get(key)
            if isinstance(candidate, list):
                return candidate
    return []

def _path_is_unix_socket(path: Optional[str]) -> bool:
    candidate = str(path or "").strip()
    if not candidate:
        return False
    try:
        return stat.S_ISSOCK(os.stat(candidate).st_mode)
    except Exception:
        return False


def list_docker_socket_choices() -> list[str]:
    choices: list[str] = []
    seen: set[str] = set()

    def _add(v: Optional[str]) -> None:
        raw = str(v or "").strip()
        if not raw:
            return
        expanded = os.path.expanduser(raw)
        if expanded in seen or not _path_is_unix_socket(expanded):
            return
        seen.add(expanded)
        choices.append(expanded)

    docker_host = str(os.environ.get("DOCKER_HOST") or "").strip()
    if docker_host.startswith("unix://"):
        _add(docker_host[7:])

    home = os.path.expanduser("~")
    for candidate in (
        os.path.join(home, ".docker", "run", "docker.sock"),
        os.path.join(home, ".orbstack", "run", "docker.sock"),
        os.path.join(home, ".colima", "default", "docker.sock"),
        os.path.join(home, ".rd", "docker.sock"),
        "/var/run/docker.sock",
        "/run/docker.sock",
    ):
        _add(candidate)

    return choices

def _run_command_capture(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=max(1.0, float(timeout)),
        check=False,
    )

def _virsh_cmd(virsh_binary: str, virsh_uri: Optional[str], *parts: str) -> list[str]:
    argv = [virsh_binary or "virsh"]
    if virsh_uri:
        argv.extend(["-c", virsh_uri])
    argv.extend(parts)
    return argv

def _virsh_uri_candidates(virsh_uri: Optional[str]) -> list[Optional[str]]:
    if virsh_uri:
        return [virsh_uri]
    out: list[Optional[str]] = []
    seen: set[str] = set()
    for candidate in (None, "qemu:///system", "qemu:///session"):
        key = candidate or ""
        if key in seen:
            continue
        seen.add(key)
        out.append(candidate)
    return out


def list_virsh_binary_choices() -> list[str]:
    choices: list[str] = []
    seen: set[str] = set()

    def _add(v: Optional[str]) -> None:
        candidate = str(v or "").strip()
        if not candidate:
            return
        resolved = candidate
        if os.path.sep not in candidate:
            resolved = shutil.which(candidate) or candidate
        if resolved in seen:
            return
        if os.path.sep in resolved and not (os.path.exists(resolved) and os.access(resolved, os.X_OK)):
            return
        if os.path.sep not in resolved and shutil.which(resolved) is None:
            return
        seen.add(resolved)
        choices.append(resolved)

    for candidate in (
        shutil.which("virsh"),
        "/opt/homebrew/bin/virsh",
        "/usr/local/bin/virsh",
        "/usr/bin/virsh",
        "virsh",
    ):
        _add(candidate)

    return choices


def list_virsh_uri_choices(timeout: float = 1.5) -> list[str]:
    binaries = list_virsh_binary_choices()
    if not binaries:
        return []

    choices: list[str] = []
    seen: set[str] = set()
    for candidate_uri in ("qemu:///system", "qemu:///session"):
        for virsh_binary in binaries:
            try:
                probe = _run_command_capture(_virsh_cmd(virsh_binary, candidate_uri, "list", "--all", "--name"), timeout)
            except Exception:
                continue
            if probe.returncode == 0:
                if candidate_uri not in seen:
                    seen.add(candidate_uri)
                    choices.append(candidate_uri)
                break
    return choices

def list_network_interface_choices() -> list[str]:
    names = list(read_net_dev())
    if not names and psutil:
        try:
            names = [str(k) for k in psutil.net_io_counters(pernic=True).keys()]
        except Exception:
            names = []
    return sorted(set(names), key=lambda x: (x.lower() in {"lo", "loopback", "lo0"}, x.lower()))


def _mac_disk_choices() -> list[str]:
    try:
        p = subprocess.run(["diskutil", "list"], capture_output=True, text=True, timeout=3, check=False)
    except Exception:
        return []
    return [m.group(1) for m in (re.search(r"(/dev/disk\d+)\b", line) for line in (p.stdout or "").splitlines()) if m]


def list_disk_device_choices() -> list[str]:
    choices: list[str] = []
    seen: set[str] = set()

    def _add(v: Optional[str]) -> None:
        x = str(v or "").strip()
        if x and x not in seen:
            seen.add(x)
            choices.append(x)

    if psutil:
        try:
            for part in psutil.disk_partitions(all=False):
                dev = str(getattr(part, "device", "") or "")
                if dev.startswith("/dev/"):
                    _add(dev)
        except Exception:
            pass
    try:
        for name in sorted(os.listdir("/sys/block")):
            if not name.startswith(("loop", "ram", "zram", "dm-")):
                _add(f"/dev/{name}")
    except Exception:
        pass
    if hostinfo.current_host().is_macos:
        for dev in _mac_disk_choices():
            _add(dev)
    return choices


def list_cpu_temp_sensor_choices() -> list[str]:
    """Saved-sensor ids the web page offers: macmon on a Mac that has it, psutil CPU sensors, CPU thermal zones."""
    choices: list[str] = []
    if hostinfo.current_host().is_macos:
        from .mac import macmon_binary

        if macmon_binary():
            choices.append("macmon:cpu_temp")
    for group, label, _temp in psutil_temp_sensors():
        if label and any(word in label for word in ("core", "cpu", "package", "tdie", "tctl")):
            sid = f"psutil:{group}:{label}"
            if sid not in choices:
                choices.append(sid)
    for path, ztype, _temp in thermal_zones():
        if any(word in ztype for word in ("cpu", "core", "pkg", "package", "soc")) and path not in choices:
            choices.append(path)
    return choices


def detect_hardware_choices() -> dict[str, Any]:
    from .serial import list_serial_port_choices

    return {
        'serial_ports': list_serial_port_choices(),
        'network_ifaces': list_network_interface_choices(),
        'disk_devices': list_disk_device_choices(),
        'cpu_temp_sensors': list_cpu_temp_sensor_choices(),
        'docker_sockets': list_docker_socket_choices(),
        'virsh_binaries': list_virsh_binary_choices(),
        'virsh_uris': list_virsh_uri_choices(),
    }

__all__ = [
    "_run_command_capture",
    "_virsh_uri_candidates",
    "detect_hardware_choices",
    "get_home_assistant_addon_rows",
    "get_home_assistant_addons",
    "get_home_assistant_integration_counts",
    "home_assistant_self_slug",
    "humanize_home_assistant_slug",
    "list_cpu_temp_sensor_choices",
    "list_disk_device_choices",
    "list_docker_socket_choices",
    "list_network_interface_choices",
    "list_virsh_binary_choices",
    "list_virsh_uri_choices",
    "normalize_docker_data",
    "safe_float",
]
