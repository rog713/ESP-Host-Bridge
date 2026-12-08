"""One description of the host Host Bridge runs on, read once at start.

HostDescription.platform is the only answer to "what kind of host is this?". Everything that used to read
ESP_HOST_BRIDGE_PLATFORM_MODE, SUPERVISOR_TOKEN or platform.system() on its own asks current_host() instead, so the
telemetry provider, the integrations' visibility, the web page, the power commands and the display's HB1 MODE cannot
disagree. The platform words (linux, macos, unraid, homeassistant, other) are also the web status's words.
"""

from __future__ import annotations

import contextlib
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping, Optional

LINUX = "linux"
MACOS = "macos"
UNRAID = "unraid"
HOMEASSISTANT = "homeassistant"
OTHER = "other"


@dataclass(frozen=True)
class HostDescription:
    platform: str  # linux, macos, unraid, homeassistant or other: picks the telemetry provider
    system: str  # platform.system() lowered: linux, darwin, windows, ...
    mode_env: str  # ESP_HOST_BRIDGE_PLATFORM_MODE as set by the package (unraid, homeassistant or empty)
    supervisor_token: bool  # a Home Assistant Supervisor token is present
    proc_root: str = "/proc"

    @property
    def is_homeassistant(self) -> bool:
        return self.platform == HOMEASSISTANT

    @property
    def is_unraid(self) -> bool:
        return self.platform == UNRAID

    @property
    def is_macos(self) -> bool:
        return self.platform == MACOS

    @property
    def has_proc(self) -> bool:
        return Path(self.proc_root, "stat").is_file()


def read_supervisor_token(env: Optional[Mapping[str, str]] = None) -> str:
    """The Home Assistant Supervisor token (the add-on's environment, else s6's copy), or empty."""
    env = os.environ if env is None else env
    value = str(env.get("SUPERVISOR_TOKEN") or "").strip()
    if value:
        return value
    try:
        path = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        pass
    return ""


def describe_host(env: Optional[Mapping[str, str]] = None, system: Optional[str] = None) -> HostDescription:
    env = os.environ if env is None else env
    system_l = str(system if system is not None else platform.system()).strip().lower()
    mode_env = str(env.get("ESP_HOST_BRIDGE_PLATFORM_MODE") or "").strip().lower()
    token = bool(read_supervisor_token(env))
    if mode_env == HOMEASSISTANT or token:
        kind = HOMEASSISTANT
    elif mode_env == UNRAID:
        kind = UNRAID
    elif system_l == "darwin":
        kind = MACOS
    elif system_l == "linux":
        kind = LINUX
    else:
        kind = OTHER
    return HostDescription(platform=kind, system=system_l, mode_env=mode_env, supervisor_token=token)


_CURRENT: Optional[HostDescription] = None


def current_host() -> HostDescription:
    """The description of this process's host, made on first use and kept."""
    global _CURRENT
    if _CURRENT is None:
        _CURRENT = describe_host()
    return _CURRENT


@contextlib.contextmanager
def using_host(host: HostDescription) -> Iterator[HostDescription]:
    """Makes current_host() answer host inside the block (for tests); the previous answer comes back after."""
    global _CURRENT
    previous = _CURRENT
    _CURRENT = host
    try:
        yield host
    finally:
        _CURRENT = previous


# HB1 SYS MODE for each platform. A display treats a value it does not know as GENERIC, so LINUX and MACOS (added
# 4 Dec 2026) are safe for older displays; "other" stays GENERIC.
_HB1_MODES = {LINUX: "LINUX", MACOS: "MACOS", UNRAID: "UNRAID", HOMEASSISTANT: "HOMEASSISTANT"}


def hb1_mode(host: HostDescription) -> str:
    return _HB1_MODES.get(host.platform, "GENERIC")


_LABELS = {LINUX: "Linux", MACOS: "macOS", UNRAID: "Unraid", HOMEASSISTANT: "Home Assistant"}


def platform_label(value: object) -> str:
    """The web page's words for a platform (status["platform_mode"]); anything else is "Standalone"."""
    return _LABELS.get(str(value or "").strip().lower().replace("-", "").replace("_", ""), "Standalone")


def first_existing_command(*commands: str) -> str:
    fallback = ""
    for command in commands:
        text = str(command or "").strip()
        if not text:
            continue
        fallback = fallback or text
        first = text.split(maxsplit=1)[0]
        if not first.startswith("/") or Path(first).exists():
            return text
    return fallback


def power_config_overrides(host: HostDescription) -> dict[str, object]:
    """Settings the platform fixes whatever the saved config says (the one place for them).

    Home Assistant powers the host through the Supervisor, so no commands and no sudo; Unraid always uses its own
    powerdown and reboot. Other hosts keep what the owner saved.
    """
    if host.is_homeassistant:
        return {"host_cmd_use_sudo": False, "shutdown_cmd": "", "restart_cmd": ""}
    if host.is_unraid:
        return {
            "host_cmd_use_sudo": False,
            "shutdown_cmd": first_existing_command("/usr/local/sbin/powerdown", "/sbin/poweroff", "poweroff"),
            "restart_cmd": first_existing_command("/sbin/reboot", "reboot"),
        }
    return {}


def power_command_defaults(host: HostDescription) -> dict[str, object]:
    """The commands the web page suggests for Shutdown and Restart on this host."""
    if host.is_homeassistant:
        return {
            "os": host.platform,
            "shutdown_cmd": "Supervisor API /host/shutdown",
            "restart_cmd": "Supervisor API /host/reboot",
            "host_cmd_use_sudo": False,
        }
    if host.is_unraid:
        return {"os": host.platform, **power_config_overrides(host)}
    by_system = {
        "linux": ("systemctl poweroff", "systemctl reboot"),
        "darwin": ("/sbin/shutdown -h now", "/sbin/shutdown -r now"),
        "windows": ("shutdown /s /t 0", "shutdown /r /t 0"),
    }
    shutdown_cmd, restart_cmd = by_system.get(host.system, ("", ""))
    return {
        "os": host.platform,
        "shutdown_cmd": shutdown_cmd,
        "restart_cmd": restart_cmd,
        "host_cmd_use_sudo": False,
    }


__all__ = [
    "HOMEASSISTANT",
    "LINUX",
    "MACOS",
    "OTHER",
    "UNRAID",
    "HostDescription",
    "current_host",
    "describe_host",
    "first_existing_command",
    "hb1_mode",
    "platform_label",
    "power_command_defaults",
    "power_config_overrides",
    "read_supervisor_token",
    "using_host",
]
