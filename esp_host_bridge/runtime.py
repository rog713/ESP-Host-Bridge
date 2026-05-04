#!/usr/bin/env python3
from __future__ import annotations

import argparse
import atexit
import copy
import difflib
import hashlib
import html
import json
import logging
import os
import platform
import re
import secrets
import shlex
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import asyncio
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, Optional, Tuple
from urllib.parse import quote_plus

try:
    import fcntl  # type: ignore
except Exception:
    fcntl = None  # type: ignore

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

try:
    import serial  # type: ignore
    from serial import SerialException  # type: ignore
    from serial.tools import list_ports  # type: ignore
except Exception:
    serial = None
    SerialException = Exception
    list_ports = None

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

SERIAL_RETRY_SECONDS = 2
SLEEP_SERIAL_PROBE_SECONDS = 3.0
RX_BUFFER_MAX_BYTES = 4096
RX_BUFFER_KEEP_BYTES = 1024
DISK_TEMP_REFRESH_SECONDS = 15.0
DISK_USAGE_REFRESH_SECONDS = 10.0
SLOW_SENSOR_REFRESH_SECONDS = 5.0
INTEGRATION_HEALTH_LOG_MIN_INTERVAL_SECONDS = 30.0
MAX_LOG_LINES = 800
METRIC_HISTORY_POINTS = 90
WEBUI_DEFAULT_PORT = 8654
AGENT_LOCK_DIR = Path(tempfile.gettempdir()) / "esp-host-bridge"
MDI_FONT_CSS_URL = "https://cdn.jsdelivr.net/npm/@mdi/font@7.4.47/css/materialdesignicons.min.css"
MDI_CODEPOINT_CACHE_PATH = Path(__file__).resolve().parent / ".esp_host_bridge_mdi_codepoints.json"
ESP_BOOT_LINE_RE = re.compile(r"\bESP=BOOT\b(?:,ID=([0-9A-Fa-f]+))?(?:,REASON=([A-Z0-9_]+))?")
HOME_ASSISTANT_SLUG_LABELS = {
    "esphome": "ESPHome",
    "mqtt": "MQTT",
    "zha": "ZHA",
    "zwave_js": "Z-Wave JS",
    "zwavejs": "Z-Wave JS",
    "unifi": "UniFi",
    "homeassistant": "Home Assistant",
    "mobile_app": "Mobile App",
}

_mdi_codepoint_map_lock = threading.Lock()
_mdi_codepoint_map_cache: Optional[Dict[str, int]] = None
_mdi_codepoint_map_cache_err: Optional[str] = None


def _extract_version_from_text(raw: str) -> str:
    for pattern in (
        r'(?m)^version\s*=\s*"([^"\n]+)"\s*$',
        r'(?m)^version:\s*"?(.*?)"?\s*$',
        r'\bversion="([^"]+)"',
    ):
        match = re.search(pattern, raw)
        if not match:
            continue
        version = str(match.group(1) or "").strip()
        if version:
            return version
    return ""


def _detect_app_version() -> str:
    env_version = str(os.environ.get("ESP_HOST_BRIDGE_VERSION", "") or "").strip()
    if env_version:
        return env_version
    seen: set[Path] = set()
    current = Path(__file__).resolve()
    ancestors = (current.parent, *current.parents)
    for relative_candidate in (
        Path("config.yaml"),
        Path("pyproject.toml"),
        Path("esp-host-bridge.plg"),
        Path("dist") / "esp-host-bridge.plg",
    ):
        for ancestor in ancestors:
            candidate = ancestor / relative_candidate
            if candidate in seen or not candidate.is_file():
                continue
            seen.add(candidate)
            try:
                raw = candidate.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            version = _extract_version_from_text(raw)
            if version:
                return version
    try:
        from importlib import metadata as importlib_metadata

        version = str(importlib_metadata.version("esp-host-bridge") or "").strip()
        if version:
            return version
    except Exception:
        pass
    return "dev"


APP_VERSION = _detect_app_version()


@dataclass
class RuntimeState:
    cpu_prev_total: Optional[int] = None
    cpu_prev_idle: Optional[int] = None
    active_iface: Optional[str] = None
    active_wol_mac: Optional[str] = None
    prev_rx: Optional[float] = None
    prev_tx: Optional[float] = None
    prev_t: Optional[float] = None
    disk_temp_c: float = 0.0
    disk_temp_available: bool = False
    last_disk_temp_ts: float = 0.0
    disk_usage_pct: float = 0.0
    last_disk_usage_ts: float = 0.0
    fan_rpm: float = 0.0
    fan_available: bool = False
    gpu_temp_c: float = 0.0
    gpu_util_pct: float = 0.0
    gpu_mem_pct: float = 0.0
    gpu_available: bool = False
    last_slow_sensor_ts: float = 0.0
    active_disk: Optional[str] = None
    prev_disk_read_b: Optional[float] = None
    prev_disk_write_b: Optional[float] = None
    rx_buf: str = ""
    tx_frame_index: int = 0
    host_name_sent: bool = False
    ha_token_present: bool = False
    ha_addons_api_ok: Optional[bool] = None
    ha_integrations_api_ok: Optional[bool] = None
    display_sleeping: bool = False
    display_refresh_pending: bool = False
    integration_cache: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    integration_health: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    last_integration_health_payload: str = ""
    last_integration_health_emit_ts: float = 0.0
    last_browser_metrics_payload: str = ""
    last_browser_metrics_emit_ts: float = 0.0
    hb1_proto_seen: bool = False
    hb1_session_id: str = field(default_factory=lambda: secrets.token_hex(4).upper())
    hb1_seq: int = 0
    hb1_active_page: str = "HOME"
    hb1_last_view_at: float = 0.0
    hb1_last_detail_service: str = ""
    hb1_service_revisions: Dict[str, int] = field(default_factory=dict)
    hb1_service_fingerprints: Dict[str, str] = field(default_factory=dict)
    hb1_media_base: str = ""
    hb1_media_base_ts: float = 0.0


@dataclass
class AgentProcessLock:
    path: Path
    handle: Any
    key: str


def _agent_lock_key(serial_port: Optional[str]) -> str:
    serial_text = str(serial_port or "").strip()
    if serial_io_bypassed(serial_text):
        return "debug"
    return serial_text or "auto"


def _agent_lock_display(serial_port: Optional[str]) -> str:
    serial_text = str(serial_port or "").strip()
    if serial_io_bypassed(serial_text):
        return "serial bypass"
    return serial_text or "auto-detect serial"


def _agent_lock_path(serial_port: Optional[str]) -> Path:
    key = _agent_lock_key(serial_port)
    digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return AGENT_LOCK_DIR / f"agent-{digest}.lock"


def _read_agent_lock_holder(handle: Any) -> str:
    try:
        handle.seek(0)
        return str(handle.read() or "").strip()
    except Exception:
        return ""


def describe_agent_lock_conflict(serial_port: Optional[str]) -> Optional[str]:
    if os.name == "nt" or fcntl is None:
        return None
    path = _agent_lock_path(serial_port)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    locked = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            return None
        except BlockingIOError:
            holder = _read_agent_lock_holder(handle)
            detail = f" ({holder})" if holder else ""
            return f"Another esp-host-bridge agent is already using {_agent_lock_display(serial_port)}{detail}"
    finally:
        try:
            if locked:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            handle.close()
        except Exception:
            pass


def acquire_agent_process_lock(serial_port: Optional[str]) -> Optional[AgentProcessLock]:
    if os.name == "nt" or fcntl is None:
        return None
    path = _agent_lock_path(serial_port)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        holder = _read_agent_lock_holder(handle)
        try:
            handle.close()
        except Exception:
            pass
        detail = f" ({holder})" if holder else ""
        raise RuntimeError(f"Another esp-host-bridge agent is already using {_agent_lock_display(serial_port)}{detail}")
    payload = {
        "pid": os.getpid(),
        "serial_port": _agent_lock_key(serial_port),
        "started_at": int(time.time()),
    }
    try:
        handle.seek(0)
        handle.truncate(0)
        handle.write(json.dumps(payload, sort_keys=True))
        handle.flush()
    except Exception:
        pass
    return AgentProcessLock(path=path, handle=handle, key=_agent_lock_key(serial_port))


def refresh_agent_process_lock(lock: Optional[AgentProcessLock], serial_port: Optional[str]) -> Optional[AgentProcessLock]:
    target_key = _agent_lock_key(serial_port)
    if lock is not None and lock.key == target_key:
        return lock
    next_lock = acquire_agent_process_lock(serial_port)
    release_agent_process_lock(lock)
    return next_lock


def release_agent_process_lock(lock: Optional[AgentProcessLock]) -> None:
    if lock is None:
        return
    try:
        if fcntl is not None:
            fcntl.flock(lock.handle.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        lock.handle.close()
    except Exception:
        pass
    try:
        lock.path.unlink()
    except FileNotFoundError:
        pass
    except Exception:
        pass


def safe_float(v: Any, default: Optional[float] = 0.0) -> Optional[float]:
    try:
        return float(v)
    except Exception:
        return default


def safe_int(v: Any, default: Optional[int] = 0) -> Optional[int]:
    try:
        return int(float(v))
    except Exception:
        return default


def _read_first_line(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.readline().strip()


def resolve_host_name() -> str:
    for candidate in (socket.gethostname(), platform.node(), os.environ.get("HOSTNAME", "")):
        name = str(candidate or "").strip()
        if name:
            return name
    return ""


def compact_host_name(value: str, limit: int = 63) -> str:
    cleaned = str(value or "").replace("\r", "").replace("\n", "").replace(",", "_").strip()
    return cleaned[:limit]


def resolve_supervisor_token() -> str:
    token = str(os.environ.get("SUPERVISOR_TOKEN", "") or "").strip()
    if token:
        return token
    try:
        path = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        pass
    return ""


HOST_NAME = resolve_host_name()
HOST_NAME_USB = compact_host_name(HOST_NAME)
SUPERVISOR_TOKEN = resolve_supervisor_token()
SUPERVISOR_HTTP_URL = str(os.environ.get("ESP_HOST_BRIDGE_SUPERVISOR_HTTP", "http://supervisor") or "http://supervisor").rstrip("/")
SUPERVISOR_WS_URL = str(os.environ.get("ESP_HOST_BRIDGE_SUPERVISOR_WS", "ws://supervisor/core/websocket") or "ws://supervisor/core/websocket").rstrip("/")
HOME_ASSISTANT_PLATFORM_MODE = str(os.environ.get("ESP_HOST_BRIDGE_PLATFORM_MODE", "") or "").strip().lower()
HOME_ASSISTANT_SELF_SLUG = str(os.environ.get("ESP_HOST_BRIDGE_SELF_SLUG", "esp_host_bridge") or "esp_host_bridge").strip()


def is_home_assistant_app_mode() -> bool:
    if HOME_ASSISTANT_PLATFORM_MODE == "homeassistant":
        return True
    return bool(SUPERVISOR_TOKEN)


def is_unraid_plugin_mode() -> bool:
    return HOME_ASSISTANT_PLATFORM_MODE == "unraid"


def is_zimaos_plugin_mode() -> bool:
    return HOME_ASSISTANT_PLATFORM_MODE == "zimaos"


def _humanize_home_assistant_slug(value: Any) -> str:
    slug = str(value or "").strip().lower()
    if not slug:
        return ""
    if slug in HOME_ASSISTANT_SLUG_LABELS:
        return HOME_ASSISTANT_SLUG_LABELS[slug]
    parts = [p for p in re.split(r"[_\-]+", slug) if p]
    if not parts:
        return slug
    return " ".join(part.upper() if len(part) <= 4 else part.capitalize() for part in parts)


def classify_vm_state(state_raw: Any) -> tuple[str, str]:
    text = str(state_raw or "").strip().lower()
    if not text:
        return "stopped", "Stopped"
    if any(token in text for token in ("running", "idle", "in shutdown", "shutdown", "no state")):
        return "running", "Running"
    if any(token in text for token in ("paused", "pmsuspended", "suspended", "blocked")):
        return "paused", "Paused"
    if any(token in text for token in ("shut off", "shutoff", "crashed")):
        return "stopped", "Stopped"
    return "other", text.title()


def _supervisor_request_json(path: str, timeout: float, method: str = "GET", payload: Any = None) -> Any:
    if not SUPERVISOR_TOKEN:
        raise RuntimeError("SUPERVISOR_TOKEN is not available")
    url = SUPERVISOR_HTTP_URL + path
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method.upper())
    req.add_header("Authorization", f"Bearer {SUPERVISOR_TOKEN}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if not raw:
        return {}
    decoded = json.loads(raw.decode("utf-8", errors="ignore"))
    if isinstance(decoded, dict) and "data" in decoded:
        return decoded.get("data")
    return decoded



from .config import cfg_to_agent_args, load_cfg, validate_cfg
from .integrations import (
    CommandContext,
    PollContext,
    command_registry_snapshot,
    dispatch_integration_command,
    get_registered_commands,
    integration_dashboard_snapshot,
    integration_health_snapshot,
    integration_overview_snapshot,
    match_registered_command,
    monitor_dashboard_snapshot,
    monitor_detail_payload_snapshot,
    monitor_detail_snapshot,
    poll_integrations,
    preview_action_groups_snapshot,
    preview_cards_snapshot,
    preview_ui_snapshot,
    redact_agent_command_args,
    summary_bar_snapshot,
)
from .serial import serial_io_bypassed, try_open_serial_once
from .poll_profiles import (
    POLL_BUCKET_TRANSPORT,
    POLL_PROFILE_CHOICES,
    POLL_PROFILE_STANDARD,
    normalize_poll_profile,
    resolve_profile_interval,
)
from .zimaos_api import get_zimaos_disk_temp_c, get_zimaos_storage_usage_pct


def detect_host_power_command_defaults() -> Dict[str, str]:
    if is_home_assistant_app_mode():
        return {
            "os": "homeassistant",
            "shutdown_cmd": "Supervisor API /host/shutdown",
            "restart_cmd": "Supervisor API /host/reboot",
        }
    system = platform.system().lower()
    if system == "linux":
        return {
            "os": system,
            "shutdown_cmd": "systemctl poweroff",
            "restart_cmd": "systemctl reboot",
        }
    if system == "darwin":
        return {
            "os": system,
            "shutdown_cmd": "/sbin/shutdown -h now",
            "restart_cmd": "/sbin/shutdown -r now",
        }
    if system == "windows":
        return {
            "os": system,
            "shutdown_cmd": "shutdown /s /t 0",
            "restart_cmd": "shutdown /r /t 0",
        }
    return {"os": system or "unknown", "shutdown_cmd": "", "restart_cmd": ""}


def build_host_power_command_defaults() -> Dict[str, Any]:
    defaults = detect_host_power_command_defaults()
    runtime_cmd_by_id = {
        "host_shutdown": ("shutdown", defaults.get("shutdown_cmd", "")),
        "host_restart": ("restart", defaults.get("restart_cmd", "")),
    }
    items: list[Dict[str, Any]] = []
    for spec in get_registered_commands():
        if spec.owner_id != "host":
            continue
        runtime_cmd, default_command = runtime_cmd_by_id.get(spec.command_id, ("", ""))
        items.append(
            {
                "command_id": spec.command_id,
                "label": spec.label,
                "trigger": spec.patterns[0] if spec.patterns else runtime_cmd,
                "default_command": default_command,
                "destructive": bool(spec.destructive),
                "confirmation_text": spec.confirmation_text or None,
            }
        )
    metric_snapshot = {
        "os": defaults.get("os", "unknown"),
        "shutdown_cmd": defaults.get("shutdown_cmd", ""),
        "restart_cmd": defaults.get("restart_cmd", ""),
        "items": items,
    }

def resolve_host_command_argv(
    cmd: str,
    use_sudo: bool = False,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> tuple[Optional[list[str]], Optional[str]]:
    cmd_s = (cmd or "").strip()
    cmd_l = cmd_s.lower()
    system = platform.system().lower()

    custom_cmd = ""
    if cmd_l in ("shutdown",):
        custom_cmd = (shutdown_cmd or "").strip()
    elif cmd_l in ("restart", "reboot"):
        custom_cmd = (restart_cmd or "").strip()

    argv: Optional[list[str]] = None
    if custom_cmd:
        try:
            argv = shlex.split(custom_cmd, posix=(os.name != "nt"))
        except Exception as e:
            return None, f"invalid custom host command for CMD={cmd_s} ({e})"
        if not argv:
            return None, f"custom host command is empty for CMD={cmd_s}"
    else:
        if system == "linux":
            if cmd_l in ("shutdown",):
                argv = ["/usr/bin/systemctl", "poweroff"]
            elif cmd_l in ("restart", "reboot"):
                argv = ["/usr/bin/systemctl", "reboot"]
        elif system == "darwin":
            if cmd_l in ("shutdown",):
                argv = ["/sbin/shutdown", "-h", "now"]
            elif cmd_l in ("restart", "reboot"):
                argv = ["/sbin/shutdown", "-r", "now"]
        elif system == "windows":
            if cmd_l in ("shutdown",):
                argv = ["shutdown", "/s", "/t", "0"]
            elif cmd_l in ("restart", "reboot"):
                argv = ["shutdown", "/r", "/t", "0"]

    if argv is None:
        return None, f"unsupported or unknown CMD={cmd_s}"

    if use_sudo and system in {"linux", "darwin"} and argv and argv[0] != "sudo":
        argv = ["sudo"] + argv
    return argv, None


def build_host_power_command_previews(
    *,
    use_sudo: bool = False,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> list[Dict[str, Any]]:
    runtime_cmd_by_id = {
        "host_shutdown": "shutdown",
        "host_restart": "restart",
    }
    out: list[Dict[str, Any]] = []
    for spec in get_registered_commands():
        if spec.owner_id != "host":
            continue
        runtime_cmd = runtime_cmd_by_id.get(spec.command_id)
        if not runtime_cmd:
            continue
        argv, err = resolve_host_command_argv(
            runtime_cmd,
            use_sudo=use_sudo,
            shutdown_cmd=shutdown_cmd,
            restart_cmd=restart_cmd,
        )
        row: Dict[str, Any] = {
            "command_id": spec.command_id,
            "label": spec.label,
            "trigger": spec.patterns[0] if spec.patterns else runtime_cmd,
            "destructive": bool(spec.destructive),
            "confirmation_text": spec.confirmation_text or None,
        }
        if argv is None:
            row["ok"] = False
            row["command"] = ""
            row["message"] = err or "not available"
        else:
            row["ok"] = True
            row["command"] = " ".join(shlex.quote(x) for x in argv)
            row["message"] = "ok"
        out.append(row)
    return out

def execute_host_command(
    cmd: str,
    use_sudo: bool = False,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> None:
    cmd_s = (cmd or "").strip()
    argv, err = resolve_host_command_argv(
        cmd_s,
        use_sudo=use_sudo,
        shutdown_cmd=shutdown_cmd,
        restart_cmd=restart_cmd,
    )
    if argv is None:
        logging.warning(err or "ignoring unsupported or unknown CMD=%s", cmd_s)
        return
    logging.info("executing host command: %s", " ".join(shlex.quote(x) for x in argv))
    subprocess.run(argv, check=False)

def resolve_home_assistant_host_power_target(cmd: str) -> tuple[Optional[str], Optional[str]]:
    cmd_s = (cmd or "").strip()
    cmd_l = cmd_s.lower()
    if cmd_l == "shutdown":
        return "/host/shutdown", None
    if cmd_l in ("restart", "reboot"):
        return "/host/reboot", None
    return None, f"unsupported or unknown CMD={cmd_s}"

def execute_home_assistant_host_power_command(cmd: str, timeout: float) -> bool:
    cmd_s = (cmd or "").strip()
    path, err = resolve_home_assistant_host_power_target(cmd_s)
    if not path:
        logging.warning(err or "ignoring unsupported or unknown CMD=%s", cmd_s)
        return False
    try:
        _supervisor_request_json(path, timeout=timeout, method="POST", payload={})
        logging.info("home assistant host power command requested: %s via %s", cmd_s.lower(), path)
    except Exception as e:
        logging.warning("home assistant host power command failed for %s (%s)", cmd_s, e)
    return True

def command_to_power_state(cmd: str) -> Optional[str]:
    cmd_l = (cmd or "").strip().lower()
    if cmd_l == "shutdown":
        return "SHUTTING_DOWN"
    if cmd_l in ("restart", "reboot"):
        return "RESTARTING"
    return None


def handle_display_state_command(cmd: str, state: Optional[RuntimeState]) -> bool:
    cmd_l = (cmd or "").strip().lower()
    if cmd_l == "display_sleep":
        if state is not None:
            if not state.display_sleeping:
                logging.info("display entered sleep; pausing USB telemetry output")
            state.display_sleeping = True
            state.display_refresh_pending = False
        return True
    if cmd_l == "display_wake":
        if state is not None:
            was_sleeping = state.display_sleeping
            state.display_sleeping = False
            state.display_refresh_pending = True
            state.tx_frame_index = 0
            integration_cache = getattr(state, "integration_cache", None)
            if isinstance(integration_cache, dict):
                for cache in integration_cache.values():
                    if isinstance(cache, dict):
                        cache["last_refresh_ts"] = 0.0
                        cache["effective_interval"] = 0.0
            if was_sleeping:
                logging.info("display woke; resuming USB telemetry output")
        return True
    return False

def process_usb_commands(
    ser: Any,
    rx_buf: str,
    state: Optional[RuntimeState] = None,
    command_args: Any = None,
    allow_host_cmds: bool = False,
    homeassistant_mode: bool = False,
    host_cmd_use_sudo: bool = False,
    docker_socket: str = "/var/run/docker.sock",
    virsh_binary: str = "virsh",
    virsh_uri: Optional[str] = None,
    timeout: float = 2.0,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> str:
    try:
        n = ser.in_waiting
    except Exception:
        n = 0
    if n <= 0:
        return rx_buf

    raw = ser.read(n)
    if not raw:
        return rx_buf

    rx_buf += raw.decode("utf-8", errors="ignore")
    while True:
        nl = rx_buf.find("\n")
        if nl < 0:
            break
        line = rx_buf[:nl].strip("\r").strip()
        rx_buf = rx_buf[nl + 1 :]
        if not line:
            continue
        logging.info("usb_rx: %s", line)
        if not line.startswith("CMD="):
            hb1 = parse_hb1_line(line)
            if hb1 is not None:
                if state is not None:
                    state.hb1_proto_seen = True
                if handle_hb1_command(hb1[0], hb1[1], state):
                    continue
            continue
        cmd = line.split("=", 1)[1].strip()
        command_spec = match_registered_command(cmd)
        if handle_display_state_command(cmd, state):
            continue
        ctx_args = command_args
        if ctx_args is None:
            ctx_args = argparse.Namespace(
                docker_socket=docker_socket,
                virsh_binary=virsh_binary,
                virsh_uri=virsh_uri,
            )
        command_ctx = CommandContext(
            args=ctx_args,
            state=state,
            timeout=timeout,
            homeassistant_mode=homeassistant_mode,
            supervisor_request_json=_supervisor_request_json,
        )
        if command_spec is not None and command_spec.owner_id != "host":
            if dispatch_integration_command(cmd, command_ctx):
                continue
            logging.info("registered integration command was not handled (CMD=%s, ID=%s)", cmd, command_spec.command_id)
            continue
        if allow_host_cmds:
            power_state = command_to_power_state(cmd)
            if power_state:
                try:
                    ack = f"POWER={power_state}\n"
                    ser.write(ack.encode("utf-8", errors="ignore"))
                    ser.flush()
                    logging.info("usb_tx: %s", ack.strip())
                    time.sleep(0.15)
                except Exception as e:
                    logging.warning("failed to send power state to device (%s)", e)
            if homeassistant_mode and power_state:
                execute_home_assistant_host_power_command(cmd, timeout)
                continue
            execute_host_command(
                cmd,
                use_sudo=host_cmd_use_sudo,
                shutdown_cmd=shutdown_cmd,
                restart_cmd=restart_cmd,
            )
        else:
            if command_spec is not None:
                logging.info("registered host command received but disabled (CMD=%s, ID=%s)", cmd, command_spec.command_id)
            else:
                logging.info("host command received but disabled (CMD=%s)", cmd)

    if len(rx_buf) > RX_BUFFER_MAX_BYTES:
        rx_buf = rx_buf[-RX_BUFFER_KEEP_BYTES:]
    return rx_buf

def build_status_line(args: argparse.Namespace, state: RuntimeState) -> str:
    now = time.time()
    homeassistant_mode = is_home_assistant_app_mode()
    runtime_snapshot = build_runtime_snapshot(
        args,
        state,
        now=now,
        homeassistant_mode=homeassistant_mode,
    )
    usb_frames = tuple(runtime_snapshot.get("usb_frames") or ())
    if not usb_frames:
        return ""
    frame = state.tx_frame_index % len(usb_frames)
    state.tx_frame_index = (state.tx_frame_index + 1) % len(usb_frames)
    return usb_frames[frame]


def build_status_line_with_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    *,
    now: Optional[float] = None,
    homeassistant_mode: Optional[bool] = None,
) -> tuple[str, Dict[str, Any]]:
    now_ts = time.time() if now is None else float(now)
    ha_mode = is_home_assistant_app_mode() if homeassistant_mode is None else bool(homeassistant_mode)
    runtime_snapshot = build_runtime_snapshot(
        args,
        state,
        now=now_ts,
        homeassistant_mode=ha_mode,
    )
    usb_frames = tuple(runtime_snapshot.get("usb_frames") or ())
    if not usb_frames:
        return "", runtime_snapshot
    frame = state.tx_frame_index % len(usb_frames)
    state.tx_frame_index = (state.tx_frame_index + 1) % len(usb_frames)
    return usb_frames[frame], runtime_snapshot


def should_write_usb_frame(line: str, state: RuntimeState) -> bool:
    if not state.display_sleeping:
        return True
    return str(line or "").startswith("HB1|T=HELLO|")


def _metric_text(value: Any) -> str:
    return str(value if value is not None else "")


def _usb_text(value: Any) -> str:
    text = _metric_text(value)
    return text.replace("\r", " ").replace("\n", " ").replace(",", " ").strip()


def _hb1_text(value: Any) -> str:
    text = _metric_text(value)
    return text.replace("\r", " ").replace("\n", " ").replace("|", "/").strip()


def _normalize_media_base(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not re.match(r"^https?://", text, flags=re.IGNORECASE):
        text = f"http://{text}"
    return text.rstrip("/")


def _resolve_media_host_for_iface(iface: Optional[str]) -> str:
    if not iface or not psutil:
        return ""
    try:
        addrs = psutil.net_if_addrs().get(iface, [])
    except Exception:
        addrs = []
    for addr in addrs:
        if getattr(addr, "family", None) != socket.AF_INET:
            continue
        ip = str(getattr(addr, "address", "") or "").strip()
        if ip and not ip.startswith("127."):
            return ip
    return ""


def _normalize_mac_address(value: Any) -> str:
    text = str(value or "").strip().replace("-", ":").upper()
    if not text:
        return ""
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", text):
        return ""
    if text in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
        return ""
    return text


def _iface_mac_address(iface: Optional[str]) -> str:
    if not iface or not psutil or not hasattr(psutil, "net_if_addrs"):
        return ""
    try:
        addrs = psutil.net_if_addrs().get(iface, [])
    except Exception:
        return ""
    for addr in addrs:
        family = getattr(addr, "family", None)
        value = _normalize_mac_address(getattr(addr, "address", "") or "")
        if not value:
            continue
        if family in (
            getattr(psutil, "AF_LINK", object()),
            getattr(socket, "AF_PACKET", object()),
        ):
            return value
    for addr in addrs:
        value = _normalize_mac_address(getattr(addr, "address", "") or "")
        if value:
            return value
    return ""


def _resolve_default_route_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        return ""
    return ""


def _resolve_media_base(state: RuntimeState) -> str:
    override = str(os.environ.get("ESP_HOST_BRIDGE_MEDIA_BASE", "") or "").strip()
    if override:
        return _normalize_media_base(override)

    host = str(os.environ.get("WEBUI_HOST", "") or "").strip()
    if host in {"0.0.0.0", "::"}:
        host = ""
    if not host:
        host = _resolve_media_host_for_iface(state.active_iface)
    if not host:
        host = _resolve_default_route_ip()
    if not host:
        host = HOST_NAME
    if not host:
        return ""

    if re.match(r"^https?://", host, flags=re.IGNORECASE):
        return _normalize_media_base(host)

    port_text = str(os.environ.get("WEBUI_PORT", "") or "").strip()
    try:
        port = int(port_text) if port_text else int(WEBUI_DEFAULT_PORT)
    except Exception:
        port = int(WEBUI_DEFAULT_PORT)
    return _normalize_media_base(f"{host}:{port}")


def _cached_media_base(state: RuntimeState, now: Optional[float] = None) -> str:
    now_ts = time.time() if now is None else float(now)
    if state.hb1_media_base and (now_ts - state.hb1_media_base_ts) < 30.0:
        return state.hb1_media_base
    base = _resolve_media_base(state)
    if base:
        state.hb1_media_base = base
        state.hb1_media_base_ts = now_ts
    return base


def build_hb1_frame(frame_type: str, seq: int, **fields: Any) -> str:
    parts = ["HB1", f"T={_hb1_text(frame_type).upper()}", f"SEQ={max(0, int(seq))}"]
    for key, value in fields.items():
        key_text = str(key or "").strip().upper()
        if not key_text:
            continue
        parts.append(f"{key_text}={_hb1_text(value)}")
    return "|".join(parts) + "\n"


def build_hb1_hello_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    fields: Dict[str, Any] = {
        "SESSION": state.hb1_session_id,
        "PWR": metrics.get("POWER"),
    }
    if not state.hb1_proto_seen:
        fields["REQ"] = "VIEW"
    media_base = _cached_media_base(state)
    if media_base:
        fields["MEDIA"] = media_base
    return build_hb1_frame("HELLO", _next_hb1_seq(state), **fields)


def parse_hb1_line(line: str) -> Optional[Tuple[str, Dict[str, str]]]:
    raw = str(line or "").strip()
    if not raw.startswith("HB1|"):
        return None
    frame_type = ""
    fields: Dict[str, str] = {}
    for part in raw.split("|")[1:]:
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key_text = str(key or "").strip().upper()
        if not key_text:
            continue
        value_text = str(value or "").strip()
        if key_text == "T":
            frame_type = value_text.upper()
        else:
            fields[key_text] = value_text
    if not frame_type:
        return None
    return frame_type, fields


def handle_hb1_command(frame_type: str, fields: Dict[str, str], state: Optional[RuntimeState]) -> bool:
    frame_type_text = str(frame_type or "").strip().upper()
    if frame_type_text != "VIEW":
        return False
    page = str(fields.get("PAGE") or "").strip().upper() or "HOME"
    if state is not None:
        changed = (not state.hb1_proto_seen) or state.hb1_active_page != page
        state.hb1_proto_seen = True
        state.hb1_active_page = page
        state.hb1_last_view_at = time.time()
        if changed:
            state.tx_frame_index = 0
    return True


def _next_hb1_seq(state: RuntimeState) -> int:
    state.hb1_seq = max(0, int(state.hb1_seq)) + 1
    return state.hb1_seq


def _hb1_service_revision(state: RuntimeState, service: str, fingerprint: str) -> int:
    service_key = str(service or "").strip().upper()
    next_fingerprint = str(fingerprint or "")
    current_fingerprint = str(state.hb1_service_fingerprints.get(service_key) or "")
    if current_fingerprint != next_fingerprint:
        state.hb1_service_fingerprints[service_key] = next_fingerprint
        state.hb1_service_revisions[service_key] = int(state.hb1_service_revisions.get(service_key, 0) or 0) + 1
    return int(state.hb1_service_revisions.get(service_key, 0) or 0)


def _hb1_service_state(metrics: Dict[str, Any], service: str) -> str:
    service_key = str(service or "").strip().upper()
    if service_key == "SAB":
        enabled = _metric_text(metrics.get("SABEN")) == "1"
        if not enabled:
            return "disabled"
        warnings = int(safe_float(metrics.get("SABWARN"), 0.0) or 0)
        queue_count = int(safe_float(metrics.get("SABQCOUNT"), 0.0) or 0)
        status_text = _metric_text(metrics.get("SABSTATUS")).strip().lower()
        if warnings > 0:
            return "warn"
        if queue_count > 0 or status_text not in ("", "idle", "paused"):
            return "active"
        return "idle"
    if service_key == "PLEX":
        enabled = _metric_text(metrics.get("PLEXEN")) == "1"
        if not enabled:
            return "disabled"
        if int(safe_float(metrics.get("PLEXCOUNT"), 0.0) or 0) > 0:
            return "active"
        return "idle"
    if service_key == "JELLY":
        enabled = _metric_text(metrics.get("JELLYEN")) == "1"
        if not enabled:
            return "disabled"
        if int(safe_float(metrics.get("JELLYCOUNT"), 0.0) or 0) > 0:
            return "active"
        return "idle"
    if service_key == "PIHOLE":
        enabled = _metric_text(metrics.get("PIHOLEEN")) == "1"
        if not enabled:
            return "disabled"
        if _metric_text(metrics.get("PIHOLEAPI")) != "1":
            return "error"
        return "ready"
    return "disabled"


def build_hb1_sys_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    return build_hb1_frame(
        "SYS",
        _next_hb1_seq(state),
        GPUEN=metrics.get("GPUEN"),
        CPU=metrics.get("CPU"),
        MEM=metrics.get("MEM"),
        TEMP=metrics.get("TEMP"),
        TEMPAV=metrics.get("TEMPAV"),
        ZIMA=metrics.get("ZIMA"),
        UNRAID=metrics.get("UNRAID"),
        HAMODE=metrics.get("HAMODE"),
        HATOKEN=metrics.get("HATOKEN"),
        HADOCKAPI=metrics.get("HADOCKAPI"),
        HAVMSAPI=metrics.get("HAVMSAPI"),
        ZSTORAGES=metrics.get("ZSTORAGES"),
        ZDISKS=metrics.get("ZDISKS"),
        ZRAIDS=metrics.get("ZRAIDS"),
        UNRAIDAPI=metrics.get("UNRAIDAPI"),
        UNARRAYSTATE=metrics.get("UNARRAYSTATE"),
        UNARRAYPCT=metrics.get("UNARRAYPCT"),
        UP=metrics.get("UP"),
        RX=metrics.get("RX"),
        TX=metrics.get("TX"),
        IFACE=metrics.get("IFACE"),
        WOLMAC=metrics.get("WOLMAC"),
        DISK=metrics.get("DISK"),
        DISKTAV=metrics.get("DISKTAV"),
        DISKPCT=metrics.get("DISKPCT"),
        DISKR=metrics.get("DISKR"),
        DISKW=metrics.get("DISKW"),
        FAN=metrics.get("FAN"),
        FANAV=metrics.get("FANAV"),
        GPUT=metrics.get("GPUT"),
        GPUU=metrics.get("GPUU"),
        GPUVM=metrics.get("GPUVM"),
        GPUAV=metrics.get("GPUAV"),
        PWR=metrics.get("POWER"),
    )


def build_hb1_work_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    return build_hb1_frame(
        "WORK",
        _next_hb1_seq(state),
        DOCKEN=metrics.get("DOCKEREN"),
        DOCKRUN=metrics.get("DOCKRUN"),
        DOCKSTOP=metrics.get("DOCKSTOP"),
        DOCKUNH=metrics.get("DOCKUNH"),
        DOCKTXT=metrics.get("DOCKER"),
        VMSEN=metrics.get("VMSEN"),
        VMSRUN=metrics.get("VMSRUN"),
        VMSSTOP=metrics.get("VMSSTOP"),
        VMSPAUSE=metrics.get("VMSPAUSE"),
        VMSOTHER=metrics.get("VMSOTHER"),
        VMSTXT=metrics.get("VMS"),
        PWR=metrics.get("POWER"),
    )


def build_hb1_svcs_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    return build_hb1_frame(
        "SVCS",
        _next_hb1_seq(state),
        SAB=f"{_metric_text(metrics.get('SABEN'))},{_hb1_service_state(metrics, 'SAB')}",
        PLEX=f"{_metric_text(metrics.get('PLEXEN'))},{_hb1_service_state(metrics, 'PLEX')}",
        JELLY=f"{_metric_text(metrics.get('JELLYEN'))},{_hb1_service_state(metrics, 'JELLY')}",
        PIHOLE=f"{_metric_text(metrics.get('PIHOLEEN'))},{_hb1_service_state(metrics, 'PIHOLE')}",
        PWR=metrics.get("POWER"),
    )


def select_hb1_detail_service(metrics: Dict[str, Any], state: RuntimeState) -> Optional[str]:
    page = str(state.hb1_active_page or "").strip().upper()
    page_map = {
        "SAB": "SAB",
        "SABNZBD": "SAB",
        "PLEX": "PLEX",
        "JELLY": "JELLY",
        "JELLYFIN": "JELLY",
        "PIHOLE": "PIHOLE",
        "PIHOLE_CTRL_1": "PIHOLE",
        "PIHOLE_CTRL_2": "PIHOLE",
    }
    selected = page_map.get(page)
    if selected:
        return selected
    if _hb1_service_state(metrics, "PLEX") == "active":
        return "PLEX"
    if _hb1_service_state(metrics, "JELLY") == "active":
        return "JELLY"
    if _hb1_service_state(metrics, "SAB") in ("active", "warn"):
        return "SAB"
    if _metric_text(metrics.get("PIHOLEEN")) == "1":
        return "PIHOLE"
    return None


def _hb1_sab_title(metrics: Dict[str, Any]) -> str:
    queue_text = _metric_text(metrics.get("SABQUEUE"))
    if not queue_text or queue_text == "-":
        return ""
    first_row = queue_text.split(";", 1)[0]
    return first_row.split("|", 1)[0].strip()


def build_hb1_detail_frame(metrics: Dict[str, Any], state: RuntimeState) -> Optional[str]:
    service = select_hb1_detail_service(metrics, state)
    if not service:
        return None
    service_key = service.upper()
    if service_key == "SAB":
        fingerprint = json.dumps(
            {
                "state": _metric_text(metrics.get("SABSTATUS")),
                "title": _hb1_sab_title(metrics),
                "queue": _metric_text(metrics.get("SABQCOUNT")),
                "history": _metric_text(metrics.get("SABHCOUNT")),
                "warn": _metric_text(metrics.get("SABWARN")),
                "speed": _metric_text(metrics.get("SABSPEEDMB")),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        revision = _hb1_service_revision(state, service_key, fingerprint)
        return build_hb1_frame(
            "DET",
            _next_hb1_seq(state),
            SVC=service_key,
            REV=revision,
            STATE=metrics.get("SABSTATUS"),
            T1=_hb1_sab_title(metrics),
            N1=metrics.get("SABQCOUNT"),
            N2=metrics.get("SABHCOUNT"),
            N3=metrics.get("SABWARN"),
            SPD=metrics.get("SABSPEEDMB"),
            PWR=metrics.get("POWER"),
        )
    if service_key == "PLEX":
        fingerprint = json.dumps(
            {
                "count": _metric_text(metrics.get("PLEXCOUNT")),
                "state": _metric_text(metrics.get("PLEXSTATE")),
                "title": _metric_text(metrics.get("PLEXTITLE")),
                "subtitle": _metric_text(metrics.get("PLEXSUB")),
                "time": _metric_text(metrics.get("PLEXTIME")),
                "progress": _metric_text(metrics.get("PLEXPROG")),
                "art": _metric_text(metrics.get("PLEXARTVER")),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        revision = _hb1_service_revision(state, service_key, fingerprint)
        return build_hb1_frame(
            "DET",
            _next_hb1_seq(state),
            SVC=service_key,
            REV=revision,
            STATE=metrics.get("PLEXSTATE"),
            T1=metrics.get("PLEXTITLE"),
            T2=metrics.get("PLEXSUB"),
            TIME=metrics.get("PLEXTIME"),
            P1=metrics.get("PLEXPROG"),
            N1=metrics.get("PLEXCOUNT"),
            A1=metrics.get("PLEXARTVER"),
            PWR=metrics.get("POWER"),
        )
    if service_key == "JELLY":
        fingerprint = json.dumps(
            {
                "count": _metric_text(metrics.get("JELLYCOUNT")),
                "state": _metric_text(metrics.get("JELLYSTATE")),
                "title": _metric_text(metrics.get("JELLYTITLE")),
                "subtitle": _metric_text(metrics.get("JELLYSUB")),
                "time": _metric_text(metrics.get("JELLYTIME")),
                "progress": _metric_text(metrics.get("JELLYPROG")),
                "art": _metric_text(metrics.get("JELLYARTVER")),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        revision = _hb1_service_revision(state, service_key, fingerprint)
        return build_hb1_frame(
            "DET",
            _next_hb1_seq(state),
            SVC=service_key,
            REV=revision,
            STATE=metrics.get("JELLYSTATE"),
            T1=metrics.get("JELLYTITLE"),
            T2=metrics.get("JELLYSUB"),
            TIME=metrics.get("JELLYTIME"),
            P1=metrics.get("JELLYPROG"),
            N1=metrics.get("JELLYCOUNT"),
            A1=metrics.get("JELLYARTVER"),
            PWR=metrics.get("POWER"),
        )
    if service_key == "PIHOLE":
        fingerprint = json.dumps(
            {
                "state": _metric_text(metrics.get("PIHOLEBLOCK")),
                "queries": _metric_text(metrics.get("PIHOLEQUERIES")),
                "blocked": _metric_text(metrics.get("PIHOLEBLOCKED")),
                "pct": _metric_text(metrics.get("PIHOLEPCT")),
                "clients": _metric_text(metrics.get("PIHOLECLIENTS")),
                "domains": _metric_text(metrics.get("PIHOLEDOMAINS")),
                "cached": _metric_text(metrics.get("PIHOLECACHED")),
                "forwarded": _metric_text(metrics.get("PIHOLEFWD")),
                "version": _metric_text(metrics.get("PIHOLEVER")),
                "ctrl": _metric_text(metrics.get("PIHOLECTRL")),
                "action": _metric_text(metrics.get("PIHOLECTRLACTION")),
                "text": _metric_text(metrics.get("PIHOLECTRLTEXT")),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        revision = _hb1_service_revision(state, service_key, fingerprint)
        return build_hb1_frame(
            "DET",
            _next_hb1_seq(state),
            SVC=service_key,
            REV=revision,
            STATE=metrics.get("PIHOLEBLOCK"),
            N1=metrics.get("PIHOLEQUERIES"),
            N2=metrics.get("PIHOLEBLOCKED"),
            P1=metrics.get("PIHOLEPCT"),
            N3=metrics.get("PIHOLECLIENTS"),
            N4=metrics.get("PIHOLEDOMAINS"),
            N5=metrics.get("PIHOLECACHED"),
            N6=metrics.get("PIHOLEFWD"),
            T1=metrics.get("PIHOLEVER"),
            C1=metrics.get("PIHOLECTRL"),
            T2=metrics.get("PIHOLECTRLACTION"),
            T3=metrics.get("PIHOLECTRLTEXT"),
            PWR=metrics.get("POWER"),
        )
    return None


def build_hb1_frames(metric_snapshot: Dict[str, Any], state: RuntimeState) -> tuple[str, ...]:
    metrics = metric_snapshot if isinstance(metric_snapshot, dict) else {}
    frames = [
        # HELLO carries the media base URL the ESP needs for artwork downloads.
        build_hb1_hello_frame(metrics, state),
        build_hb1_sys_frame(metrics, state),
        build_hb1_work_frame(metrics, state),
        build_hb1_svcs_frame(metrics, state),
    ]
    detail = build_hb1_detail_frame(metrics, state)
    if detail:
        frames.append(detail)
    return tuple(frames)


def build_runtime_metric_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    integration_status: Dict[str, Dict[str, Any]],
    *,
    homeassistant_mode: bool,
) -> Dict[str, str]:
    zimaos_mode = str(os.environ.get("ESP_HOST_BRIDGE_PLATFORM_MODE", "") or "").strip().lower() == "zimaos"
    state.ha_token_present = bool(SUPERVISOR_TOKEN)
    state.integration_health = integration_health_snapshot(integration_status)

    host_status = integration_status.get("host") or {}
    host_metrics = dict(host_status.get("metrics") or {})
    cpu_pct = float(safe_float(host_metrics.get("cpu_pct"), 0.0) or 0.0)
    mem_pct = float(safe_float(host_metrics.get("mem_pct"), 0.0) or 0.0)
    uptime_s = float(safe_float(host_metrics.get("uptime_s"), 0.0) or 0.0)
    cpu_temp = float(safe_float(host_metrics.get("cpu_temp_c"), 0.0) or 0.0)
    cpu_temp_available = bool(host_metrics.get("cpu_temp_available"))
    disk_temp_available = bool(host_metrics.get("disk_temp_available"))
    gpu_enabled = bool(host_metrics.get("gpu_enabled", not bool(getattr(args, "disable_gpu_polling", False))))
    fan_available = bool(host_metrics.get("fan_available"))
    gpu_available = bool(host_metrics.get("gpu_available"))
    state.active_iface = str(host_metrics.get("active_iface") or state.active_iface or "")
    selected_iface = str(getattr(args, "iface", "") or "").strip()
    preferred_wol_iface = selected_iface or state.active_iface or ""
    state.active_wol_mac = _iface_mac_address(preferred_wol_iface) or _iface_mac_address(state.active_iface) or state.active_wol_mac or ""
    state.active_disk = str(host_metrics.get("active_disk") or state.active_disk or "")
    state.active_cpu_temp_sensor = str(host_metrics.get("active_cpu_temp_sensor") or getattr(state, "active_cpu_temp_sensor", "") or "")
    state.active_gpu_sensor = str(host_metrics.get("active_gpu_sensor") or getattr(state, "active_gpu_sensor", "") or "")
    state.active_fan_sensor = str(host_metrics.get("active_fan_sensor") or getattr(state, "active_fan_sensor", "") or "")
    rx_kbps = float(safe_float(host_metrics.get("rx_kbps"), 0.0) or 0.0)
    tx_kbps = float(safe_float(host_metrics.get("tx_kbps"), 0.0) or 0.0)
    disk_r_kbs = float(safe_float(host_metrics.get("disk_r_kbs"), 0.0) or 0.0)
    disk_w_kbs = float(safe_float(host_metrics.get("disk_w_kbs"), 0.0) or 0.0)
    state.disk_temp_c = float(safe_float(host_metrics.get("disk_temp_c"), 0.0) or 0.0)
    state.disk_usage_pct = float(safe_float(host_metrics.get("disk_usage_pct"), 0.0) or 0.0)
    state.fan_rpm = float(safe_float(host_metrics.get("fan_rpm"), 0.0) or 0.0)
    state.gpu_temp_c = safe_float(host_metrics.get("gpu_temp_c"), None)
    state.gpu_util_pct = safe_float(host_metrics.get("gpu_util_pct"), None)
    state.gpu_mem_pct = safe_float(host_metrics.get("gpu_mem_pct"), None)

    docker_status = integration_status.get("docker") or {}
    docker_enabled = bool(docker_status.get("enabled", not bool(getattr(args, "disable_docker_polling", False))))
    docker_counts = dict(docker_status.get("counts") or {"running": 0, "stopped": 0, "unhealthy": 0})
    docker_compact = str(docker_status.get("compact") or "")
    state.ha_addons_api_ok = docker_status.get("api_ok")

    vm_status = integration_status.get("vms") or {}
    vm_enabled = bool(vm_status.get("enabled", not bool(getattr(args, "disable_vm_polling", False))))
    vm_counts = dict(vm_status.get("counts") or {"running": 0, "stopped": 0, "paused": 0, "other": 0})
    vm_compact = str(vm_status.get("compact") or "-")
    state.ha_integrations_api_ok = vm_status.get("api_ok")

    zimaos_status = integration_status.get("zimaos") or {}
    zimaos_bundle = dict(zimaos_status.get("bundle") or {}) if isinstance(zimaos_status.get("bundle"), dict) else {}
    zimaos_system = dict(zimaos_bundle.get("system") or {}) if isinstance(zimaos_bundle.get("system"), dict) else {}
    zimaos_storage = dict(zimaos_bundle.get("storage") or {}) if isinstance(zimaos_bundle.get("storage"), dict) else {}
    zimaos_interfaces = zimaos_system.get("interfaces") if isinstance(zimaos_system, dict) else []
    zimaos_primary_iface = ""
    if isinstance(zimaos_interfaces, list):
        for row in zimaos_interfaces:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("netcard") or "").strip()
            if name:
                zimaos_primary_iface = name
                break
    if zimaos_mode:
        zimaos_disk_temp = get_zimaos_disk_temp_c(zimaos_bundle)
        zimaos_usage_pct = get_zimaos_storage_usage_pct(zimaos_bundle)
        if zimaos_disk_temp is not None:
            state.disk_temp_c = float(zimaos_disk_temp)
            disk_temp_available = True
        if zimaos_usage_pct is not None:
            state.disk_usage_pct = float(zimaos_usage_pct)
    zimaos_storages = zimaos_storage.get("storages")
    zimaos_storage_count = len([row for row in zimaos_storages if isinstance(row, dict)]) if isinstance(zimaos_storages, list) else None
    zimaos_disk_payload = zimaos_storage.get("disk")
    zimaos_disk_rows = zimaos_disk_payload.get("data") if isinstance(zimaos_disk_payload, dict) else zimaos_disk_payload if isinstance(zimaos_disk_payload, list) else None
    zimaos_disk_count = len([row for row in zimaos_disk_rows if isinstance(row, dict)]) if isinstance(zimaos_disk_rows, list) else None
    zimaos_raid_payload = zimaos_storage.get("raid")
    zimaos_raid_rows = zimaos_raid_payload.get("data") if isinstance(zimaos_raid_payload, dict) else zimaos_raid_payload if isinstance(zimaos_raid_payload, list) else None
    zimaos_raid_count = len([row for row in zimaos_raid_rows if isinstance(row, dict)]) if isinstance(zimaos_raid_rows, list) else None

    activity_status = integration_status.get("activity") or {}
    activity_enabled = bool(
        activity_status.get("enabled", homeassistant_mode and not bool(getattr(args, "disable_activity_polling", False)))
    )
    activity_compact = str(activity_status.get("compact") or "-")
    activity_api_ok = activity_status.get("api_ok")

    sab_status = integration_status.get("sabnzbd") or {}
    sab_enabled = bool(
        sab_status.get(
            "enabled",
            not bool(getattr(args, "disable_sab_polling", False))
            and bool(str(getattr(args, "sab_url", "") or "").strip())
            and bool(str(getattr(args, "sab_api_key", "") or "").strip()),
        )
    )
    sab_counts = dict(sab_status.get("counts") or {"queue": 0, "history": 0, "warnings": 0})
    sab_status_text = str(sab_status.get("status_text") or "Idle")
    sab_speed_mb_s = float(safe_float(sab_status.get("speed_mb_s"), 0.0) or 0.0)
    sab_queue = str(sab_status.get("compact_queue") or "-")
    sab_history = str(sab_status.get("compact_history") or "-")

    pihole_status = integration_status.get("pihole") or {}
    pihole_enabled = bool(
        pihole_status.get(
            "enabled",
            not bool(getattr(args, "disable_pihole_polling", False))
            and bool(str(getattr(args, "pihole_url", "") or "").strip())
            and bool(str(getattr(args, "pihole_app_password", "") or "").strip()),
        )
    )
    pihole_available_raw = dict(pihole_status.get("health") or {}).get("available")
    pihole_api = -1 if pihole_available_raw is None else (1 if pihole_available_raw else 0)
    pihole_blocking_enabled = pihole_status.get("blocking_enabled")
    pihole_control_ok = pihole_status.get("control_ok")
    pihole_control_action = str(pihole_status.get("control_action") or "").strip()
    pihole_control_text = str(pihole_status.get("control_text") or "").strip()
    pihole_queries_today = int(safe_float(pihole_status.get("queries_today"), 0.0) or 0.0)
    pihole_blocked_today = int(safe_float(pihole_status.get("blocked_today"), 0.0) or 0.0)
    pihole_percent_blocked = float(safe_float(pihole_status.get("percent_blocked"), 0.0) or 0.0)
    pihole_unique_clients = int(safe_float(pihole_status.get("unique_clients"), 0.0) or 0.0)
    pihole_domains_being_blocked = int(safe_float(pihole_status.get("domains_being_blocked"), 0.0) or 0.0)
    pihole_cached = int(safe_float(pihole_status.get("cached"), 0.0) or 0.0)
    pihole_forwarded = int(safe_float(pihole_status.get("forwarded"), 0.0) or 0.0)
    pihole_version = str(pihole_status.get("version") or "").strip()
    if pihole_blocking_enabled is True:
        pihole_block_bool = 1
        pihole_block_text = "Enabled"
    elif pihole_blocking_enabled is False:
        pihole_block_bool = 0
        pihole_block_text = "Disabled"
    else:
        pihole_block_bool = -1
        pihole_block_text = "Unknown"
    if pihole_control_ok is True:
        pihole_ctrl = 1
    elif pihole_control_ok is False:
        pihole_ctrl = 0
    else:
        pihole_ctrl = -1

    plex_status = integration_status.get("plex") or {}
    plex_enabled = bool(
        plex_status.get(
            "enabled",
            not bool(getattr(args, "disable_plex_polling", False))
            and bool(str(getattr(args, "plex_url", "") or "").strip())
            and bool(str(getattr(args, "plex_token", "") or "").strip()),
        )
    )
    plex_count = int(safe_float(plex_status.get("session_count"), 0.0) or 0.0)
    plex_state = str(plex_status.get("state_text") or "Idle").strip() or "Idle"
    plex_title = str(plex_status.get("title") or "").strip()
    plex_subtitle = str(plex_status.get("subtitle") or "").strip()
    plex_time = str(plex_status.get("time_text") or "").strip()
    plex_progress = int(safe_float(plex_status.get("progress_pct"), 0.0) or 0.0)
    plex_art = str(plex_status.get("art_path") or "").strip()
    plex_art_version = str(plex_status.get("art_version") or "idle").strip() or "idle"

    jellyfin_status = integration_status.get("jellyfin") or {}
    jellyfin_enabled = bool(
        jellyfin_status.get(
            "enabled",
            not bool(getattr(args, "disable_jellyfin_polling", False))
            and bool(str(getattr(args, "jellyfin_url", "") or "").strip())
            and bool(str(getattr(args, "jellyfin_token", "") or "").strip()),
        )
    )
    jellyfin_count = int(safe_float(jellyfin_status.get("session_count"), 0.0) or 0.0)
    jellyfin_state = str(jellyfin_status.get("state_text") or "Idle").strip() or "Idle"
    jellyfin_title = str(jellyfin_status.get("title") or "").strip()
    jellyfin_subtitle = str(jellyfin_status.get("subtitle") or "").strip()
    jellyfin_time = str(jellyfin_status.get("time_text") or "").strip()
    jellyfin_progress = int(safe_float(jellyfin_status.get("progress_pct"), 0.0) or 0.0)
    jellyfin_art = str(jellyfin_status.get("art_path") or "").strip()
    jellyfin_art_version = str(jellyfin_status.get("art_version") or "idle").strip() or "idle"

    unraid_status = integration_status.get("unraid") or {}
    unraid_array = dict(unraid_status.get("array") or {}) if isinstance(unraid_status.get("array"), dict) else {}
    unraid_capacity = dict(unraid_array.get("capacity") or {}) if isinstance(unraid_array.get("capacity"), dict) else {}
    unraid_capacity_disks = dict(unraid_capacity.get("disks") or {}) if isinstance(unraid_capacity.get("disks"), dict) else {}
    unraid_array_state = str(unraid_array.get("state") or "").strip()
    unraid_used = safe_float(unraid_capacity_disks.get("used"), None)
    unraid_total = safe_float(unraid_capacity_disks.get("total"), None)
    unraid_array_pct = ""
    if unraid_used is not None and unraid_total is not None and float(unraid_total) > 0.0:
        unraid_array_pct = f"{max(0.0, min(100.0, (float(unraid_used) * 100.0) / float(unraid_total))):.1f}"
    unraid_api = -1 if unraid_status.get("api_ok") is None else (1 if unraid_status.get("api_ok") else 0)

    ha_docker_api = -1 if state.ha_addons_api_ok is None else (1 if state.ha_addons_api_ok else 0)
    ha_vms_api = -1 if state.ha_integrations_api_ok is None else (1 if state.ha_integrations_api_ok else 0)
    act_api = -1 if activity_api_ok is None else (1 if activity_api_ok else 0)

    metric_snapshot = {
        "CPU": f"{cpu_pct:.1f}",
        "TEMP": f"{cpu_temp:.1f}",
        "MEM": f"{mem_pct:.1f}",
        "UP": str(int(uptime_s)),
        "RX": f"{rx_kbps:.0f}",
        "TX": f"{tx_kbps:.0f}",
        "IFACE": _metric_text(state.active_iface or ""),
        "WOLMAC": _metric_text(state.active_wol_mac or ""),
        "ACTIVE_DISK": _metric_text(state.active_disk or ""),
        "ACTIVE_CPU_TEMP_SENSOR": _metric_text(getattr(state, "active_cpu_temp_sensor", "") or ""),
        "ACTIVE_GPU_SENSOR": _metric_text(getattr(state, "active_gpu_sensor", "") or ""),
        "ACTIVE_FAN_SENSOR": _metric_text(getattr(state, "active_fan_sensor", "") or ""),
        "TEMPAV": "1" if cpu_temp_available else "0",
        "ZIMA": "1" if is_zimaos_plugin_mode() else "0",
        "UNRAID": "1" if is_unraid_plugin_mode() else "0",
        "HAMODE": "1" if homeassistant_mode else "0",
        "HATOKEN": "1" if state.ha_token_present else "0",
        "HADOCKAPI": str(ha_docker_api),
        "HAVMSAPI": str(ha_vms_api),
        "UNRAIDAPI": str(unraid_api),
        "UNARRAYSTATE": _metric_text(unraid_array_state),
        "UNARRAYPCT": _metric_text(unraid_array_pct),
        "GPUEN": "1" if gpu_enabled else "0",
        "DOCKEREN": "1" if docker_enabled else "0",
        "VMSEN": "1" if vm_enabled else "0",
        "ADDONSEN": "1" if docker_enabled else "0",
        "INTEGRATIONSEN": "1" if vm_enabled else "0",
        "ACTEN": "1" if activity_enabled else "0",
        "SABEN": "1" if sab_enabled else "0",
        "PIHOLEEN": "1" if pihole_enabled else "0",
        "PIHOLEAPI": str(pihole_api),
        "PIHOLEBLOCK": _metric_text(pihole_block_text),
        "PIHOLEBLOCKBOOL": str(pihole_block_bool),
        "PIHOLECTRL": str(pihole_ctrl),
        "PIHOLECTRLACTION": _metric_text(pihole_control_action),
        "PIHOLECTRLTEXT": _metric_text(pihole_control_text),
        "PIHOLEQUERIES": str(max(0, pihole_queries_today)),
        "PIHOLEBLOCKED": str(max(0, pihole_blocked_today)),
        "PIHOLEPCT": f"{max(0.0, pihole_percent_blocked):.1f}",
        "PIHOLECLIENTS": str(max(0, pihole_unique_clients)),
        "PIHOLEDOMAINS": str(max(0, pihole_domains_being_blocked)),
        "PIHOLECACHED": str(max(0, pihole_cached)),
        "PIHOLEFWD": str(max(0, pihole_forwarded)),
        "PIHOLEVER": _metric_text(pihole_version),
        "PLEXEN": "1" if plex_enabled else "0",
        "JELLYEN": "1" if jellyfin_enabled else "0",
        "DISK": f"{state.disk_temp_c:.1f}",
        "DISKPCT": f"{state.disk_usage_pct:.1f}",
        "DISKR": f"{disk_r_kbs:.0f}",
        "DISKW": f"{disk_w_kbs:.0f}",
        "FAN": f"{state.fan_rpm:.0f}",
        "DISKTAV": "1" if disk_temp_available else "0",
        "FANAV": "1" if fan_available else "0",
        "GPUT": f"{float(state.gpu_temp_c):.1f}" if state.gpu_temp_c is not None else "",
        "GPUU": f"{float(state.gpu_util_pct):.0f}" if state.gpu_util_pct is not None else "",
        "GPUVM": f"{float(state.gpu_mem_pct):.0f}" if state.gpu_mem_pct is not None else "",
        "GPUAV": "1" if gpu_available else "0",
        "DOCKRUN": str(int(docker_counts.get("running", 0))),
        "DOCKSTOP": str(int(docker_counts.get("stopped", 0))),
        "DOCKUNH": str(int(docker_counts.get("unhealthy", 0))),
        "DOCKER": docker_compact,
        "ADDONSRUN": str(int(docker_counts.get("running", 0))),
        "ADDONSSTOP": str(int(docker_counts.get("stopped", 0))),
        "ADDONSISSUE": str(int(docker_counts.get("unhealthy", 0))),
        "ADDONS": docker_compact,
        "VMSRUN": str(int(vm_counts.get("running", 0))),
        "VMSSTOP": str(int(vm_counts.get("stopped", 0))),
        "VMSPAUSE": str(int(vm_counts.get("paused", 0))),
        "VMSOTHER": str(int(vm_counts.get("other", 0))),
        "VMS": vm_compact,
        "INTEGRATIONSRUN": str(int(vm_counts.get("running", 0))),
        "INTEGRATIONSSTOP": str(int(vm_counts.get("stopped", 0))),
        "INTEGRATIONSPAUSE": str(int(vm_counts.get("paused", 0))),
        "INTEGRATIONSOTHER": str(int(vm_counts.get("other", 0))),
        "INTEGRATIONS": vm_compact,
        "ZIMAOS_BUNDLE": json.dumps(
            {
                "system": zimaos_bundle.get("system") or {},
                "storage": zimaos_bundle.get("storage") or {},
            },
            separators=(",", ":"),
        ) if zimaos_bundle else "",
        "ZSTORAGES": str(int(zimaos_storage_count)) if zimaos_storage_count is not None else "",
        "ZDISKS": str(int(zimaos_disk_count)) if zimaos_disk_count is not None else "",
        "ZRAIDS": str(int(zimaos_raid_count)) if zimaos_raid_count is not None else "",
        "ACTAPI": str(act_api),
        "ACTIVITY": activity_compact,
        "SABSTATUS": _metric_text(sab_status_text),
        "SABSPEEDMB": f"{sab_speed_mb_s:.1f}",
        "SABQCOUNT": str(int(sab_counts.get("queue", 0))),
        "SABHCOUNT": str(int(sab_counts.get("history", 0))),
        "SABWARN": str(int(sab_counts.get("warnings", 0))),
        "SABQUEUE": sab_queue,
        "SABHIST": sab_history,
        "PLEXCOUNT": str(max(0, plex_count)),
        "PLEXSTATE": _metric_text(plex_state),
        "PLEXTITLE": _metric_text(plex_title),
        "PLEXSUB": _metric_text(plex_subtitle),
        "PLEXTIME": _metric_text(plex_time),
        "PLEXPROG": str(max(0, min(100, plex_progress))),
        "PLEXART": _metric_text(plex_art),
        "PLEXARTVER": _metric_text(plex_art_version),
        "JELLYCOUNT": str(max(0, jellyfin_count)),
        "JELLYSTATE": _metric_text(jellyfin_state),
        "JELLYTITLE": _metric_text(jellyfin_title),
        "JELLYSUB": _metric_text(jellyfin_subtitle),
        "JELLYTIME": _metric_text(jellyfin_time),
        "JELLYPROG": str(max(0, min(100, jellyfin_progress))),
        "JELLYART": _metric_text(jellyfin_art),
        "JELLYARTVER": _metric_text(jellyfin_art_version),
        "POWER": "RUNNING",
    }
    return metric_snapshot


def build_usb_status_frames(metric_snapshot: Dict[str, Any], state: Optional[RuntimeState] = None) -> tuple[str, ...]:
    metrics = metric_snapshot if isinstance(metric_snapshot, dict) else {}
    homeassistant_mode = _metric_text(metrics.get("HAMODE")) == "1"
    hb1_device = state is not None and state.hb1_proto_seen
    if homeassistant_mode and not hb1_device:
        return (
            (
                f"CPU={_metric_text(metrics.get('CPU'))},"
                f"TEMP={_metric_text(metrics.get('TEMP'))},"
                f"MEM={_metric_text(metrics.get('MEM'))},"
                f"UP={_metric_text(metrics.get('UP'))},"
                f"RX={_metric_text(metrics.get('RX'))},"
                f"TX={_metric_text(metrics.get('TX'))},"
                f"IFACE={_metric_text(metrics.get('IFACE'))},"
                f"WOLMAC={_metric_text(metrics.get('WOLMAC'))},"
                f"TEMPAV={_metric_text(metrics.get('TEMPAV'))},"
                f"ZIMA={_metric_text(metrics.get('ZIMA'))},"
                f"HAMODE={_metric_text(metrics.get('HAMODE'))},"
                f"HATOKEN={_metric_text(metrics.get('HATOKEN'))},"
                f"HADOCKAPI={_metric_text(metrics.get('HADOCKAPI'))},"
                f"HAVMSAPI={_metric_text(metrics.get('HAVMSAPI'))},"
                f"ADDONSEN={_metric_text(metrics.get('ADDONSEN'))},"
                f"INTEGRATIONSEN={_metric_text(metrics.get('INTEGRATIONSEN'))},"
                f"ACTEN={_metric_text(metrics.get('ACTEN'))},"
                f"ACTAPI={_metric_text(metrics.get('ACTAPI'))},"
                f"GPUEN={_metric_text(metrics.get('GPUEN'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
            (
                f"DISK={_metric_text(metrics.get('DISK'))},"
                f"DISKPCT={_metric_text(metrics.get('DISKPCT'))},"
                f"DISKR={_metric_text(metrics.get('DISKR'))},"
                f"DISKW={_metric_text(metrics.get('DISKW'))},"
                f"FAN={_metric_text(metrics.get('FAN'))},"
                f"DISKTAV={_metric_text(metrics.get('DISKTAV'))},"
                f"FANAV={_metric_text(metrics.get('FANAV'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
            (
                f"GPUT={_metric_text(metrics.get('GPUT'))},"
                f"GPUU={_metric_text(metrics.get('GPUU'))},"
                f"GPUVM={_metric_text(metrics.get('GPUVM'))},"
                f"GPUAV={_metric_text(metrics.get('GPUAV'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
            (
                f"ADDONSRUN={_metric_text(metrics.get('ADDONSRUN'))},"
                f"ADDONSSTOP={_metric_text(metrics.get('ADDONSSTOP'))},"
                f"ADDONSISSUE={_metric_text(metrics.get('ADDONSISSUE'))},"
                f"ADDONS={_metric_text(metrics.get('ADDONS'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
            (
                f"INTEGRATIONSRUN={_metric_text(metrics.get('INTEGRATIONSRUN'))},"
                f"INTEGRATIONSSTOP={_metric_text(metrics.get('INTEGRATIONSSTOP'))},"
                f"INTEGRATIONSPAUSE={_metric_text(metrics.get('INTEGRATIONSPAUSE'))},"
                f"INTEGRATIONSOTHER={_metric_text(metrics.get('INTEGRATIONSOTHER'))},"
                f"INTEGRATIONS={_metric_text(metrics.get('INTEGRATIONS'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
            (
                f"ACTIVITY={_metric_text(metrics.get('ACTIVITY'))},"
                f"POWER={_metric_text(metrics.get('POWER'))}\n"
            ),
        )
    legacy_frames_list = [
        (
            f"CPU={_usb_text(metrics.get('CPU'))},"
            f"TEMP={_usb_text(metrics.get('TEMP'))},"
            f"MEM={_usb_text(metrics.get('MEM'))},"
            f"UP={_usb_text(metrics.get('UP'))},"
            f"RX={_usb_text(metrics.get('RX'))},"
            f"TX={_usb_text(metrics.get('TX'))},"
            f"IFACE={_usb_text(metrics.get('IFACE'))},"
            f"WOLMAC={_usb_text(metrics.get('WOLMAC'))},"
            f"TEMPAV={_usb_text(metrics.get('TEMPAV'))},"
            f"ZIMA={_usb_text(metrics.get('ZIMA'))},"
            f"HAMODE={_usb_text(metrics.get('HAMODE'))},"
            f"HATOKEN={_usb_text(metrics.get('HATOKEN'))},"
            f"HADOCKAPI={_usb_text(metrics.get('HADOCKAPI'))},"
            f"HAVMSAPI={_usb_text(metrics.get('HAVMSAPI'))},"
            f"GPUEN={_usb_text(metrics.get('GPUEN'))},"
            f"DOCKEREN={_usb_text(metrics.get('DOCKEREN'))},"
            f"VMSEN={_usb_text(metrics.get('VMSEN'))},"
            f"POWER={_usb_text(metrics.get('POWER'))}\n"
        ),
        (
            f"DISK={_usb_text(metrics.get('DISK'))},"
            f"DISKPCT={_usb_text(metrics.get('DISKPCT'))},"
            f"DISKR={_usb_text(metrics.get('DISKR'))},"
            f"DISKW={_usb_text(metrics.get('DISKW'))},"
            f"FAN={_usb_text(metrics.get('FAN'))},"
            f"DISKTAV={_usb_text(metrics.get('DISKTAV'))},"
            f"FANAV={_usb_text(metrics.get('FANAV'))},"
            f"POWER={_usb_text(metrics.get('POWER'))}\n"
        ),
        (
            f"GPUT={_usb_text(metrics.get('GPUT'))},"
            f"GPUU={_usb_text(metrics.get('GPUU'))},"
            f"GPUVM={_usb_text(metrics.get('GPUVM'))},"
            f"GPUAV={_usb_text(metrics.get('GPUAV'))},"
            f"POWER={_usb_text(metrics.get('POWER'))}\n"
        ),
        (
            f"DOCKRUN={_usb_text(metrics.get('DOCKRUN'))},"
            f"DOCKSTOP={_usb_text(metrics.get('DOCKSTOP'))},"
            f"DOCKUNH={_usb_text(metrics.get('DOCKUNH'))},"
            f"DOCKER={_usb_text(metrics.get('DOCKER'))},"
            f"POWER={_usb_text(metrics.get('POWER'))}\n"
        ),
        (
            f"VMSRUN={_usb_text(metrics.get('VMSRUN'))},"
            f"VMSSTOP={_usb_text(metrics.get('VMSSTOP'))},"
            f"VMSPAUSE={_usb_text(metrics.get('VMSPAUSE'))},"
            f"VMSOTHER={_usb_text(metrics.get('VMSOTHER'))},"
            f"VMS={_usb_text(metrics.get('VMS'))},"
            f"POWER={_usb_text(metrics.get('POWER'))}\n"
        ),
    ]
    if not hb1_device:
        legacy_frames_list.append(
            (
                f"PIHOLEEN={_usb_text(metrics.get('PIHOLEEN'))},"
                f"PIHOLEAPI={_usb_text(metrics.get('PIHOLEAPI'))},"
                f"PIHOLEBLOCK={_usb_text(metrics.get('PIHOLEBLOCK'))},"
                f"PIHOLEBLOCKBOOL={_usb_text(metrics.get('PIHOLEBLOCKBOOL'))},"
                f"PIHOLECTRL={_usb_text(metrics.get('PIHOLECTRL'))},"
                f"PIHOLECTRLACTION={_usb_text(metrics.get('PIHOLECTRLACTION'))},"
                f"PIHOLECTRLTEXT={_usb_text(metrics.get('PIHOLECTRLTEXT'))},"
                f"PIHOLEQUERIES={_usb_text(metrics.get('PIHOLEQUERIES'))},"
                f"PIHOLEBLOCKED={_usb_text(metrics.get('PIHOLEBLOCKED'))},"
                f"PIHOLEPCT={_usb_text(metrics.get('PIHOLEPCT'))},"
                f"PIHOLECLIENTS={_usb_text(metrics.get('PIHOLECLIENTS'))},"
                f"PIHOLEDOMAINS={_usb_text(metrics.get('PIHOLEDOMAINS'))},"
                f"PIHOLECACHED={_usb_text(metrics.get('PIHOLECACHED'))},"
                f"PIHOLEFWD={_usb_text(metrics.get('PIHOLEFWD'))},"
                f"PIHOLEVER={_usb_text(metrics.get('PIHOLEVER'))},"
                f"POWER={_usb_text(metrics.get('POWER'))}\n"
            ),
        )
    if not hb1_device:
        legacy_frames_list.insert(
            5,
            (
                f"SABEN={_usb_text(metrics.get('SABEN'))},"
                f"SABSTATUS={_usb_text(metrics.get('SABSTATUS'))},"
                f"SABSPEEDMB={_usb_text(metrics.get('SABSPEEDMB'))},"
                f"SABQCOUNT={_usb_text(metrics.get('SABQCOUNT'))},"
                f"SABHCOUNT={_usb_text(metrics.get('SABHCOUNT'))},"
                f"SABWARN={_usb_text(metrics.get('SABWARN'))},"
                f"SABQUEUE={_usb_text(metrics.get('SABQUEUE'))},"
                f"SABHIST={_usb_text(metrics.get('SABHIST'))},"
                f"POWER={_usb_text(metrics.get('POWER'))}\n"
            ),
        )
    if not hb1_device:
        legacy_frames_list.append(
            (
                f"PLEXEN={_usb_text(metrics.get('PLEXEN'))},"
                f"PLEXCOUNT={_usb_text(metrics.get('PLEXCOUNT'))},"
                f"PLEXSTATE={_usb_text(metrics.get('PLEXSTATE'))},"
                f"PLEXTITLE={_usb_text(metrics.get('PLEXTITLE'))},"
                f"PLEXSUB={_usb_text(metrics.get('PLEXSUB'))},"
                f"PLEXTIME={_usb_text(metrics.get('PLEXTIME'))},"
                f"PLEXPROG={_usb_text(metrics.get('PLEXPROG'))},"
                f"PLEXARTVER={_usb_text(metrics.get('PLEXARTVER'))},"
                f"POWER={_usb_text(metrics.get('POWER'))}\n"
            ),
        )
    if not hb1_device:
        legacy_frames_list.append(
            (
                f"JELLYEN={_usb_text(metrics.get('JELLYEN'))},"
                f"JELLYCOUNT={_usb_text(metrics.get('JELLYCOUNT'))},"
                f"JELLYSTATE={_usb_text(metrics.get('JELLYSTATE'))},"
                f"JELLYTITLE={_usb_text(metrics.get('JELLYTITLE'))},"
                f"JELLYSUB={_usb_text(metrics.get('JELLYSUB'))},"
                f"JELLYTIME={_usb_text(metrics.get('JELLYTIME'))},"
                f"JELLYPROG={_usb_text(metrics.get('JELLYPROG'))},"
                f"JELLYARTVER={_usb_text(metrics.get('JELLYARTVER'))},"
                f"POWER={_usb_text(metrics.get('POWER'))}\n"
            ),
        )
    if hb1_device:
        return build_hb1_frames(metrics, state)
    if state is not None:
        return (build_hb1_hello_frame(metrics, state), *tuple(legacy_frames_list))
    return tuple(legacy_frames_list)


def _metric_keys_from_usb_frames(usb_frames: tuple[str, ...]) -> set[str]:
    keys: set[str] = set()
    for frame in usb_frames:
        for part in str(frame or "").strip().split(","):
            if "=" not in part:
                continue
            key, _value = part.split("=", 1)
            key = key.strip().upper()
            if key:
                keys.add(key)
    return keys


def build_browser_only_metric_snapshot(
    metric_snapshot: Dict[str, Any],
    usb_frames: tuple[str, ...],
) -> Dict[str, str]:
    usb_keys = _metric_keys_from_usb_frames(usb_frames)
    return {
        str(key).strip().upper(): _metric_text(value)
        for key, value in dict(metric_snapshot or {}).items()
        if str(key).strip().upper() and str(key).strip().upper() not in usb_keys
    }


def build_runtime_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    *,
    now: Optional[float] = None,
    homeassistant_mode: Optional[bool] = None,
) -> Dict[str, Any]:
    now_ts = time.time() if now is None else float(now)
    ha_mode = is_home_assistant_app_mode() if homeassistant_mode is None else bool(homeassistant_mode)
    integration_status = poll_integrations(
        PollContext(
            args=args,
            state=state,
            now=now_ts,
            homeassistant_mode=ha_mode,
        )
    )
    metric_snapshot = build_runtime_metric_snapshot(
        args,
        state,
        integration_status,
        homeassistant_mode=ha_mode,
    )
    return {
        "integration_status": integration_status,
        "integration_health": copy.deepcopy(state.integration_health),
        "metric_snapshot": metric_snapshot,
        "usb_frames": build_usb_status_frames(metric_snapshot, state),
    }


def build_browser_status_payload(
    status: Dict[str, Any],
    *,
    homeassistant_mode: bool,
    redact_mask: Optional[str] = None,
) -> Dict[str, Any]:
    payload = dict(status or {})
    comm_status = payload.get("comm_status") if isinstance(payload.get("comm_status"), dict) else {}
    esp_status = payload.get("esp_status") if isinstance(payload.get("esp_status"), dict) else {}
    cmd = payload.get("cmd")
    if redact_mask and isinstance(cmd, list):
        payload["cmd"] = redact_agent_command_args(cmd, redact_mask)
    if "agent_cmd" not in payload:
        payload["agent_cmd"] = payload.get("cmd")
    agent_cmd = payload.get("agent_cmd")
    if redact_mask and isinstance(agent_cmd, list):
        payload["agent_cmd"] = redact_agent_command_args(agent_cmd, redact_mask)
    last_metrics = payload.get("last_metrics", {})
    raw_integration_health = payload.get("integration_health", {})
    visible_integration_ids = {
        str(row.get("integration_id") or "").strip().lower()
        for row in integration_dashboard_snapshot(homeassistant_mode=homeassistant_mode)
        if str(row.get("integration_id") or "").strip()
    }
    if not is_unraid_plugin_mode():
        visible_integration_ids.discard("unraid")
    if not is_zimaos_plugin_mode():
        visible_integration_ids.discard("zimaos")
    integration_health = {
        key: value
        for key, value in (raw_integration_health.items() if isinstance(raw_integration_health, dict) else [])
        if str(key or "").strip().lower() in visible_integration_ids and isinstance(value, dict)
    }
    payload["integration_health"] = integration_health
    command_registry = [
        row for row in list(payload.get("command_registry", []) or [])
        if not homeassistant_mode or bool((row or {}).get("homeassistant_enabled", True))
    ]
    payload["command_registry"] = command_registry
    payload["integration_dashboard"] = [
        row
        for row in integration_dashboard_snapshot(homeassistant_mode=homeassistant_mode)
        if str((row or {}).get("integration_id") or "").strip().lower() in visible_integration_ids
    ]
    payload["monitor_dashboard"] = monitor_dashboard_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["monitor_details"] = monitor_detail_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["monitor_detail_payloads"] = monitor_detail_payload_snapshot(
        last_metrics, homeassistant_mode=homeassistant_mode
    )
    payload["preview_ui"] = preview_ui_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["preview_cards"] = preview_cards_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["preview_action_groups"] = preview_action_groups_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["summary_bar"] = summary_bar_snapshot(
        homeassistant_mode=homeassistant_mode
    )
    payload["integration_overview"] = integration_overview_snapshot(
        integration_health,
        command_registry,
        homeassistant_mode=homeassistant_mode,
    )

    serial_connected = comm_status.get("serial_connected")
    if "serial_connected" not in payload:
        payload["serial_connected"] = serial_connected
    comm_status.setdefault("connected", serial_connected)

    ready_text = payload["integration_overview"].get("ready_text")
    if "ready_text" not in payload:
        payload["ready_text"] = ready_text
    comm_status.setdefault("ready_text", ready_text)

    wifi_ip = esp_status.get("wifi_ip")
    if "wifi_ip" not in payload:
        payload["wifi_ip"] = wifi_ip

    esp_status.setdefault("serial_connected", payload.get("serial_connected"))
    esp_status.setdefault("ready_text", payload.get("ready_text"))

    if comm_status:
        payload["comm_status"] = comm_status
    if esp_status:
        payload["esp_status"] = esp_status
    return payload


def maybe_build_integration_health_line(state: RuntimeState, now: float) -> Optional[str]:
    if not state.integration_health:
        return None
    try:
        payload = json.dumps(state.integration_health, sort_keys=True, separators=(",", ":"))
        compare_rows: Dict[str, Dict[str, Any]] = {}
        for key, value in state.integration_health.items():
            if not isinstance(value, dict):
                continue
            row = dict(value)
            row.pop("last_refresh_ts", None)
            row.pop("last_success_ts", None)
            row.pop("last_error_ts", None)
            compare_rows[str(key)] = row
        compare_payload = json.dumps(compare_rows, sort_keys=True, separators=(",", ":"))
    except Exception:
        return None
    if (
        compare_payload == state.last_integration_health_payload
        and (now - float(state.last_integration_health_emit_ts or 0.0)) < INTEGRATION_HEALTH_LOG_MIN_INTERVAL_SECONDS
    ):
        return None
    state.last_integration_health_payload = compare_payload
    state.last_integration_health_emit_ts = now
    return f"INTEGRATION_HEALTH={payload}"


def maybe_build_browser_metrics_line(
    state: RuntimeState,
    metric_snapshot: Dict[str, Any],
    usb_frames: tuple[str, ...],
    now: float,
) -> Optional[str]:
    browser_metrics = build_browser_only_metric_snapshot(metric_snapshot, usb_frames)
    if not browser_metrics:
        return None
    try:
        payload = json.dumps(browser_metrics, sort_keys=True, separators=(",", ":"))
    except Exception:
        return None
    if (
        payload == state.last_browser_metrics_payload
        and (now - float(state.last_browser_metrics_emit_ts or 0.0)) < 5.0
    ):
        return None
    state.last_browser_metrics_payload = payload
    state.last_browser_metrics_emit_ts = now
    return f"BROWSER_METRICS={payload}"

def agent_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="esp-host-bridge agent")
    ap.add_argument(
        "--serial-port",
        default=None,
        help="Serial device path (auto-detect if omitted; set to NONE to run without USB serial I/O)",
    )
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--timeout", type=float, default=2.0)
    ap.add_argument("--poll-profile", choices=POLL_PROFILE_CHOICES, default=POLL_PROFILE_STANDARD)
    ap.add_argument("--iface", default=None, help="Network interface name, e.g. eth0")
    ap.add_argument("--docker-socket", default="/var/run/docker.sock", help="Docker Engine Unix socket path")
    ap.add_argument("--docker-interval", type=float, default=5.0, help="Docker refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-docker-polling", action="store_true", help="Disable Docker polling entirely")
    ap.add_argument("--virsh-binary", default="virsh", help="virsh executable path")
    ap.add_argument("--virsh-uri", default=None, help="Optional virsh connection URI, e.g. qemu:///system")
    ap.add_argument("--vm-interval", type=float, default=10.0, help="VM refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-vm-polling", action="store_true", help="Disable VM polling entirely")
    ap.add_argument("--unraid-api-url", default="http://127.0.0.1/graphql", help="Unraid GraphQL API URL")
    ap.add_argument("--unraid-api-key", default="", help="Unraid GraphQL x-api-key")
    ap.add_argument("--unraid-api-interval", type=float, default=5.0, help="Unraid API refresh interval in seconds (0 disables polling)")
    ap.add_argument("--enable-unraid-api", action="store_true", help="Enable Unraid GraphQL polling")
    ap.add_argument("--zimaos-api-url", default="http://127.0.0.1", help="ZimaOS API base URL")
    ap.add_argument("--zimaos-api-key", default="", help="ZimaOS API bearer/API key")
    ap.add_argument("--zimaos-api-interval", type=float, default=5.0, help="ZimaOS API refresh interval in seconds (0 disables polling)")
    ap.add_argument("--enable-zimaos-api", action="store_true", help="Enable ZimaOS API polling")
    ap.add_argument("--activity-interval", type=float, default=10.0, help="Activity refresh interval in seconds (0 disables polling)")
    ap.add_argument("--activity-limit", type=int, default=12, help="Maximum number of Home Assistant activity rows to keep")
    ap.add_argument("--activity-lookback-minutes", type=int, default=180, help="Home Assistant logbook lookback window in minutes")
    ap.add_argument("--disable-activity-polling", action="store_true", help="Disable Home Assistant activity polling entirely")
    ap.add_argument("--sab-url", default="", help="Base SABnzbd URL, for example http://host:8080/sabnzbd")
    ap.add_argument("--sab-api-key", default="", help="SABnzbd full API key")
    ap.add_argument("--sab-interval", type=float, default=10.0, help="SABnzbd refresh interval in seconds (0 disables polling)")
    ap.add_argument("--sab-history-limit", type=int, default=5, help="Maximum number of recent SABnzbd history rows to retain")
    ap.add_argument("--disable-sab-polling", action="store_true", help="Disable SABnzbd polling entirely")
    ap.add_argument("--pihole-url", default="", help="Base Pi-hole URL, for example http://host or http://host/admin")
    ap.add_argument("--pihole-app-password", default="", help="Pi-hole v6 application password")
    ap.add_argument("--pihole-interval", type=float, default=30.0, help="Pi-hole refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-pihole-polling", action="store_true", help="Disable Pi-hole polling entirely")
    ap.add_argument("--homeassistant-url", default="", help="Base Home Assistant URL, for example http://host:8123")
    ap.add_argument("--homeassistant-token", default="", help="Home Assistant long-lived access token")
    ap.add_argument("--homeassistant-interval", type=float, default=30.0, help="Home Assistant refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-homeassistant-polling", action="store_true", help="Disable Home Assistant polling entirely")
    ap.add_argument("--plex-url", default="", help="Base Plex URL, for example http://host:32400")
    ap.add_argument("--plex-token", default="", help="Plex API token for /status/sessions")
    ap.add_argument("--plex-interval", type=float, default=10.0, help="Plex refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-plex-polling", action="store_true", help="Disable Plex polling entirely")
    ap.add_argument("--jellyfin-url", default="", help="Base Jellyfin URL, for example http://host:8096")
    ap.add_argument("--jellyfin-token", default="", help="Jellyfin API token for /Sessions")
    ap.add_argument("--jellyfin-interval", type=float, default=10.0, help="Jellyfin refresh interval in seconds (0 disables polling)")
    ap.add_argument("--disable-jellyfin-polling", action="store_true", help="Disable Jellyfin polling entirely")
    ap.add_argument("--disable-gpu-polling", action="store_true", help="Disable GPU polling entirely")
    ap.add_argument("--disk-device", default=None, help="Disk device for throughput (e.g. /dev/nvme0n1 or sda)")
    ap.add_argument("--disk-temp-device", default=None, help="Disk device for temperature (e.g. /dev/nvme0n1)")
    ap.add_argument("--cpu-temp-sensor", default=None, help="Preferred CPU/core temperature sensor identifier")
    ap.add_argument("--gpu-sensor", default=None, help="Preferred GPU sensor identifier")
    ap.add_argument("--fan-sensor", default=None, help="Preferred fan sensor identifier")
    ap.add_argument(
        "--allow-host-cmds",
        action="store_true",
        help="Execute direct host power actions from USB CDC commands (shutdown/restart). Integration commands use their own handlers.",
    )
    ap.add_argument(
        "--host-cmd-use-sudo",
        action="store_true",
        help="Run host commands via sudo (requires sudoers rule)",
    )
    ap.add_argument("--shutdown-cmd", default=None, help="Custom host shutdown command")
    ap.add_argument("--restart-cmd", default=None, help="Custom host restart command")
    return ap

def run_agent(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    last_port = None
    state = RuntimeState()
    ser = None
    agent_lock: Optional[AgentProcessLock] = None
    next_serial_retry_at = 0.0
    next_sleep_probe_at = 0.0
    debug_mode = serial_io_bypassed(getattr(args, "serial_port", None))
    if debug_mode:
        logging.info("serial link disabled by configuration (serial bypass mode)")
    try:
        try:
            agent_lock = acquire_agent_process_lock(getattr(args, "serial_port", None))
        except RuntimeError as e:
            logging.error("%s", e)
            return 2
        while True:
            now = time.time()
            if ser is None and not debug_mode and now >= next_serial_retry_at:
                ser, last_port = try_open_serial_once(args.serial_port, args.baud, last_port=last_port)
                if ser is None:
                    next_serial_retry_at = now + SERIAL_RETRY_SECONDS
                else:
                    try:
                        agent_lock = refresh_agent_process_lock(agent_lock, last_port or args.serial_port)
                    except RuntimeError as e:
                        logging.error("%s", e)
                        try:
                            ser.close()
                        except Exception:
                            pass
                        return 2
                    # Re-arm HB1 negotiation on every serial reconnect so the ESP
                    # does not remain stuck on pre-reconnect page/work state.
                    state.host_name_sent = False
                    state.display_sleeping = False
                    state.display_refresh_pending = True
                    state.hb1_proto_seen = False
                    state.hb1_last_view_at = 0.0
                    state.tx_frame_index = 0
            try:
                if ser is not None:
                    state.rx_buf = process_usb_commands(
                        ser,
                        state.rx_buf,
                        state=state,
                        command_args=args,
                        allow_host_cmds=args.allow_host_cmds,
                        homeassistant_mode=is_home_assistant_app_mode(),
                        host_cmd_use_sudo=args.host_cmd_use_sudo,
                        docker_socket=args.docker_socket,
                        virsh_binary=args.virsh_binary,
                        virsh_uri=args.virsh_uri,
                        timeout=args.timeout,
                        shutdown_cmd=args.shutdown_cmd,
                        restart_cmd=args.restart_cmd,
                    )
                line, runtime_snapshot = build_status_line_with_snapshot(
                    args,
                    state,
                    now=now,
                    homeassistant_mode=is_home_assistant_app_mode(),
                )
                logging.info("%s", line.strip())
                health_line = maybe_build_integration_health_line(state, now)
                if health_line:
                    logging.info("%s", health_line)
                browser_metrics_line = maybe_build_browser_metrics_line(
                    state,
                    dict(runtime_snapshot.get("metric_snapshot") or {}),
                    tuple(runtime_snapshot.get("usb_frames") or ()),
                    now,
                )
                if browser_metrics_line:
                    logging.info("%s", browser_metrics_line)
                if ser is not None:
                    if should_write_usb_frame(line, state):
                        next_sleep_probe_at = 0.0
                        if not state.host_name_sent and HOST_NAME_USB:
                            ser.write(f"HOSTNAME={HOST_NAME_USB}\n".encode("utf-8", errors="ignore"))
                            state.host_name_sent = True
                        ser.write(line.encode("utf-8", errors="ignore"))
                        if not state.display_sleeping:
                            state.display_refresh_pending = False
                    elif now >= next_sleep_probe_at:
                        ser.write(b"\n")
                        ser.flush()
                        next_sleep_probe_at = now + SLEEP_SERIAL_PROBE_SECONDS
                    state.rx_buf = process_usb_commands(
                        ser,
                        state.rx_buf,
                        state=state,
                        command_args=args,
                        allow_host_cmds=args.allow_host_cmds,
                        homeassistant_mode=is_home_assistant_app_mode(),
                        host_cmd_use_sudo=args.host_cmd_use_sudo,
                        docker_socket=args.docker_socket,
                        virsh_binary=args.virsh_binary,
                        virsh_uri=args.virsh_uri,
                        timeout=args.timeout,
                        shutdown_cmd=args.shutdown_cmd,
                        restart_cmd=args.restart_cmd,
                    )
                    if state.display_refresh_pending and not state.display_sleeping:
                        line, runtime_snapshot = build_status_line_with_snapshot(
                            args,
                            state,
                            now=now,
                            homeassistant_mode=is_home_assistant_app_mode(),
                        )
                        logging.info("%s", line.strip())
                        health_line = maybe_build_integration_health_line(state, now)
                        if health_line:
                            logging.info("%s", health_line)
                        browser_metrics_line = maybe_build_browser_metrics_line(
                            state,
                            dict(runtime_snapshot.get("metric_snapshot") or {}),
                            tuple(runtime_snapshot.get("usb_frames") or ()),
                            now,
                        )
                        if browser_metrics_line:
                            logging.info("%s", browser_metrics_line)
                        if not state.host_name_sent and HOST_NAME_USB:
                            ser.write(f"HOSTNAME={HOST_NAME_USB}\n".encode("utf-8", errors="ignore"))
                            state.host_name_sent = True
                        ser.write(line.encode("utf-8", errors="ignore"))
                        state.display_refresh_pending = False
            except (SerialException, OSError) as e:
                logging.warning("serial write failed (%s), reconnecting...", e)
                try:
                    ser.close()
                except Exception:
                    pass
                ser = None
                state.rx_buf = ""
                next_serial_retry_at = time.time() + SERIAL_RETRY_SECONDS
                next_sleep_probe_at = 0.0
            except Exception as e:
                logging.warning("%s", e)
            time.sleep(
                resolve_profile_interval(
                    getattr(args, "interval", 1.0),
                    default_interval=1.0,
                    profile=normalize_poll_profile(getattr(args, "poll_profile", POLL_PROFILE_STANDARD)),
                    bucket=POLL_BUCKET_TRANSPORT,
                    floor=0.5,
                )
            )
    except KeyboardInterrupt:
        logging.info("stopped by user (KeyboardInterrupt)")
        return 0
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        release_agent_process_lock(agent_lock)
    return 0

class RunnerManager:
    def __init__(self, self_script: Path, python_bin: str, package_module: Optional[str] = None) -> None:
        self.self_script = self_script
        self.python_bin = python_bin
        self.package_module = str(package_module or "").strip() or None
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._logs: Deque[tuple[int, str]] = deque(maxlen=MAX_LOG_LINES)
        self._next_log_id = 1
        self._comm_logs: Deque[tuple[int, str]] = deque(maxlen=MAX_LOG_LINES)
        self._next_comm_log_id = 1
        self._started_at: Optional[float] = None
        self._last_exit: Optional[int] = None
        self._cmd: Optional[list[str]] = None
        self._last_metrics_line: str = ""
        self._last_metrics_at: Optional[float] = None
        self._last_metrics: Dict[str, str] = {}
        self._metric_history: Dict[str, Deque[tuple[float, float]]] = {}
        self._serial_connected: Optional[bool] = None
        self._serial_disconnect_count: int = 0
        self._last_serial_disconnect_at: Optional[float] = None
        self._last_serial_reconnect_at: Optional[float] = None
        self._last_comm_event_at: Optional[float] = None
        self._last_comm_event_text: str = ""
        self._esp_boot_count: int = 0
        self._last_esp_boot_at: Optional[float] = None
        self._last_esp_boot_id: str = ""
        self._last_esp_boot_reason: str = ""
        self._last_esp_boot_line: str = ""
        self._display_sleeping: Optional[bool] = None
        self._last_esp_wifi_at: Optional[float] = None
        self._esp_wifi_state: str = ""
        self._esp_wifi_rssi_dbm: Optional[int] = None
        self._esp_wifi_ip: str = ""
        self._esp_wifi_ssid: str = ""
        self._integration_health_cache: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _is_comm_event_line(line: str) -> bool:
        ll = (line or "").lower()
        comm_markers = [
            "serial connected:",
            "serial write failed",
            "serial open failed",
            "serial port not found:",
            "no serial port available",
            "no serial ports detected",
            "available ports:",
            "failed to send power state to device",
            "usb_cdc",
            "esp=boot",
            "display entered sleep",
            "display woke",
        ]
        if any(m in ll for m in comm_markers):
            return True
        # Include indented available-port list lines after "available ports:"
        if ll.startswith("warning:   - /dev/") or ll.startswith("  - /dev/"):
            return True
        return False

    def _update_comm_state_from_line(self, line: str) -> None:
        ll = (line or "").lower()
        now_ts = time.time()
        self._last_comm_event_at = now_ts
        self._last_comm_event_text = (line or "").strip()
        if "serial connected:" in ll:
            self._serial_connected = True
            self._display_sleeping = False
            self._last_serial_reconnect_at = now_ts
            return
        if "display entered sleep" in ll:
            self._display_sleeping = True
            return
        if "display woke" in ll:
            self._display_sleeping = False
            return
        if "esp=boot" in ll:
            if self._serial_connected is not True:
                self._last_serial_reconnect_at = now_ts
            self._serial_connected = True
            self._display_sleeping = False
            return
        if "serial write failed" in ll or "serial open failed" in ll:
            self._serial_connected = False
            self._serial_disconnect_count += 1
            self._last_serial_disconnect_at = now_ts
            return
        if "serial port not found:" in ll or "no serial port available" in ll:
            self._serial_connected = False
            if self._last_serial_disconnect_at is None:
                self._last_serial_disconnect_at = now_ts

    def _try_capture_metrics(self, line: str) -> None:
        raw = (line or "").strip()
        if not raw:
            return
        # Agent logs are usually prefixed (e.g. "INFO: "), so find the first metrics token.
        m = re.search(r'\b[A-Z][A-Z0-9_]*=', raw)
        if not m:
            return
        payload = raw[m.start():]
        if payload.startswith("INTEGRATION_HEALTH="):
            return
        if ',' not in payload and 'POWER=' not in payload:
            return
        metrics: Dict[str, str] = {}
        for part in payload.split(','):
            if '=' not in part:
                continue
            k, v = part.split('=', 1)
            key = k.strip().upper()
            val = v.strip()
            if not key:
                continue
            metrics[key] = val
        if not metrics:
            return
        if "ADDONSEN" in metrics and "DOCKEREN" not in metrics:
            metrics["DOCKEREN"] = metrics["ADDONSEN"]
        if "INTEGRATIONSEN" in metrics and "VMSEN" not in metrics:
            metrics["VMSEN"] = metrics["INTEGRATIONSEN"]
        if "HAADDONSAPI" in metrics and "HADOCKAPI" not in metrics:
            metrics["HADOCKAPI"] = metrics["HAADDONSAPI"]
        if "HAINTEGRATIONSAPI" in metrics and "HAVMSAPI" not in metrics:
            metrics["HAVMSAPI"] = metrics["HAINTEGRATIONSAPI"]
        if "ADDONSRUN" in metrics and "DOCKRUN" not in metrics:
            metrics["DOCKRUN"] = metrics["ADDONSRUN"]
        if "ADDONSSTOP" in metrics and "DOCKSTOP" not in metrics:
            metrics["DOCKSTOP"] = metrics["ADDONSSTOP"]
        if "ADDONSISSUE" in metrics and "DOCKUNH" not in metrics:
            metrics["DOCKUNH"] = metrics["ADDONSISSUE"]
        if "ADDONS" in metrics and "DOCKER" not in metrics:
            metrics["DOCKER"] = metrics["ADDONS"]
        if "INTEGRATIONSRUN" in metrics and "VMSRUN" not in metrics:
            metrics["VMSRUN"] = metrics["INTEGRATIONSRUN"]
        if "INTEGRATIONSSTOP" in metrics and "VMSSTOP" not in metrics:
            metrics["VMSSTOP"] = metrics["INTEGRATIONSSTOP"]
        if "INTEGRATIONSPAUSE" in metrics and "VMSPAUSE" not in metrics:
            metrics["VMSPAUSE"] = metrics["INTEGRATIONSPAUSE"]
        if "INTEGRATIONSOTHER" in metrics and "VMSOTHER" not in metrics:
            metrics["VMSOTHER"] = metrics["INTEGRATIONSOTHER"]
        if "INTEGRATIONS" in metrics and "VMS" not in metrics:
            metrics["VMS"] = metrics["INTEGRATIONS"]
        now_ts = time.time()
        with self._lock:
            merged = dict(self._last_metrics)
            merged.update(metrics)
            self._last_metrics_line = payload
            self._last_metrics_at = now_ts
            self._last_metrics = merged
            for k, v in metrics.items():
                try:
                    fv = float(v)
                except Exception:
                    continue
                hist = self._metric_history.get(k)
                if hist is None:
                    hist = deque(maxlen=METRIC_HISTORY_POINTS)
                    self._metric_history[k] = hist
                hist.append((now_ts, fv))
            self._refresh_integration_health_from_metrics(metrics, now_ts)

    def _refresh_integration_health_from_metrics(self, metrics: Dict[str, str], now_ts: float) -> None:
        data = getattr(self, "_integration_health_cache", None)
        if not isinstance(data, dict) or not data:
            return

        def _touch(key: str) -> None:
            row = data.get(key)
            if not isinstance(row, dict):
                return
            if row.get("enabled") is False:
                return
            if row.get("available") is False:
                return
            row["last_metric_seen_ts"] = now_ts

        metric_keys = set(metrics.keys())
        if metric_keys.intersection({"CPU", "MEM", "TEMP", "RX", "TX", "DISK", "DISKPCT", "DISKR", "DISKW", "FAN", "GPUT", "GPUU", "GPUVM"}):
            _touch("host")
        if metric_keys.intersection({"DOCKRUN", "DOCKSTOP", "DOCKUNH", "DOCKER"}):
            _touch("docker")
        if metric_keys.intersection({"VMSRUN", "VMSSTOP", "VMSPAUSE", "VMSOTHER", "VMS"}):
            _touch("vms")
        if metric_keys.intersection({"ACTEN", "ACTAPI", "ACTIVITY"}):
            _touch("activity")
        if metric_keys.intersection({"SABEN", "SABSTATUS", "SABSPEEDMB", "SABQCOUNT", "SABHCOUNT", "SABWARN", "SABQUEUE", "SABHIST"}):
            _touch("sabnzbd")
        if metric_keys.intersection({"PIHOLEEN", "PIHOLEAPI", "PIHOLEBLOCK", "PIHOLEBLOCKBOOL", "PIHOLEQUERIES", "PIHOLEBLOCKED", "PIHOLEPCT", "PIHOLECLIENTS", "PIHOLEDOMAINS", "PIHOLECACHED", "PIHOLEFWD", "PIHOLEVER"}):
            _touch("pihole")
        if metric_keys.intersection({"PLEXEN", "PLEXCOUNT", "PLEXSTATE", "PLEXTITLE", "PLEXSUB", "PLEXTIME", "PLEXPROG", "PLEXART", "PLEXARTVER"}):
            _touch("plex")
        if metric_keys.intersection({"JELLYEN", "JELLYCOUNT", "JELLYSTATE", "JELLYTITLE", "JELLYSUB", "JELLYTIME", "JELLYPROG", "JELLYART", "JELLYARTVER"}):
            _touch("jellyfin")

    def _try_capture_browser_metrics(self, line: str) -> None:
        raw = (line or "").strip()
        marker = "BROWSER_METRICS="
        pos = raw.find(marker)
        if pos < 0:
            return
        payload = raw[pos + len(marker):].strip()
        if not payload:
            return
        try:
            decoded = json.loads(payload)
        except Exception:
            return
        if not isinstance(decoded, dict):
            return
        metrics = {
            str(key).strip().upper(): _metric_text(value)
            for key, value in decoded.items()
            if str(key).strip()
        }
        if not metrics:
            return
        now_ts = time.time()
        with self._lock:
            merged = dict(self._last_metrics)
            merged.update(metrics)
            self._last_metrics_at = now_ts
            self._last_metrics = merged
            for k, v in metrics.items():
                try:
                    fv = float(v)
                except Exception:
                    continue
                hist = self._metric_history.get(k)
                if hist is None:
                    hist = deque(maxlen=METRIC_HISTORY_POINTS)
                    self._metric_history[k] = hist
                hist.append((now_ts, fv))
            self._refresh_integration_health_from_metrics(metrics, now_ts)

    def _try_capture_esp_boot(self, line: str) -> None:
        raw = (line or "").strip()
        if not raw:
            return
        match = ESP_BOOT_LINE_RE.search(raw)
        if not match:
            return
        boot_id = (match.group(1) or "").strip().upper()
        boot_reason = (match.group(2) or "").strip().upper()
        now_ts = time.time()
        with self._lock:
            if boot_id:
                if boot_id == self._last_esp_boot_id and self._last_esp_boot_at and (now_ts - self._last_esp_boot_at) < 30.0:
                    return
            elif raw == self._last_esp_boot_line and self._last_esp_boot_at and (now_ts - self._last_esp_boot_at) < 10.0:
                return
            self._esp_boot_count += 1
            self._last_esp_boot_at = now_ts
            self._last_esp_boot_id = boot_id
            self._last_esp_boot_reason = boot_reason
            self._last_esp_boot_line = raw

    def _try_capture_esp_wifi(self, line: str) -> None:
        raw = (line or "").strip()
        marker = "ESP=WIFI"
        pos = raw.find(marker)
        if pos < 0:
            return
        payload = raw[pos:]
        parts: Dict[str, str] = {}
        for part in payload.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            key = k.strip().upper()
            val = v.strip()
            if key:
                parts[key] = val
        if parts.get("ESP", "").strip().upper() != "WIFI":
            return
        state = str(parts.get("STATE", "") or "").strip().upper()
        rssi_val = str(parts.get("RSSI", "") or "").strip()
        ip = str(parts.get("IP", "") or "").strip()
        ssid = str(parts.get("SSID", "") or "").strip()
        rssi: Optional[int] = None
        if rssi_val:
            try:
                rssi = int(float(rssi_val))
            except Exception:
                rssi = None
        now_ts = time.time()
        with self._lock:
            self._last_esp_wifi_at = now_ts
            self._esp_wifi_state = state
            if state == "CONNECTED":
                self._esp_wifi_rssi_dbm = rssi
                self._esp_wifi_ip = ip
                self._esp_wifi_ssid = ssid
            else:
                self._esp_wifi_rssi_dbm = None
                self._esp_wifi_ip = ""
                self._esp_wifi_ssid = ""

    def _try_capture_integration_health(self, line: str) -> None:
        raw = (line or "").strip()
        marker = "INTEGRATION_HEALTH="
        pos = raw.find(marker)
        if pos < 0:
            return
        payload = raw[pos + len(marker):].strip()
        if not payload:
            return
        try:
            decoded = json.loads(payload)
        except Exception:
            return
        if not isinstance(decoded, dict):
            return
        cleaned: Dict[str, Dict[str, Any]] = {}
        for key, value in decoded.items():
            if isinstance(value, dict):
                cleaned[str(key)] = dict(value)
        with self._lock:
            self._integration_health_cache = cleaned

    def _append_log(self, line: str) -> None:
        raw = line.rstrip("\n")
        if not raw:
            line = "\n"
        elif re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s", raw):
            line = raw + "\n"
        else:
            line = f"{fmt_ts(time.time())} {raw}\n"
        self._try_capture_metrics(line)
        self._try_capture_browser_metrics(line)
        self._try_capture_esp_boot(line)
        self._try_capture_esp_wifi(line)
        self._try_capture_integration_health(line)
        with self._lock:
            self._logs.append((self._next_log_id, line))
            self._next_log_id += 1
            if self._is_comm_event_line(line):
                self._update_comm_state_from_line(line)
                self._comm_logs.append((self._next_comm_log_id, line))
                self._next_comm_log_id += 1

    def log_event(self, line: str) -> None:
        self._append_log(line)

    def logs_tail_text(self, limit: int = 140) -> str:
        with self._lock:
            tail = list(self._logs)[-limit:]
        return "".join([line for _, line in tail])

    def logs_all_text(self) -> str:
        with self._lock:
            rows = list(self._logs)
        return "".join([line for _, line in rows])

    def comm_logs_tail_text(self, limit: int = 140) -> str:
        with self._lock:
            tail = list(self._comm_logs)[-limit:]
        return "".join([line for _, line in tail])

    def comm_logs_all_text(self) -> str:
        with self._lock:
            rows = list(self._comm_logs)
        return "".join([line for _, line in rows])

    def logs_since(self, since: int) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            rows = [{"id": i, "text": line} for i, line in self._logs if i >= since]
            next_id = self._next_log_id
        return rows, next_id

    def comm_logs_since(self, since: int) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            rows = [{"id": i, "text": line} for i, line in self._comm_logs if i >= since]
            next_id = self._next_comm_log_id
        return rows, next_id

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()
            self._next_log_id = 1

    def clear_comm_logs(self) -> None:
        with self._lock:
            self._comm_logs.clear()
            self._next_comm_log_id = 1

    def status(self) -> Dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            active_iface = self._last_metrics.get("IFACE") or None
            active_disk = self._last_metrics.get("ACTIVE_DISK") or None
            active_cpu_temp_sensor = self._last_metrics.get("ACTIVE_CPU_TEMP_SENSOR") or None
            active_gpu_sensor = self._last_metrics.get("ACTIVE_GPU_SENSOR") or None
            active_fan_sensor = self._last_metrics.get("ACTIVE_FAN_SENSOR") or None
            return {
                "host_name": HOST_NAME or None,
                "bridge_version": APP_VERSION,
                "platform_mode": (
                    "homeassistant"
                    if is_home_assistant_app_mode()
                    else "zimaos"
                    if is_zimaos_plugin_mode()
                    else "unraid"
                    if is_unraid_plugin_mode()
                    else "host"
                ),
                "running": running,
                "pid": self._proc.pid if running and self._proc else None,
                "started_at": self._started_at,
                "last_exit": self._last_exit,
                "cmd": self._cmd,
                "agent_cmd": self._cmd,
                "next_log_id": self._next_log_id,
                "next_comm_log_id": self._next_comm_log_id,
                "comm_status": {
                    "serial_connected": self._serial_connected,
                    "serial_disconnect_count": self._serial_disconnect_count,
                    "last_serial_disconnect_at": self._last_serial_disconnect_at,
                    "last_serial_reconnect_at": self._last_serial_reconnect_at,
                    "last_comm_event_at": self._last_comm_event_at,
                    "last_comm_event_age_s": (time.time() - self._last_comm_event_at) if self._last_comm_event_at else None,
                    "last_comm_event_text": self._last_comm_event_text,
                },
                "esp_status": {
                    "boot_count": self._esp_boot_count,
                    "last_boot_at": self._last_esp_boot_at,
                    "last_boot_age_s": (time.time() - self._last_esp_boot_at) if self._last_esp_boot_at else None,
                    "last_boot_id": self._last_esp_boot_id,
                    "last_boot_reason": self._last_esp_boot_reason,
                    "display_sleeping": self._display_sleeping,
                    "wifi_state": self._esp_wifi_state,
                    "wifi_rssi_dbm": self._esp_wifi_rssi_dbm,
                    "wifi_ip": self._esp_wifi_ip,
                    "wifi_ssid": self._esp_wifi_ssid,
                    "wifi_age_s": (time.time() - self._last_esp_wifi_at) if self._last_esp_wifi_at else None,
                },
                "last_metrics_at": self._last_metrics_at,
                "last_metrics_age_s": (time.time() - self._last_metrics_at) if self._last_metrics_at else None,
                "last_metrics": dict(self._last_metrics),
                "last_metrics_line": self._last_metrics_line,
                "active_iface": active_iface,
                "active_disk": active_disk,
                "active_cpu_temp_sensor": active_cpu_temp_sensor,
                "active_gpu_sensor": active_gpu_sensor,
                "active_fan_sensor": active_fan_sensor,
                "integration_health": copy.deepcopy(self._integration_health_or_default()),
                "command_registry": command_registry_snapshot(homeassistant_mode=is_home_assistant_app_mode()),
                "metric_history": {k: [float(vv) for _, vv in rows] for k, rows in self._metric_history.items()},
            }

    def _integration_health_or_default(self) -> Dict[str, Dict[str, Any]]:
        data = getattr(self, "_integration_health_cache", None)
        if isinstance(data, dict):
            now_ts = time.time()
            out: Dict[str, Dict[str, Any]] = {}
            for key, value in data.items():
                if not isinstance(value, dict):
                    continue
                row = dict(value)
                last_refresh_ts = safe_float(row.get("last_refresh_ts"), None)
                last_success_ts = safe_float(row.get("last_success_ts"), None)
                last_error_ts = safe_float(row.get("last_error_ts"), None)
                last_metric_seen_ts = safe_float(row.get("last_metric_seen_ts"), None)
                row["last_refresh_age_s"] = (now_ts - last_refresh_ts) if last_refresh_ts else None
                row["last_success_age_s"] = (now_ts - last_success_ts) if last_success_ts else None
                row["last_error_age_s"] = (now_ts - last_error_ts) if last_error_ts else None
                row["last_metric_seen_age_s"] = (now_ts - last_metric_seen_ts) if last_metric_seen_ts else None
                out[str(key)] = row
            return out
        return {}

    def _on_process_exit(self, proc: subprocess.Popen[str]) -> None:
        rc = proc.wait()
        self._append_log(f"[agent exited rc={rc}]")
        with self._lock:
            if self._proc is proc:
                self._proc = None
            self._last_exit = rc

    def _start_reader(self, proc: subprocess.Popen[str]) -> None:
        def run() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                self._append_log(line)

        threading.Thread(target=run, name="agent-stdout", daemon=True).start()
        threading.Thread(target=self._on_process_exit, args=(proc,), name="agent-exit", daemon=True).start()

    def start(self, cfg: Dict[str, Any]) -> tuple[bool, str]:
        ok, msg = validate_cfg(cfg)
        if not ok:
            return False, msg
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return False, "Process is already running"
        conflict = describe_agent_lock_conflict(cfg.get("serial_port"))
        if conflict:
            self._append_log(f"[start blocked] {conflict}")
            return False, conflict

        if self.package_module:
            cmd = [self.python_bin, "-m", self.package_module, "agent"] + cfg_to_agent_args(cfg)
        else:
            cmd = [self.python_bin, str(self.self_script), "agent"] + cfg_to_agent_args(cfg)
        self._append_log("[starting] " + " ".join(shlex.quote(x) for x in cmd))
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=(os.name != "nt"),
            )
        except Exception as e:
            self._append_log(f"[start failed] {e}")
            return False, f"Failed to start: {e}"

        with self._lock:
            self._proc = proc
            self._started_at = time.time()
            self._last_exit = None
            self._cmd = cmd
        self._start_reader(proc)
        return True, "Started"

    def stop(self, timeout: float = 5.0) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False, "No running process"
        self._append_log("[stopping]")
        try:
            if os.name == "nt":
                proc.terminate()
            else:
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._append_log("[did not exit in time; killing]")
                if os.name == "nt":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=timeout)
        except Exception as e:
            return False, f"Failed to stop: {e}"
        with self._lock:
            if self._proc is proc:
                self._proc = None
        return True, "Stopped"

    def restart(self, cfg: Dict[str, Any]) -> tuple[bool, str]:
        self.stop()
        time.sleep(0.2)
        return self.start(cfg)

    def stop_noexcept(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

def fmt_ts(ts: Optional[float]) -> str:
    if not ts:
        return "--"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
