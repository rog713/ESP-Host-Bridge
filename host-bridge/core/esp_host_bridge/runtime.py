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
import math
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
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
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from .telemetry import hostinfo
from .telemetry.hostinfo import HostDescription, current_host, read_supervisor_token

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
INTEGRATION_HEALTH_LOG_MIN_INTERVAL_SECONDS = 30.0
MAX_LOG_LINES = 800
METRIC_HISTORY_POINTS = 90
WEBUI_DEFAULT_PORT = 8654
# One lock directory per user: a directory left by another user (an install run with and without sudo) is not ours to
# write in. Two users' agents on one port are kept apart by the port's own exclusive open (serial.py).
HOST_POWER_ANSWER_S = 10.0       # a power command not ended by then is answered as under way
AGENT_RESTART_FIRST_S = 5.0       # an agent that exits by itself starts again after this ...
AGENT_RESTART_MAX_S = 120.0       # ... doubling while it keeps exiting, up to this
AGENT_RESTART_RESET_AFTER_S = 300.0  # a run this long starts the pause over
AGENT_LOCK_DIR = Path(tempfile.gettempdir()) / (f"esp-host-bridge-{os.getuid()}" if hasattr(os, "getuid") else "esp-host-bridge")
ESP_BOOT_LINE_RE = re.compile(r"\bESP=BOOT\b(?:,ID=([0-9A-Fa-f]+))?(?:,REASON=([A-Z0-9_]+))?")
# The log's HB1 lines that carry host metrics for the web page: the frames sent to the display (and logged).
HOST_METRIC_FRAME_TYPES = {"HELLO", "SYS", "WORK"}
# Frames from the display (logged as "usb_rx: HB1|..."): never metrics.
DISPLAY_FRAME_TYPES = {"VIEW", "DEV", "CFG", "NET", "CMD", "UPD"}
HB1_NON_METRIC_KEYS = {"SEQ", "SESSION", "REQ", "HOSTNAME", "HOSTIP", "MODE", "PROTO", "TIME", "TZ"}
ESP_FIRMWARE_LINE_RE = re.compile(
    r"\bESP=FIRMWARE,NAME=([a-z0-9-]+),DISPLAY=([^,\s]+),BUILD=([0-9a-f]{64})\b"
)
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
    active_iface: Optional[str] = None
    active_wol_mac: Optional[str] = None
    active_disk: Optional[str] = None
    active_cpu_temp_sensor: str = ""
    # The running telemetry (telemetry.Telemetry) the agent attaches; the integrations read it. None in tests and
    # in the web page's own process, where every reading is then unknown.
    telemetry: Any = None
    rx_buf: str = ""
    tx_frame_index: int = 0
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
    # The display layout's workload list pages, by VIEW name, and the built-in list each filters ({"PAGE_2": "DOCKER"}).
    layout_list_pages: Dict[str, str] = field(default_factory=dict)
    hb1_last_view_at: float = 0.0
    # What a display that speaks HB1 version 2 says about itself: DEV (identity), CFG (its settings, WIFI decoded)
    # and NET (its Wi-Fi). Kept apart from the metrics, which describe the host.
    display_identity: Dict[str, str] = field(default_factory=dict)
    display_settings: Dict[str, str] = field(default_factory=dict)
    display_wifi: Dict[str, Any] = field(default_factory=dict)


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


def _parse_agent_lock_holder(raw: str) -> Dict[str, Any]:
    try:
        data = json.loads(str(raw or "").strip() or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _process_cmdline(pid: int) -> list[str]:
    if psutil is not None:
        try:
            proc = psutil.Process(pid)
            return [str(part) for part in (proc.cmdline() or [])]
        except Exception:
            return []
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
            check=False,
        )
    except Exception:
        return []
    return shlex.split(str(result.stdout or "").strip()) if result.stdout else []


def _process_ppid(pid: int) -> Optional[int]:
    if psutil is not None:
        try:
            return int(psutil.Process(pid).ppid())
        except Exception:
            return None
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "ppid="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
            check=False,
        )
        text = str(result.stdout or "").strip()
        return int(text) if text else None
    except Exception:
        return None


def _is_host_bridge_agent_process(pid: int, serial_port: Optional[str]) -> bool:
    # Never this process: an agent whose parent is PID 1 (run directly under systemd, or in a container without an
    # init) would otherwise end itself while cleaning up orphans at start.
    if pid == os.getpid():
        return False
    cmdline = _process_cmdline(pid)
    if not cmdline:
        return False
    joined = " ".join(cmdline)
    if "agent" not in cmdline and " agent " not in f" {joined} ":
        return False
    if "esp_host_bridge" not in joined and "esp-host-bridge" not in joined:
        return False
    serial_text = str(serial_port or "").strip()
    if serial_text and serial_text not in joined:
        return False
    return True


def _terminate_process(pid: int, timeout: float = 3.0) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except Exception:
        return False

    deadline = time.time() + max(0.2, timeout)
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except Exception:
            break
        time.sleep(0.1)

    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except Exception:
        return False
    return True


def cleanup_orphan_agent_for_serial(serial_port: Optional[str]) -> bool:
    if os.name == "nt":
        return False
    cleaned = False
    target_key = _agent_lock_key(serial_port)
    lock_paths = {_agent_lock_path(serial_port)}
    try:
        for path in AGENT_LOCK_DIR.glob("agent-*.lock"):
            lock_paths.add(path)
    except Exception:
        pass

    for path in lock_paths:
        try:
            raw = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            raw = ""
        holder = _parse_agent_lock_holder(raw)
        if str(holder.get("serial_port") or "") not in ("", target_key):
            continue
        try:
            pid = int(holder.get("pid") or 0)
        except Exception:
            pid = 0
        if pid <= 0:
            continue
        if _process_ppid(pid) != 1:
            continue
        if not _is_host_bridge_agent_process(pid, serial_port):
            continue
        if _terminate_process(pid):
            cleaned = True
    if psutil is not None:
        try:
            for proc in psutil.process_iter(["pid", "ppid", "cmdline"]):
                try:
                    pid = int(proc.info.get("pid") or 0)
                    ppid = int(proc.info.get("ppid") or 0)
                except Exception:
                    continue
                if pid <= 0 or ppid != 1:
                    continue
                if not _is_host_bridge_agent_process(pid, serial_port):
                    continue
                if _terminate_process(pid):
                    cleaned = True
        except Exception:
            pass
    return cleaned


def describe_agent_lock_conflict(serial_port: Optional[str]) -> Optional[str]:
    if os.name == "nt" or fcntl is None:
        return None
    cleanup_orphan_agent_for_serial(serial_port)
    path = _agent_lock_path(serial_port)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+", encoding="utf-8")
    except OSError as e:
        # The lock only guards against a second agent; failing to make it must not keep the web UI from starting.
        logging.warning("agent lock not checked (%s): %s", path, e)
        return None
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
    cleanup_orphan_agent_for_serial(serial_port)
    path = _agent_lock_path(serial_port)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+", encoding="utf-8")
    except OSError as e:
        logging.warning("agent lock not taken (%s): %s", path, e)
        return None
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


def safe_history_float(v: Any) -> Optional[float]:
    value = safe_float(v, None)
    if value is None or not math.isfinite(value):
        return None
    return value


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


HOST_NAME = resolve_host_name()
HOST_NAME_USB = compact_host_name(HOST_NAME)
SUPERVISOR_TOKEN = read_supervisor_token()
SUPERVISOR_HTTP_URL = str(os.environ.get("ESP_HOST_BRIDGE_SUPERVISOR_HTTP", "http://supervisor") or "http://supervisor").rstrip("/")
SUPERVISOR_WS_URL = str(os.environ.get("ESP_HOST_BRIDGE_SUPERVISOR_WS", "ws://supervisor/core/websocket") or "ws://supervisor/core/websocket").rstrip("/")
HOME_ASSISTANT_SELF_SLUG = str(os.environ.get("ESP_HOST_BRIDGE_SELF_SLUG", "esp_host_bridge") or "esp_host_bridge").strip()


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
    CommandOutcome,
    PollContext,
    dispatch_integration_command,
    get_registered_commands,
    integration_dashboard_snapshot,
    integration_health_snapshot,
    match_registered_command,
    monitor_dashboard_snapshot,
    monitor_detail_payload_snapshot,
    monitor_detail_snapshot,
    poll_integrations,
    redact_agent_command_args,
)
from .serial import serial_io_bypassed, try_open_serial_once


def detect_host_power_command_defaults() -> Dict[str, Any]:
    return hostinfo.power_command_defaults(current_host())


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
    return {
        "os": defaults.get("os", "unknown"),
        "shutdown_cmd": defaults.get("shutdown_cmd", ""),
        "restart_cmd": defaults.get("restart_cmd", ""),
        "host_cmd_use_sudo": bool(defaults.get("host_cmd_use_sudo", False)),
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
    host = current_host()
    system = host.system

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
        if host.is_unraid:
            unraid = hostinfo.power_config_overrides(host)
            if cmd_l in ("shutdown",):
                argv = shlex.split(str(unraid["shutdown_cmd"]))
            elif cmd_l in ("restart", "reboot"):
                argv = shlex.split(str(unraid["restart_cmd"]))
            use_sudo = False
        elif system == "linux":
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


def execute_host_command(
    cmd: str,
    use_sudo: bool = False,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> CommandOutcome:
    cmd_s = (cmd or "").strip()
    argv, err = resolve_host_command_argv(
        cmd_s,
        use_sudo=use_sudo,
        shutdown_cmd=shutdown_cmd,
        restart_cmd=restart_cmd,
    )
    if argv is None:
        logging.warning(err or "ignoring unsupported or unknown CMD=%s", cmd_s)
        return CommandOutcome(False, "Not supported on this host")
    logging.info("executing host command: %s", " ".join(shlex.quote(x) for x in argv))
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL)
    except Exception as e:
        logging.warning("host command failed for CMD=%s (%s)", cmd_s, e)
        return CommandOutcome(False, _command_message(f"Failed: {e}"))
    # A shutdown that is under way (Unraid stopping its array) can take minutes: the display gets its answer in time
    # and the command is left to finish, never killed halfway.
    try:
        returncode = proc.wait(timeout=HOST_POWER_ANSWER_S)
    except subprocess.TimeoutExpired:
        logging.info("host command still running after %.0f s; left to finish", HOST_POWER_ANSWER_S)
        return CommandOutcome(True, _power_words(cmd_s))
    if returncode != 0:
        return CommandOutcome(False, f"{Path(argv[0]).name} failed (exit {returncode})")
    return CommandOutcome(True, _power_words(cmd_s))


def check_host_power_command_permissions(
    use_sudo: bool = False,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
    timeout: float = 2.0,
) -> Dict[str, Any]:
    checks: list[Dict[str, Any]] = []
    overall_ok = True
    for cmd in ("shutdown", "restart"):
        argv, err = resolve_host_command_argv(
            cmd,
            use_sudo=use_sudo,
            shutdown_cmd=shutdown_cmd,
            restart_cmd=restart_cmd,
        )
        if argv is None:
            overall_ok = False
            checks.append({"cmd": cmd, "ok": False, "message": err or "command could not be resolved"})
            continue
        executable = argv[1] if argv and argv[0] == "sudo" and len(argv) > 1 else argv[0]
        executable_path = executable if "/" in executable else shutil.which(executable)
        if not executable_path or not Path(executable_path).exists():
            overall_ok = False
            checks.append({"cmd": cmd, "ok": False, "argv": argv, "message": f"executable not found: {executable}"})
            continue
        if argv[0] == "sudo":
            try:
                result = subprocess.run(
                    ["sudo", "-n", "-l", *argv[1:]],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=max(0.5, float(timeout)),
                    check=False,
                )
            except Exception as e:
                overall_ok = False
                checks.append({"cmd": cmd, "ok": False, "argv": argv, "message": f"sudo check failed: {e}"})
                continue
            if result.returncode != 0:
                overall_ok = False
                message = (result.stderr or result.stdout or "sudo requires a password or sudoers rule").strip()
                checks.append({"cmd": cmd, "ok": False, "argv": argv, "message": message})
                continue
        checks.append({"cmd": cmd, "ok": True, "argv": argv, "message": "command path is usable"})
    return {"ok": overall_ok, "checks": checks}

def resolve_home_assistant_host_power_target(cmd: str) -> tuple[Optional[str], Optional[str]]:
    cmd_s = (cmd or "").strip()
    cmd_l = cmd_s.lower()
    if cmd_l == "shutdown":
        return "/host/shutdown", None
    if cmd_l in ("restart", "reboot"):
        return "/host/reboot", None
    return None, f"unsupported or unknown CMD={cmd_s}"

def execute_home_assistant_host_power_command(cmd: str, timeout: float) -> CommandOutcome:
    cmd_s = (cmd or "").strip()
    path, err = resolve_home_assistant_host_power_target(cmd_s)
    if not path:
        logging.warning(err or "ignoring unsupported or unknown CMD=%s", cmd_s)
        return CommandOutcome(False, "Not supported on this host")
    try:
        _supervisor_request_json(path, timeout=timeout, method="POST", payload={})
        logging.info("home assistant host power command requested: %s via %s", cmd_s.lower(), path)
    except Exception as e:
        logging.warning("home assistant host power command failed for %s (%s)", cmd_s, e)
        return CommandOutcome(False, _command_message(f"Supervisor: {e}"))
    return CommandOutcome(True, _power_words(cmd_s))

# The longest answer text sent to the display (it shows a few words; its buffer holds 95 bytes).
COMMAND_MESSAGE_MAX_CHARS = 80
DISPLAY_STATE_COMMANDS = ("display_sleep", "display_wake")


def _command_message(text: Any) -> str:
    return " ".join(str(text or "").split())[:COMMAND_MESSAGE_MAX_CHARS]


def _power_words(cmd: str) -> str:
    return "Shutting down" if command_to_power_state(cmd) == "SHUTTING_DOWN" else "Restarting"


def command_to_power_state(cmd: str) -> Optional[str]:
    cmd_l = (cmd or "").strip().lower()
    if cmd_l == "shutdown":
        return "SHUTTING_DOWN"
    if cmd_l in ("restart", "reboot"):
        return "RESTARTING"
    return None


# What a waking display wants at once: the lists, which poll slowly while it sleeps.
WAKE_REFRESH_KEYS = ("containers", "vms", "unraid")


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
            telemetry = getattr(state, "telemetry", None)
            if telemetry is not None:
                telemetry.poll_soon(WAKE_REFRESH_KEYS)
            if was_sleeping:
                logging.info("display woke; resuming USB telemetry output")
        return True
    return False

@dataclass
class DisplayCommandSettings:
    """How commands from the display run: the agent's arguments and whether host power commands are allowed."""

    args: Any
    allow_host_cmds: bool = False
    host: HostDescription = field(default_factory=current_host)
    host_cmd_use_sudo: bool = False
    timeout: float = 2.0
    shutdown_cmd: Optional[str] = None
    restart_cmd: Optional[str] = None


def display_command_settings(args: Any) -> DisplayCommandSettings:
    return DisplayCommandSettings(
        args=args,
        allow_host_cmds=bool(getattr(args, "allow_host_cmds", False)),
        host_cmd_use_sudo=bool(getattr(args, "host_cmd_use_sudo", False)),
        timeout=float(getattr(args, "timeout", 2.0) or 2.0),
        shutdown_cmd=getattr(args, "shutdown_cmd", None),
        restart_cmd=getattr(args, "restart_cmd", None),
    )


def rearm_hb1_link(state: RuntimeState) -> None:
    """Starts the HB1 handshake again (serial reconnect or display reboot) so the display does not keep stale state."""
    state.display_sleeping = False
    state.display_refresh_pending = True
    state.hb1_proto_seen = False
    state.hb1_last_view_at = 0.0
    state.tx_frame_index = 0


def note_display_boot(state: RuntimeState) -> None:
    """ESP=BOOT: the display restarted."""
    if state.display_sleeping:
        logging.info("display rebooted; resuming USB telemetry output")
    rearm_hb1_link(state)


def write_power_hello(
    write_line: Callable[[str], None],
    state: Optional[RuntimeState],
    power_state: str,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> None:
    """Tells the display the host is going down (PWR=SHUTTING_DOWN / RESTARTING) before the command runs."""
    try:
        ack_state = state if state is not None else RuntimeState()
        fields = hb1_hello_fields({"POWER": power_state}, ack_state)
        fields.update(extra_fields or {})
        ack = build_hb1_frame("HELLO", _next_hb1_seq(ack_state), **fields)
        write_line(ack)
        logging.info("usb_tx: %s", ack.strip())
        time.sleep(0.15)
    except Exception as e:
        logging.warning("failed to send power state to device (%s)", e)


def _display_state_words(cmd: str) -> str:
    return "Display asleep" if cmd.strip().lower() == "display_sleep" else "Display awake"


def _run_integration_command(cmd: str, command_spec: Any, ctx: CommandContext) -> CommandOutcome:
    if dispatch_integration_command(cmd, ctx):
        return ctx.outcome or CommandOutcome(True, "Done")
    logging.info("registered integration command was not handled (CMD=%s, ID=%s)", cmd, command_spec.command_id)
    return CommandOutcome(False, "Not handled")


def _run_host_command(
    cmd: str,
    state: Optional[RuntimeState],
    settings: DisplayCommandSettings,
    send_power_hello: Callable[[str], None],
) -> CommandOutcome:
    power_state = command_to_power_state(cmd)
    if power_state:
        send_power_hello(power_state)
    if settings.host.is_homeassistant and power_state:
        return execute_home_assistant_host_power_command(cmd, settings.timeout)
    return execute_host_command(
        cmd,
        use_sudo=settings.host_cmd_use_sudo,
        shutdown_cmd=settings.shutdown_cmd,
        restart_cmd=settings.restart_cmd,
    )


def run_display_command(
    cmd: str,
    state: Optional[RuntimeState],
    settings: DisplayCommandSettings,
    send_power_hello: Callable[[str], None],
) -> CommandOutcome:
    """Runs one display command (the version 1 form, e.g. "docker_stop:web" or "shutdown") and says what happened.

    Display sleep and wake change the link state; workload commands go to their integration; host power commands run
    only when allowed, after send_power_hello has told the display.
    """
    command_spec = match_registered_command(cmd)
    if handle_display_state_command(cmd, state):
        return CommandOutcome(True, _display_state_words(cmd))
    command_ctx = CommandContext(
        args=settings.args,
        state=state,
        timeout=settings.timeout,
        host=settings.host,
        supervisor_request_json=_supervisor_request_json,
    )
    if command_spec is not None and command_spec.owner_id != "host":
        return _run_integration_command(cmd, command_spec, command_ctx)
    if settings.allow_host_cmds:
        return _run_host_command(cmd, state, settings, send_power_hello)
    if command_spec is not None:
        logging.info("registered host command received but disabled (CMD=%s, ID=%s)", cmd, command_spec.command_id)
    else:
        logging.info("host command received but disabled (CMD=%s)", cmd)
    return CommandOutcome(False, "Host commands are turned off")


def note_hb1_frame(frame_type: str, fields: Dict[str, str], state: Optional[RuntimeState]) -> bool:
    """Any HB1 frame proves the display speaks HB1; VIEW also says which page is on screen."""
    if state is not None:
        state.hb1_proto_seen = True
    return handle_hb1_command(frame_type, fields, state)


def process_usb_commands(
    ser: Any,
    rx_buf: str,
    state: Optional[RuntimeState] = None,
    command_args: Any = None,
    allow_host_cmds: bool = False,
    host_cmd_use_sudo: bool = False,
    docker_socket: str = "/var/run/docker.sock",
    virsh_binary: str = "virsh",
    virsh_uri: Optional[str] = None,
    timeout: float = 2.0,
    shutdown_cmd: Optional[str] = None,
    restart_cmd: Optional[str] = None,
) -> str:
    """Reads what the display sent and runs its version 1 lines in the caller's thread.

    The agent itself reads and runs commands on separate threads (agent_link.py); this synchronous form stays for
    callers that drive the port themselves.
    """
    try:
        n = ser.in_waiting
    except Exception:
        n = 0
    if n <= 0:
        return rx_buf

    raw = ser.read(n)
    if not raw:
        return rx_buf

    settings = DisplayCommandSettings(
        args=command_args
        if command_args is not None
        else argparse.Namespace(docker_socket=docker_socket, virsh_binary=virsh_binary, virsh_uri=virsh_uri),
        allow_host_cmds=allow_host_cmds,
        host_cmd_use_sudo=host_cmd_use_sudo,
        timeout=timeout,
        shutdown_cmd=shutdown_cmd,
        restart_cmd=restart_cmd,
    )

    def write_line(text: str) -> None:
        ser.write(text.encode("utf-8", errors="ignore"))
        ser.flush()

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
        if line.startswith("ESP=BOOT"):
            if state is not None:
                note_display_boot(state)
            continue
        if not line.startswith("CMD="):
            hb1 = parse_hb1_line(line)
            if hb1 is not None:
                note_hb1_frame(hb1[0], hb1[1], state)
            continue
        cmd = line.split("=", 1)[1].strip()
        run_display_command(cmd, state, settings, lambda power: write_power_hello(write_line, state, power))

    if len(rx_buf) > RX_BUFFER_MAX_BYTES:
        rx_buf = rx_buf[-RX_BUFFER_KEEP_BYTES:]
    return rx_buf

def build_status_line(args: argparse.Namespace, state: RuntimeState) -> str:
    runtime_snapshot = build_runtime_snapshot(args, state, now=time.time())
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
) -> tuple[str, Dict[str, Any]]:
    now_ts = time.time() if now is None else float(now)
    runtime_snapshot = build_runtime_snapshot(args, state, now=now_ts)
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


def _hb1_text(value: Any) -> str:
    text = _metric_text(value)
    return text.replace("\r", " ").replace("\n", " ").replace("|", "/").strip()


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


def _iface_ipv4_address(iface: Optional[str]) -> str:
    if not iface or not psutil or not hasattr(psutil, "net_if_addrs"):
        return ""
    try:
        addrs = psutil.net_if_addrs().get(iface, [])
    except Exception:
        return ""
    for addr in addrs:
        if getattr(addr, "family", None) != socket.AF_INET:
            continue
        ip = str(getattr(addr, "address", "") or "").strip()
        if ip and not ip.startswith(("127.", "169.254.")):
            return ip
    return ""


def build_hb1_frame(frame_type: str, seq: int, **fields: Any) -> str:
    parts = ["HB1", f"T={_hb1_text(frame_type).upper()}", f"SEQ={max(0, int(seq))}"]
    for key, value in fields.items():
        key_text = str(key or "").strip().upper()
        if not key_text:
            continue
        parts.append(f"{key_text}={_hb1_text(value)}")
    return "|".join(parts) + "\n"


def hb1_hello_fields(metrics: Dict[str, Any], state: RuntimeState, host_ip: Optional[str] = None) -> Dict[str, Any]:
    """The version 1 HELLO fields, in order. host_ip is looked up when not given."""
    fields: Dict[str, Any] = {
        "SESSION": state.hb1_session_id,
        "HOSTNAME": HOST_NAME_USB,
        "PWR": metrics.get("POWER"),
    }
    if not state.hb1_proto_seen:
        fields["REQ"] = "VIEW"
    if host_ip is None:
        host_ip = _iface_ipv4_address(state.active_iface)
    if host_ip:
        fields["HOSTIP"] = host_ip
    return fields


def build_hb1_hello_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    return build_hb1_frame("HELLO", _next_hb1_seq(state), **hb1_hello_fields(metrics, state))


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
        # A display sends VIEW only while awake: one that sleeps by our account woke and its display_wake was lost.
        if state.display_sleeping:
            logging.info("display sent VIEW while marked asleep; treating it as awake")
            handle_display_state_command("display_wake", state)
        changed = (not state.hb1_proto_seen) or state.hb1_active_page != page
        state.hb1_proto_seen = True
        state.hb1_active_page = page
        state.hb1_last_view_at = time.time()
        if changed:
            state.tx_frame_index = 0
    return True


# Frames are built by the sender and, for the power HELLO, by command workers: SEQ must never repeat.
_HB1_SEQ_LOCK = threading.Lock()


def _next_hb1_seq(state: RuntimeState) -> int:
    with _HB1_SEQ_LOCK:
        state.hb1_seq = max(0, int(state.hb1_seq)) + 1
        return state.hb1_seq


def hb1_sys_fields(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """The SYS fields, in order, from the metric snapshot; MODE straight from the host's platform."""
    fields = {
        "MODE": hostinfo.hb1_mode(current_host()),
        "CPU": metrics.get("CPU"),
        "MEM": metrics.get("MEM"),
        "TEMP": metrics.get("TEMP"),
        "TEMPAV": metrics.get("TEMPAV"),
        "UP": metrics.get("UP"),
        "RX": metrics.get("RX"),
        "TX": metrics.get("TX"),
        "IFACE": metrics.get("IFACE"),
        "WOLMAC": metrics.get("WOLMAC"),
        "DISK": metrics.get("DISK"),
        "DISKTAV": metrics.get("DISKTAV"),
        "DISKPCT": metrics.get("DISKPCT"),
    }
    return fields


def build_hb1_sys_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    return build_hb1_frame("SYS", _next_hb1_seq(state), **hb1_sys_fields(metrics))


def build_hb1_work_frame(metrics: Dict[str, Any], state: RuntimeState) -> str:
    fields = {
        "DOCKEN": metrics.get("DOCKEREN"),
        "DOCKTXT": metrics.get("DOCKER"),
        "VMSEN": metrics.get("VMSEN"),
        "VMSTXT": metrics.get("VMS"),
    }
    return build_hb1_frame("WORK", _next_hb1_seq(state), **fields)


def build_hb1_frames(metric_snapshot: Dict[str, Any], state: RuntimeState) -> tuple[str, ...]:
    metrics = metric_snapshot if isinstance(metric_snapshot, dict) else {}
    frames = [
        build_hb1_hello_frame(metrics, state),
        build_hb1_sys_frame(metrics, state),
        build_hb1_work_frame(metrics, state),
    ]
    return tuple(frames)


def build_runtime_metric_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    integration_status: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    is_ha = current_host().is_homeassistant
    state.ha_token_present = bool(SUPERVISOR_TOKEN)
    state.integration_health = integration_health_snapshot(integration_status)

    host_status = integration_status.get("host") or {}
    host_metrics = dict(host_status.get("metrics") or {})
    cpu_pct = float(safe_float(host_metrics.get("cpu_pct"), 0.0) or 0.0)  # unknown is 0 in version 1
    mem_pct = float(safe_float(host_metrics.get("mem_pct"), 0.0) or 0.0)
    uptime_s = float(safe_float(host_metrics.get("uptime_s"), 0.0) or 0.0)
    cpu_temp = float(safe_float(host_metrics.get("cpu_temp_c"), 0.0) or 0.0)
    cpu_temp_available = bool(host_metrics.get("cpu_temp_available"))
    disk_temp_available = bool(host_metrics.get("disk_temp_available"))
    state.active_iface = str(host_metrics.get("active_iface") or state.active_iface or "")
    selected_iface = str(getattr(args, "iface", "") or "").strip()
    preferred_wol_iface = selected_iface or state.active_iface or ""
    state.active_wol_mac = _iface_mac_address(preferred_wol_iface) or _iface_mac_address(state.active_iface) or state.active_wol_mac or ""
    state.active_disk = str(host_metrics.get("active_disk") or state.active_disk or "")
    state.active_cpu_temp_sensor = str(host_metrics.get("active_cpu_temp_sensor") or state.active_cpu_temp_sensor or "")
    rx_kbps = float(safe_float(host_metrics.get("rx_kbps"), 0.0) or 0.0)
    tx_kbps = float(safe_float(host_metrics.get("tx_kbps"), 0.0) or 0.0)
    disk_r_kbs = float(safe_float(host_metrics.get("disk_r_kbs"), 0.0) or 0.0)
    disk_w_kbs = float(safe_float(host_metrics.get("disk_w_kbs"), 0.0) or 0.0)
    disk_temp_c = float(safe_float(host_metrics.get("disk_temp_c"), 0.0) or 0.0)
    disk_usage_pct = float(safe_float(host_metrics.get("disk_usage_pct"), 0.0) or 0.0)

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

    # A power command's SHUTTING_DOWN / RESTARTING goes out in its own HELLO (write_power_hello); snapshots say RUNNING.
    power_state = "RUNNING"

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
        "ACTIVE_CPU_TEMP_SENSOR": _metric_text(state.active_cpu_temp_sensor or ""),
        "TEMPAV": "1" if cpu_temp_available else "0",
        "DOCKEREN": "1" if docker_enabled else "0",
        "VMSEN": "1" if vm_enabled else "0",
        "DISK": f"{disk_temp_c:.1f}",
        "DISKPCT": f"{disk_usage_pct:.1f}",
        "DISKR": f"{disk_r_kbs:.0f}",
        "DISKW": f"{disk_w_kbs:.0f}",
        "DISKTAV": "1" if disk_temp_available else "0",
        "DOCKRUN": str(int(docker_counts.get("running", 0))),
        "DOCKSTOP": str(int(docker_counts.get("stopped", 0))),
        "DOCKUNH": str(int(docker_counts.get("unhealthy", 0))),
        "DOCKER": docker_compact,
        "VMSRUN": str(int(vm_counts.get("running", 0))),
        "VMSSTOP": str(int(vm_counts.get("stopped", 0))),
        "VMSPAUSE": str(int(vm_counts.get("paused", 0))),
        "VMSOTHER": str(int(vm_counts.get("other", 0))),
        "VMS": vm_compact,
        "POWER": power_state,
    }
    if is_ha:
        metric_snapshot.update(
            {
                "ADDONSEN": "1" if docker_enabled else "0",
                "INTEGRATIONSEN": "1" if vm_enabled else "0",
                "ADDONSRUN": str(int(docker_counts.get("running", 0))),
                "ADDONSSTOP": str(int(docker_counts.get("stopped", 0))),
                "ADDONSISSUE": str(int(docker_counts.get("unhealthy", 0))),
                "ADDONS": docker_compact,
                "INTEGRATIONSRUN": str(int(vm_counts.get("running", 0))),
                "INTEGRATIONSSTOP": str(int(vm_counts.get("stopped", 0))),
                "INTEGRATIONSPAUSE": str(int(vm_counts.get("paused", 0))),
                "INTEGRATIONSOTHER": str(int(vm_counts.get("other", 0))),
                "INTEGRATIONS": vm_compact,
            }
        )
    return metric_snapshot


def build_usb_status_frames(metric_snapshot: Dict[str, Any], state: RuntimeState) -> tuple[str, ...]:
    metrics = metric_snapshot if isinstance(metric_snapshot, dict) else {}
    return build_hb1_frames(metrics, state)


def _metric_keys_from_usb_frames(usb_frames: tuple[str, ...]) -> set[str]:
    keys: set[str] = set()
    for frame in usb_frames:
        raw = str(frame or "").strip()
        if not raw.startswith("HB1|"):
            continue
        for part in raw.split("|")[1:]:
            if "=" not in part:
                continue
            key, _value = part.split("=", 1)
            key = key.strip().upper()
            key = {
                "DOCKEN": "DOCKEREN",
                "DOCKTXT": "DOCKER",
                "VMSTXT": "VMS",
                "PWR": "POWER",
            }.get(key, key)
            if key not in {"T", "SEQ", "SESSION", "REQ", "HOSTNAME", "HOSTIP", "MODE"}:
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


def poll_runtime_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Polls the integrations (each on its own interval) into one snapshot; builds no frames."""
    now_ts = time.time() if now is None else float(now)
    integration_status = poll_integrations(PollContext(args=args, state=state, now=now_ts, host=current_host()))
    metric_snapshot = build_runtime_metric_snapshot(args, state, integration_status)
    return {
        "integration_status": integration_status,
        "integration_health": copy.deepcopy(state.integration_health),
        "metric_snapshot": metric_snapshot,
    }


def build_runtime_snapshot(
    args: argparse.Namespace,
    state: RuntimeState,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    snapshot = poll_runtime_snapshot(args, state, now=now)
    snapshot["usb_frames"] = build_usb_status_frames(snapshot["metric_snapshot"], state)
    return snapshot


def build_browser_status_payload(
    status: Dict[str, Any],
    *,
    redact_mask: Optional[str] = None,
) -> Dict[str, Any]:
    host = current_host()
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
        for row in integration_dashboard_snapshot(host=host)
        if str(row.get("integration_id") or "").strip()
    }
    integration_health = {
        key: value
        for key, value in (raw_integration_health.items() if isinstance(raw_integration_health, dict) else [])
        if str(key or "").strip().lower() in visible_integration_ids and isinstance(value, dict)
    }
    payload["integration_health"] = integration_health
    payload.pop("command_registry", None)
    payload["integration_dashboard"] = [
        row
        for row in integration_dashboard_snapshot(host=host)
        if str((row or {}).get("integration_id") or "").strip().lower() in visible_integration_ids
    ]
    payload["monitor_dashboard"] = monitor_dashboard_snapshot(host=host)
    payload["monitor_details"] = monitor_detail_snapshot(host=host)
    payload["monitor_detail_payloads"] = monitor_detail_payload_snapshot(last_metrics, host=host)
    serial_connected = comm_status.get("serial_connected")
    if "serial_connected" not in payload:
        payload["serial_connected"] = serial_connected
    comm_status.setdefault("connected", serial_connected)

    wifi_ip = esp_status.get("wifi_ip")
    if "wifi_ip" not in payload:
        payload["wifi_ip"] = wifi_ip

    esp_status.setdefault("serial_connected", payload.get("serial_connected"))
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
    ap.add_argument("--disk-device", default=None, help="Disk device for throughput (e.g. /dev/nvme0n1 or sda)")
    ap.add_argument("--disk-temp-device", default=None, help="Disk device for temperature (e.g. /dev/nvme0n1)")
    ap.add_argument("--cpu-temp-sensor", default=None, help="Preferred CPU/core temperature sensor identifier")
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
    ap.add_argument(
        "--display-feed",
        action="store_true",
        help="Write the display panel's feed (HBFEED lines) and take commands on standard input (the web UI sets it)",
    )
    ap.add_argument(
        "--layout-file",
        default=None,
        help="The Pages editor's store (display_layout.json): the agent reads which pages of the last sent layout are lists",
    )
    ap.add_argument("--shutdown-cmd", default=None, help="Custom host shutdown command")
    ap.add_argument("--restart-cmd", default=None, help="Custom host restart command")
    return ap

def run_agent(args: argparse.Namespace) -> int:
    """Runs the agent: polling, reading the display and sending to it are separate jobs (agent_link.py)."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    agent_lock: Optional[AgentProcessLock] = None
    loop = None
    try:
        try:
            agent_lock = acquire_agent_process_lock(getattr(args, "serial_port", None))
        except RuntimeError as e:
            logging.error("%s", e)
            return 2
        # Imported here: agent_link builds on this module.
        from .agent_link import AgentLoop

        loop = AgentLoop(args, agent_lock)
        return loop.run()
    except KeyboardInterrupt:
        logging.info("stopped by user (KeyboardInterrupt)")
        return 0
    finally:
        # The loop may have moved the lock to the port it found.
        release_agent_process_lock(loop.agent_lock if loop is not None else agent_lock)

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
        # The settings the agent should be running with; None once it was stopped on purpose. An agent that exits
        # by itself is started again after a pause that grows while it keeps failing (AGENT_RESTART_*).
        self._want_cfg: Optional[Dict[str, Any]] = None
        self._restart_delay = AGENT_RESTART_FIRST_S
        self._restart_timer: Optional[threading.Timer] = None
        self._cmd: Optional[list[str]] = None
        self._last_metrics_line: str = ""
        self._last_metrics_at: Optional[float] = None
        self._last_metrics: Dict[str, str] = {}
        self._metric_history: Dict[str, Deque[tuple[float, float]]] = {}
        self._serial_connected: Optional[bool] = None
        self._active_serial_port: str = ""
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
        self._last_esp_firmware_at: Optional[float] = None
        self._esp_firmware_name: str = ""
        self._esp_firmware_display_version: str = ""
        self._esp_firmware_build_id: str = ""
        self._display_sleeping: Optional[bool] = None
        self._last_esp_wifi_at: Optional[float] = None
        self._esp_wifi_state: str = ""
        self._esp_wifi_rssi_dbm: Optional[int] = None
        self._esp_wifi_ip: str = ""
        self._esp_wifi_ssid: str = ""
        self._display_identity: Dict[str, str] = {}
        self._display_settings: Dict[str, str] = {}
        self._integration_health_cache: Dict[str, Dict[str, Any]] = {}
        # The display panel's feed (display_feed.py): kept apart from the log.
        from .display_feed import DisplayFeed

        self.display_feed = DisplayFeed()
        # The Pages editor's store (layout_store.py), set by the web UI.
        self.layout_file: Optional[Path] = None

    def agent_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def send_layout(self, number: int, text: str) -> tuple[bool, str]:
        """Hands a layout to the agent (on its standard input) to send to the display."""
        from .layout_store import agent_command

        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False, "Host Bridge's agent is not running"
        try:
            proc.stdin.write(agent_command(number, text) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            return False, f"The agent did not take the layout ({e})"
        return True, f"Sending layout {number}"

    def agent_command(self, line: str) -> tuple[bool, str]:
        """Writes one command line on the agent's standard input (display_jobs.py lists them)."""
        if "\n" in line or "\r" in line:
            return False, "A command is one line"
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False, "Host Bridge's agent is not running"
        try:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            return False, f"The agent did not take the command ({e})"
        return True, ""

    def request_screenshot(self) -> tuple[bool, str]:
        """Asks the agent (on its standard input) for a screenshot from the display."""
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False, "Host Bridge's agent is not running"
        try:
            proc.stdin.write("shot\n")
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            return False, f"The agent did not take the request ({e})"
        self.display_feed.asked()
        return True, "Asked the display for a screenshot"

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
            match = re.search(r"serial connected:\s*(\S+)", line or "", re.IGNORECASE)
            if match:
                self._active_serial_port = match.group(1)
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
        hb1_pos = raw.find("HB1|")
        if hb1_pos >= 0:
            parsed = parse_hb1_line(raw[hb1_pos:])
            if parsed is None:
                return
            frame_type, hb1_fields = parsed
            if frame_type in DISPLAY_FRAME_TYPES:
                self._store_display_frame(frame_type, hb1_fields)
                return
            if frame_type not in HOST_METRIC_FRAME_TYPES:
                return
            aliases = {
                "DOCKEN": "DOCKEREN",
                "DOCKTXT": "DOCKER",
                "VMSTXT": "VMS",
                "PWR": "POWER",
            }
            metrics: Dict[str, str] = {}
            for key, value in hb1_fields.items():
                if key in HB1_NON_METRIC_KEYS:
                    continue
                metric_key = aliases.get(key, key)
                metric_value = value.replace("/", "|") if key in {"DOCKTXT", "VMSTXT"} else value
                metrics[metric_key] = metric_value
            self._store_captured_metrics(raw[hb1_pos:], metrics)

    def _store_display_frame(self, frame_type: str, fields: Dict[str, str]) -> None:
        # DEV and CFG describe the display itself, not the host: kept as its identity and settings, not as metrics.
        if frame_type == "DEV":
            with self._lock:
                self._display_identity = dict(fields)
        elif frame_type == "CFG":
            from .hb1_v2 import settings_of_cfg

            with self._lock:
                self._display_settings = settings_of_cfg(fields)

    def _store_captured_metrics(self, payload: str, metrics: Dict[str, str]) -> None:
        if not metrics:
            return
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
        if metric_keys.intersection({"CPU", "MEM", "TEMP", "RX", "TX", "DISK", "DISKPCT", "DISKR", "DISKW"}):
            _touch("host")
        if metric_keys.intersection({"DOCKRUN", "DOCKSTOP", "DOCKUNH", "DOCKER"}):
            _touch("docker")
        if metric_keys.intersection({"VMSRUN", "VMSSTOP", "VMSPAUSE", "VMSOTHER", "VMS"}):
            _touch("vms")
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

    def _try_capture_esp_firmware(self, line: str) -> None:
        match = ESP_FIRMWARE_LINE_RE.search((line or "").strip())
        if not match:
            return
        now_ts = time.time()
        with self._lock:
            self._last_esp_firmware_at = now_ts
            self._esp_firmware_name = match.group(1)
            self._esp_firmware_display_version = match.group(2)
            self._esp_firmware_build_id = match.group(3)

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
        from .display_feed import parse_mark

        event = parse_mark(line) if "HBFEED " in line else None
        if event is not None:
            self.display_feed.ingest(event)
            return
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
        self._try_capture_esp_firmware(line)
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
            metric_history: Dict[str, list[float]] = {}
            for key, rows in self._metric_history.items():
                values: list[float] = []
                for _, raw_value in rows:
                    value = safe_history_float(raw_value)
                    if value is not None:
                        values.append(value)
                metric_history[key] = values
            return {
                "host_name": HOST_NAME or None,
                "bridge_version": APP_VERSION,
                "platform_mode": current_host().platform,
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
                    "active_serial_port": self._active_serial_port or None,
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
                    "firmware_name": self._esp_firmware_name,
                    "firmware_display_version": self._esp_firmware_display_version,
                    "firmware_build_id": self._esp_firmware_build_id,
                    "firmware_age_s": (time.time() - self._last_esp_firmware_at) if self._last_esp_firmware_at else None,
                    "display_sleeping": self._display_sleeping,
                    "wifi_state": self._esp_wifi_state,
                    "wifi_rssi_dbm": self._esp_wifi_rssi_dbm,
                    "wifi_ip": self._esp_wifi_ip,
                    "wifi_ssid": self._esp_wifi_ssid,
                    "wifi_age_s": (time.time() - self._last_esp_wifi_at) if self._last_esp_wifi_at else None,
                    "display_identity": dict(self._display_identity),
                    "display_settings": dict(self._display_settings),
                },
                "last_metrics_at": self._last_metrics_at,
                "last_metrics_age_s": (time.time() - self._last_metrics_at) if self._last_metrics_at else None,
                "last_metrics": dict(self._last_metrics),
                "last_metrics_line": self._last_metrics_line,
                "active_iface": active_iface,
                "active_disk": active_disk,
                "active_cpu_temp_sensor": active_cpu_temp_sensor,
                "integration_health": copy.deepcopy(self._integration_health_or_default()),
                "metric_history": metric_history,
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
            # Stopped on purpose (stop() clears _want_cfg first): stay stopped. Otherwise start again: soon after a run
            # that lasted, more slowly while it keeps exiting at once (a port that is gone, a setting that fails).
            if self._want_cfg is None or self._proc is not None:
                return
            ran = time.time() - (self._started_at or time.time())
            if ran >= AGENT_RESTART_RESET_AFTER_S:
                self._restart_delay = AGENT_RESTART_FIRST_S
            delay = self._restart_delay
            self._restart_delay = min(AGENT_RESTART_MAX_S, self._restart_delay * 2)
            self._schedule_restart(delay)

    def _schedule_restart(self, delay: float) -> None:
        if self._restart_timer is not None:
            self._restart_timer.cancel()
        self._append_log(f"[agent will start again in {delay:.0f} s]")
        timer = threading.Timer(delay, self._auto_restart)
        timer.daemon = True
        self._restart_timer = timer
        timer.start()

    def _auto_restart(self) -> None:
        with self._lock:
            cfg = self._want_cfg
            if cfg is None or (self._proc is not None and self._proc.poll() is None):
                return
        ok, message = self.start(cfg)
        if not ok:
            with self._lock:
                if self._want_cfg is None:
                    return
                delay = self._restart_delay
                self._restart_delay = min(AGENT_RESTART_MAX_S, self._restart_delay * 2)
            self._append_log(f"[agent start again failed] {message}")
            self._schedule_restart(delay)

    def _start_reader(self, proc: subprocess.Popen[str]) -> None:
        def run() -> None:
            assert proc.stdout is not None
            # Each line on its own: one that fails to be taken in must not end the reader, or the agent's output pipe
            # fills and the agent blocks on its next log line, silently and for good.
            for line in proc.stdout:
                try:
                    self._append_log(line)
                except Exception as e:  # noqa: BLE001
                    logging.warning("agent output line not taken in: %s", e)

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
        # The display panel's feed comes back in the agent's output; screenshot requests go in on its input.
        cmd.append("--display-feed")
        if self.layout_file is not None:
            cmd += ["--layout-file", str(self.layout_file)]
        self._append_log("[starting] " + " ".join(shlex.quote(x) for x in cmd))
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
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
            self._want_cfg = dict(cfg)
        self._start_reader(proc)
        return True, "Started"

    def stop(self, timeout: float = 5.0) -> tuple[bool, str]:
        with self._lock:
            self._want_cfg = None
            self._restart_delay = AGENT_RESTART_FIRST_S
            if self._restart_timer is not None:
                self._restart_timer.cancel()
                self._restart_timer = None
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
