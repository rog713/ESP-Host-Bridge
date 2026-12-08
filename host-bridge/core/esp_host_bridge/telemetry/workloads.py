"""Container and VM lists: Docker Engine's socket, virsh, Unraid's GraphQL API and Home Assistant's Supervisor.

Each source maps its rows once to model.Container / model.VirtualMachine. Intervals follow the old poll_due rules:
the configured interval, faster while the matching page is on the display, three times slower while it sleeps,
stretched by failures.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import time
from typing import Any, Callable, Dict, Iterable, Optional, Sequence

from .core import Source, ViewState, run_command
from .model import (
    Container,
    Detection,
    VirtualMachine,
    container_from_addon,
    container_from_engine,
    container_from_unraid,
    vm_from_ha_integration,
    vm_from_unraid,
    vm_state,
)

DISPLAY_SLEEP_POLL_MULTIPLIER = 3.0


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket (Docker Engine)."""

    def __init__(self, unix_socket_path: str, timeout_s: float):
        super().__init__("localhost", timeout=timeout_s)
        self.unix_socket_path = unix_socket_path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_socket_path)


def docker_engine_containers(socket_path: str, timeout: float) -> list[dict[str, Any]]:
    conn = UnixHTTPConnection(socket_path, timeout)
    try:
        conn.request("GET", "/containers/json?all=1")
        resp = conn.getresponse()
        body = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"Docker API HTTP {resp.status}: {body[:200]!r}")
        rows = json.loads(body.decode("utf-8", errors="ignore"))
    finally:
        conn.close()
    if not isinstance(rows, list):
        raise RuntimeError("Docker API answered with something other than a list")
    return rows


class WorkloadSource(Source):
    """A list source whose interval follows the display (poll_due rules) and which can stand in for another."""

    active_page = ""
    active_interval = 0.0

    def __init__(
        self,
        interval: float,
        timeout: float,
        *,
        polling_enabled: bool = True,
        fallback_while: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.interval = max(0.0, float(interval or 0.0))
        self.timeout = float(timeout)
        self.polling_enabled = bool(polling_enabled) and self.interval > 0.0
        self.fallback_while = fallback_while

    def enabled(self) -> bool:
        return self.polling_enabled and super().enabled()

    def next_interval(self, view: ViewState, failures: int) -> float:
        from ..integrations.base import effective_poll_interval

        return effective_poll_interval(
            {"consecutive_failures": failures},
            base_interval=self.interval,
            active=bool(self.active_page) and view.page == self.active_page,
            active_interval=self.active_interval or None,
            sleeping=view.sleeping,
            sleep_throttle_multiplier=DISPLAY_SLEEP_POLL_MULTIPLIER,
        )

    @property
    def stale_after(self) -> float:
        # Slow lists (VMs every 10 s, up to 6x on failure, 3x asleep) must not flicker to unknown between polls.
        return max(self.interval * 6.0 * DISPLAY_SLEEP_POLL_MULTIPLIER, 60.0) + self.timeout


class DockerEngineSource(WorkloadSource):
    key = "containers"
    active_page = "DOCKER"
    active_interval = 2.5

    def __init__(
        self,
        socket_path: str,
        interval: float,
        timeout: float,
        *,
        client: Callable[[str, float], list[dict[str, Any]]] = docker_engine_containers,
        **kwargs: Any,
    ) -> None:
        super().__init__(interval, timeout, **kwargs)
        self.socket_path = str(socket_path or "/var/run/docker.sock")
        self.client = client
        self.source_id = f"docker:{self.socket_path}"

    def detect(self) -> Detection:
        if not self.polling_enabled:
            return Detection(self.key, self.source_id, False, "polling turned off")
        if not os.path.exists(self.socket_path):
            return Detection(self.key, self.source_id, False, f"no socket at {self.socket_path}")
        return Detection(self.key, self.source_id, True, "Docker Engine socket")

    def sample(self) -> list[Container]:
        rows = self.client(self.socket_path, self.timeout)
        return [c for c in (container_from_engine(r) for r in rows if isinstance(r, dict)) if c is not None]


# ---- virsh -------------------------------------------------------------------------------------------------------

_VIRSH_STATES = r"running|idle|paused|in shutdown|shut off|crashed|pmsuspended|no state|blocked|dying"
_VIRSH_ROW = re.compile(rf"^\s*(\S+)\s+(.+?)\s+({_VIRSH_STATES})\s*$", re.IGNORECASE)


def parse_virsh_list(text: str) -> list[tuple[str, str]]:
    """(name, state words) from "virsh list --all"; names may hold spaces, the state is matched from the end."""
    rows = []
    for line in text.splitlines():
        if not line.strip() or line.strip().startswith(("Id", "---")):
            continue
        match = _VIRSH_ROW.match(line)
        if match:
            rows.append((match.group(2).strip(), match.group(3).lower()))
    return rows


def parse_virsh_mem_mib(text: Any) -> Optional[int]:
    raw = str(text or "").strip()
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    if not match:
        return None
    value = float(match.group(0))
    unit = raw.lower()
    if "gib" in unit or "gb" in unit:
        value *= 1024.0
    elif "mib" in unit or "mb" in unit:
        pass
    else:  # virsh prints KiB
        value /= 1024.0
    return max(0, int(round(value))) or None


def parse_virsh_dominfo(text: str) -> Dict[str, Any]:
    info = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            info[key.strip().lower()] = value.strip()
    try:
        vcpus = int(info.get("cpu(s)", "")) or None
    except ValueError:
        vcpus = None
    return {"vcpus": vcpus, "mem_mib": parse_virsh_mem_mib(info.get("max memory")), "uuid": info.get("uuid", "")}


def resolve_binary(binary: str) -> Optional[str]:
    name = str(binary or "virsh").strip() or "virsh"
    if os.sep in name:
        return name if os.path.exists(name) and os.access(name, os.X_OK) else None
    return shutil.which(name)


class VirshSource(WorkloadSource):
    """VMs from virsh: one "list --all" per poll; "dominfo" (vCPUs, memory) only for a VM that is new, changed state,
    or was last asked five minutes ago. The URI is found once (the configured one, else the first that answers)."""

    key = "vms"
    active_page = "VMS"
    active_interval = 4.0
    DOMINFO_MAX_AGE_S = 300.0
    DOMINFO_PER_POLL = 4

    def __init__(
        self,
        binary: str,
        uri: Optional[str],
        interval: float,
        timeout: float,
        *,
        runner: Callable[[Sequence[str], float], Any] = run_command,
        resolve: Callable[[str], Optional[str]] = resolve_binary,
        clock: Callable[[], float] = time.monotonic,
        **kwargs: Any,
    ) -> None:
        super().__init__(interval, timeout, **kwargs)
        self.binary_setting = str(binary or "virsh")
        self.binary = resolve(self.binary_setting)
        self.uri_setting = str(uri or "").strip() or None
        self.uri: Optional[str] = self.uri_setting
        self._uri_known = self.uri_setting is not None
        self.runner = runner
        self.clock = clock
        self._info: Dict[str, tuple[str, float, Dict[str, Any]]] = {}  # name -> (state, when, dominfo)
        self.source_id = f"virsh:{self.binary or self.binary_setting}"

    def _argv(self, uri: Optional[str], *parts: str) -> list[str]:
        return [str(self.binary)] + (["-c", uri] if uri else []) + list(parts)

    def _find_uri(self) -> None:
        errors = []
        first_ok: Optional[tuple[Optional[str], str]] = None
        for uri in (None, "qemu:///system", "qemu:///session"):
            result = self.runner(self._argv(uri, "list", "--all"), self.timeout)
            if result.returncode != 0:
                errors.append((result.stderr or result.stdout).strip().splitlines()[0:1])
                continue
            if first_ok is None:
                first_ok = (uri, result.stdout)
            if parse_virsh_list(result.stdout):
                first_ok = (uri, result.stdout)
                break
        if first_ok is None:
            text = "; ".join(e[0] for e in errors if e) or "virsh list failed"
            raise RuntimeError(text[:200])
        self.uri, self._uri_known = first_ok[0], True

    def detect(self) -> Detection:
        if not self.polling_enabled:
            return Detection(self.key, self.source_id, False, "polling turned off")
        if not self.binary:
            return Detection(self.key, self.source_id, False, f"{self.binary_setting} is not installed")
        return Detection(self.key, self.source_id, True, f"URI {self.uri_setting}" if self.uri_setting else "URI found on first poll")

    def sample(self) -> list[VirtualMachine]:
        if not self.binary:
            raise RuntimeError(f"{self.binary_setting} is not installed")
        if not self._uri_known:
            self._find_uri()
        result = self.runner(self._argv(self.uri, "list", "--all"), self.timeout)
        if result.returncode != 0:
            if not self.uri_setting:
                self._uri_known = False  # libvirtd restarted elsewhere: look again next time
            raise RuntimeError(((result.stderr or result.stdout).strip() or "virsh list failed")[:200])
        now = self.clock()
        rows = parse_virsh_list(result.stdout)
        asked = 0
        out = []
        for name, words in rows:
            state = vm_state(words)
            cached = self._info.get(name)
            if (cached is None or cached[0] != state or now - cached[1] > self.DOMINFO_MAX_AGE_S) and asked < self.DOMINFO_PER_POLL:
                asked += 1
                info_result = self.runner(self._argv(self.uri, "dominfo", name), self.timeout)
                info = parse_virsh_dominfo(info_result.stdout) if info_result.returncode == 0 else (cached[2] if cached else {})
                cached = (state, now, info)
                self._info[name] = cached
            info = cached[2] if cached else {}
            out.append(VirtualMachine(str(info.get("uuid") or name), name, state, info.get("vcpus"), info.get("mem_mib")))
        for gone in set(self._info) - {name for name, _ in rows}:
            del self._info[gone]
        return out


# ---- Unraid ------------------------------------------------------------------------------------------------------


class UnraidSource(Source):
    """Unraid's GraphQL bundle: containers, VMs, array usage and disk temperatures in one request, which wakes no
    disk (Unraid reports what it already knows). Failures back off up to 6x like any source."""

    key = "unraid"

    def __init__(
        self,
        url: str,
        api_key: str,
        interval: float,
        timeout: float,
        *,
        client: Callable[[str, str, float], Dict[str, Any]],
    ) -> None:
        self.url = str(url or "")
        self.api_key = str(api_key or "")
        self.interval = max(0.0, float(interval or 0.0))
        self.timeout = float(timeout)
        self.client = client
        self.source_id = f"unraid:{self.url}"
        self._last_ok: Optional[float] = None
        self._failing = False

    def answering(self) -> bool:
        """True while the API's last answer is recent and good; the local sources stand in otherwise."""
        if not self.enabled() or self._failing or self._last_ok is None:
            return False
        return time.monotonic() - self._last_ok <= self.stale_after

    def detect(self) -> Detection:
        if self.interval <= 0.0:
            return Detection(self.key, self.source_id, False, "polling interval is 0")
        if not self.api_key:
            return Detection(self.key, self.source_id, False, "no API key set")
        return Detection(self.key, self.source_id, True, "Unraid GraphQL API")

    def enabled(self) -> bool:
        return self.interval > 0.0 and bool(self.api_key)

    def sample(self) -> Dict[str, Any]:
        self._failing = True
        bundle = self.client(self.url, self.api_key, self.timeout)
        docker = bundle.get("docker") if isinstance(bundle.get("docker"), dict) else {}
        vms = bundle.get("vms") if isinstance(bundle.get("vms"), dict) else {}
        containers = [c for c in (container_from_unraid(r) for r in docker.get("containers") or [] if isinstance(r, dict)) if c]
        machines = [v for v in (vm_from_unraid(r) for r in vms.get("domain") or [] if isinstance(r, dict)) if v]
        self._failing, self._last_ok = False, time.monotonic()
        return {"bundle": bundle, "containers": containers, "vms": machines}


# ---- Home Assistant ----------------------------------------------------------------------------------------------


class AddonsSource(WorkloadSource):
    """Home Assistant add-ons from the Supervisor, shown where a Linux host shows containers."""

    key = "containers"
    active_page = "DOCKER"
    active_interval = 2.5
    source_id = "supervisor:/addons"

    def __init__(
        self,
        interval: float,
        timeout: float,
        *,
        client: Callable[[float], Iterable[Dict[str, Any]]],
        self_slug: str = "",
        token_present: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(interval, timeout, **kwargs)
        self.client = client
        self.self_slug = self_slug
        self.token_present = token_present

    def detect(self) -> Detection:
        if not self.polling_enabled:
            return Detection(self.key, self.source_id, False, "polling turned off")
        if not self.token_present:
            return Detection(self.key, self.source_id, False, "Supervisor token missing in app container")
        return Detection(self.key, self.source_id, True, "Home Assistant Supervisor")

    def sample(self) -> list[Container]:
        rows = [c for c in (container_from_addon(r, self.self_slug) for r in self.client(self.timeout)) if c]
        rows.sort(key=lambda c: (0 if c.running else 1, c.name.lower()))
        return rows


class HaIntegrationsSource(WorkloadSource):
    """Home Assistant's integrations (entity counts per platform), shown where a Linux host shows VMs."""

    key = "vms"
    active_page = "VMS"
    active_interval = 4.0
    source_id = "homeassistant:entity_registry"

    def __init__(
        self,
        interval: float,
        timeout: float,
        *,
        client: Callable[[float], Dict[str, int]],
        label: Callable[[str], str],
        token_present: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(interval, timeout, **kwargs)
        self.client = client
        self.label = label
        self.token_present = token_present

    def detect(self) -> Detection:
        if not self.polling_enabled:
            return Detection(self.key, self.source_id, False, "polling turned off")
        if not self.token_present:
            return Detection(self.key, self.source_id, False, "Supervisor token missing in app container")
        return Detection(self.key, self.source_id, True, "Home Assistant Core websocket")

    def sample(self) -> list[VirtualMachine]:
        counts = self.client(self.timeout)
        rows = [vm_from_ha_integration(slug, self.label(slug), n) for slug, n in counts.items()]
        rows.sort(key=lambda v: (-int(v.label.split()[0]), v.name.lower()))
        return rows


__all__ = [
    "AddonsSource",
    "DockerEngineSource",
    "HaIntegrationsSource",
    "UnixHTTPConnection",
    "UnraidSource",
    "VirshSource",
    "WorkloadSource",
    "docker_engine_containers",
    "parse_virsh_dominfo",
    "parse_virsh_list",
    "parse_virsh_mem_mib",
    "resolve_binary",
]
