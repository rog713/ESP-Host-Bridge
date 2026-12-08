"""HB1 version 2: the frames and the cadence Host Bridge uses with a display that sent DEV with PROTO=2.

The contract is contracts/hb1/README.md, "Version 2". Version 1 (ESPHome displays) stays in runtime.py unchanged.
What differs here: HELLO says PROTO=2 and carries the host's clock; SYS sends an unreadable value empty instead of 0;
WORK sends the workload lists as base64 fields so any name survives; commands arrive as T=CMD with an ID and are
answered with T=ACK; the display's Wi-Fi arrives as T=NET.
"""

from __future__ import annotations

import base64
import binascii
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Hashable, Iterable, Mapping, Optional

from .telemetry.model import VM_STATE_LABELS, item_running, vm_state
from .runtime import (
    RuntimeState,
    _hb1_text,
    _next_hb1_seq,
    build_hb1_frame,
    hb1_hello_fields,
    hb1_sys_fields,
)

PROTO_VERSION = 2
HELLO_EVERY_S = 5.0
SYS_EVERY_S = 1.0
WORK_EVERY_S = 10.0
FRAME_PERIODS = {"HELLO": HELLO_EVERY_S, "SYS": SYS_EVERY_S, "WORK": WORK_EVERY_S}
LIST_MAX_ITEMS = 32
# The display accepts lines this long unless its DEV says otherwise (RXMAX).
DEFAULT_RX_MAX = 4096
# The display waits 15 s for an answer; answer a little before that so the ACK arrives in time. Docker's stop
# (10 s grace, 12 s socket timeout) fits inside it.
ACK_DEADLINE_S = 14.0

PLAIN_VERBS = ("display_sleep", "display_wake", "shutdown", "restart")
WORKLOAD_VERBS = ("docker_start", "docker_stop", "vm_start", "vm_stop", "vm_force_stop", "vm_restart")

# Host metric names (integrations/host.py) and the SYS fields they fill.
SYS_FIELD_FOR_HOST_METRIC = {
    "cpu_pct": "CPU",
    "mem_pct": "MEM",
    "uptime_s": "UP",
    "rx_kbps": "RX",
    "tx_kbps": "TX",
    "disk_usage_pct": "DISKPCT",
}


def b64_text(text: Any) -> str:
    return base64.b64encode(str(text or "").encode("utf-8")).decode("ascii") if text else ""


def b64_decode_text(value: Any) -> Optional[str]:
    """The text a b64 field holds; None when it is not valid base64 or not UTF-8."""
    raw = str(value or "")
    try:
        return base64.b64decode(raw, validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# ---- HELLO -------------------------------------------------------------------------------------------------------


def local_utc_offset_minutes(now: Optional[float] = None) -> int:
    """The host's local offset from UTC in minutes, east positive (-360 for UTC-6), daylight saving included."""
    moment = datetime.fromtimestamp(time.time() if now is None else now, tz=timezone.utc).astimezone()
    offset = moment.utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def hello_fields(
    metrics: Mapping[str, Any],
    state: RuntimeState,
    *,
    host_ip: Optional[str] = None,
    now: Optional[float] = None,
    tz_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    """The version 1 HELLO fields plus PROTO=2, DEVBOOT (the display's BOOT from its last DEV), TIME (Unix seconds,
    UTC) and TZ (minutes east of UTC)."""
    now_s = time.time() if now is None else now
    fields = hb1_hello_fields(dict(metrics), state, host_ip=host_ip)
    fields["PROTO"] = str(PROTO_VERSION)
    # The BOOT of the last DEV heard, back to the display: a new image confirms itself only once the host hears it.
    boot = str((getattr(state, "display_identity", None) or {}).get("BOOT") or "").strip()
    if boot:
        fields["DEVBOOT"] = boot
    fields["TIME"] = str(int(now_s))
    fields["TZ"] = str(local_utc_offset_minutes(now_s) if tz_minutes is None else int(tz_minutes))
    return fields


def hello_change_key(fields: Mapping[str, Any]) -> Hashable:
    # TIME moves every second; only the other fields count as a change that sends HELLO at once.
    return tuple((key, _hb1_text(value)) for key, value in fields.items() if key != "TIME")


# ---- SYS ---------------------------------------------------------------------------------------------------------


def sys_fields(metrics: Mapping[str, Any], unknown: Iterable[str] = ()) -> Dict[str, Any]:
    """The SYS fields with every value the host could not read present and empty (version 1 sends 0)."""
    fields = hb1_sys_fields(dict(metrics))
    for name in unknown:
        key = SYS_FIELD_FOR_HOST_METRIC.get(str(name))
        if key:
            fields[key] = ""
    # No sensor at all: TEMPAV/DISKTAV=0 say so, and the reading itself is unknown too.
    if str(fields.get("TEMPAV")) != "1":
        fields["TEMP"] = ""
    if str(fields.get("DISKTAV")) != "1":
        fields["DISK"] = ""
    return fields


def unknown_host_metrics(integration_status: Mapping[str, Any]) -> list[str]:
    host = integration_status.get("host") if isinstance(integration_status, Mapping) else None
    metrics = host.get("metrics") if isinstance(host, Mapping) else None
    unknown = metrics.get("unknown") if isinstance(metrics, Mapping) else None
    return [str(name) for name in unknown] if isinstance(unknown, (list, tuple, set)) else []


# ---- WORK --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DockerRow:
    name: str
    running: bool
    status: str


@dataclass(frozen=True)
class VmRow:
    name: str
    state: str  # running, paused, shutoff, crashed or other
    vcpus: Optional[int]
    mem_mib: Optional[int]
    label: str


def _docker_name(item: Mapping[str, Any]) -> str:
    raw = item.get("name") or item.get("Names") or ""
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    return str(raw or "").strip().lstrip("/")


def docker_row(item: Mapping[str, Any]) -> Optional[DockerRow]:
    """One container (Docker Engine, Unraid or Home Assistant add-on shape) with its full name."""
    name = _docker_name(item)
    if not name:
        return None
    state = str(item.get("State") or item.get("state") or "").strip()
    status = str(item.get("Status") or item.get("status") or "").strip()
    # One test for running everywhere (telemetry.model): a paused container is not running in the counts or here.
    running = item_running(item)
    return DockerRow(name, running, status or state)


def docker_rows(items: Iterable[Any]) -> list[DockerRow]:
    """Containers as the display shows them: running first, otherwise in the integration's order; at most 32."""
    rows = [row for row in (docker_row(item) for item in items if isinstance(item, Mapping)) if row is not None]
    rows.sort(key=lambda row: 0 if row.running else 1)
    return rows[:LIST_MAX_ITEMS]


def classify_vm_state_v2(state_raw: Any) -> tuple[str, str]:
    """Any VM state text to the version 2 state key (telemetry.model.VM_STATES) and a label."""
    state = vm_state(state_raw)
    return state, VM_STATE_LABELS.get(state) or str(state_raw or "").strip().title() or "Other"


def _positive_int(value: Any) -> Optional[int]:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def vm_row(item: Mapping[str, Any]) -> Optional[VmRow]:
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    state, label = classify_vm_state_v2(item.get("state"))
    # Home Assistant integrations and Unraid bring their own label ("12 entities", "Stopped").
    label = str(item.get("state_label") or "").strip() or label
    return VmRow(name, state, _positive_int(item.get("vcpus")), _positive_int(item.get("max_mem_mib")), label)


VM_STATE_ORDER = {"running": 0, "paused": 1}


def vm_rows(items: Iterable[Any]) -> list[VmRow]:
    """VMs as the display shows them: running, paused, the rest, otherwise in the integration's order; at most 32."""
    rows = [row for row in (vm_row(item) for item in items if isinstance(item, Mapping)) if row is not None]
    rows.sort(key=lambda row: VM_STATE_ORDER.get(row.state, 2))
    return rows[:LIST_MAX_ITEMS]


def encode_dock(rows: Iterable[DockerRow]) -> str:
    return ";".join(f"{b64_text(r.name)},{1 if r.running else 0},{b64_text(r.status)}" for r in rows)


def _count_text(value: Optional[int]) -> str:
    return "" if value is None else str(value)


def encode_vms(rows: Iterable[VmRow]) -> str:
    return ";".join(
        f"{b64_text(r.name)},{r.state},{_count_text(r.vcpus)},{_count_text(r.mem_mib)},{b64_text(r.label)}"
        for r in rows
    )


def work_fields(
    docker_enabled: bool, docker: list[DockerRow], vms_enabled: bool, vms: list[VmRow]
) -> Dict[str, str]:
    return {
        "DOCKEN": "1" if docker_enabled else "0",
        "DOCK": encode_dock(docker) if docker_enabled else "",
        "VMSEN": "1" if vms_enabled else "0",
        "VMS": encode_vms(vms) if vms_enabled else "",
    }


# "HB1|T=WORK|SEQ=" plus the longest SEQ: the part of the line that is not fields.
_WORK_HEAD_BYTES = len("HB1|T=WORK|SEQ=4294967295")


def _work_line_bytes(fields: Mapping[str, str]) -> int:
    return _WORK_HEAD_BYTES + sum(len(key) + len(value) + 2 for key, value in fields.items())


def fitted_work_fields(
    docker_enabled: bool,
    docker: list[DockerRow],
    vms_enabled: bool,
    vms: list[VmRow],
    rx_max: int = DEFAULT_RX_MAX,
) -> Dict[str, str]:
    """WORK fields that fit the display's line: drops items from the end of the longer list until they do."""
    docker, vms = list(docker), list(vms)
    while True:
        fields = work_fields(docker_enabled, docker, vms_enabled, vms)
        if _work_line_bytes(fields) <= rx_max or not (docker or vms):
            return fields
        if len(fields["DOCK"]) >= len(fields["VMS"]) and docker:
            docker.pop()
        else:
            vms.pop()


def work_fields_from_status(integration_status: Mapping[str, Any], rx_max: int = DEFAULT_RX_MAX) -> Dict[str, str]:
    """WORK fields from the integrations' own items (full names), not from the version 1 compact text."""
    docker = integration_status.get("docker") if isinstance(integration_status, Mapping) else None
    vms = integration_status.get("vms") if isinstance(integration_status, Mapping) else None
    docker = docker if isinstance(docker, Mapping) else {}
    vms = vms if isinstance(vms, Mapping) else {}
    return fitted_work_fields(
        bool(docker.get("enabled", False)),
        docker_rows(docker.get("items") or []),
        bool(vms.get("enabled", False)),
        vm_rows(vms.get("items") or []),
        rx_max,
    )


def work_change_key(fields: Mapping[str, str]) -> Hashable:
    return tuple(fields.items())


# ---- frames ------------------------------------------------------------------------------------------------------


def build_frame(frame_type: str, fields: Mapping[str, Any], state: RuntimeState) -> str:
    """A host frame with the next SEQ."""
    return build_hb1_frame(frame_type, _next_hb1_seq(state), **dict(fields))


def build_ack_line(cmd_id: int, ok: bool, message: str) -> str:
    # ACK answers the display's ID; it carries no SEQ of its own.
    return f"HB1|T=ACK|ID={int(cmd_id)}|OK={1 if ok else 0}|MSG={b64_text(message)}\n"


# ---- from the display --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DisplayCommand:
    """A T=CMD frame. error is set when the command cannot run (it is still answered)."""

    cmd_id: int
    verb: str
    target: str = ""
    error: str = ""

    def legacy_form(self) -> str:
        """The version 1 command text the command machinery runs: "docker_stop:<name>" or "shutdown"."""
        return f"{self.verb}:{self.target}" if self.verb in WORKLOAD_VERBS else self.verb


def parse_cmd(fields: Mapping[str, str]) -> Optional[DisplayCommand]:
    """T=CMD fields to a command; None when there is no usable ID (nothing to answer)."""
    cmd_id = _int_or_none(fields.get("ID"))
    if cmd_id is None or cmd_id < 0:
        return None
    verb = str(fields.get("DO") or "").strip().lower()
    if verb in PLAIN_VERBS:
        return DisplayCommand(cmd_id, verb)
    if verb not in WORKLOAD_VERBS:
        return DisplayCommand(cmd_id, verb, error=f"Unknown command {verb}" if verb else "No command given")
    target = b64_decode_text(fields.get("NAME"))
    if target is None:
        return DisplayCommand(cmd_id, verb, error="Name is not readable")
    if not target.strip():
        return DisplayCommand(cmd_id, verb, error="No name given")
    return DisplayCommand(cmd_id, verb, target)


@dataclass(frozen=True)
class NetReport:
    """A T=NET frame: the display's Wi-Fi."""

    state: str  # CONNECTED, DISCONNECTED or OFF
    rssi: Optional[int] = None
    ip: str = ""
    ssid: str = ""
    reason: Optional[int] = None


def parse_net(fields: Mapping[str, str]) -> Optional[NetReport]:
    state = str(fields.get("STATE") or "").strip().upper()
    if state not in ("CONNECTED", "DISCONNECTED", "OFF"):
        return None
    return NetReport(
        state=state,
        rssi=_int_or_none(fields.get("RSSI")),
        ip=str(fields.get("IP") or "").strip(),
        ssid=b64_decode_text(fields.get("SSID")) or "",
        reason=_int_or_none(fields.get("REASON")),
    )


def _legacy_value(value: Any) -> str:
    # As the display's own ESP=WIFI line: commas, CR and LF become "_", an empty value is "-".
    text = str("" if value is None else value)
    for ch in (",", "\r", "\n"):
        text = text.replace(ch, "_")
    return text or "-"


def esp_wifi_line(net: NetReport) -> str:
    """The version 1 ESP=WIFI line saying the same as a NET frame (the web page reads that line from the log)."""
    if net.state == "CONNECTED":
        return (
            f"ESP=WIFI,STATE=CONNECTED,RSSI={_legacy_value(net.rssi)},IP={_legacy_value(net.ip)},"
            f"SSID={_legacy_value(net.ssid)}"
        )
    if net.state == "DISCONNECTED":
        return f"ESP=WIFI,STATE=DISCONNECTED,REASON={_legacy_value(net.reason)},SSID_LEN={len(net.ssid.encode('utf-8'))}"
    return "ESP=WIFI,STATE=OFF"


def net_as_dict(net: NetReport) -> Dict[str, Any]:
    return {"state": net.state, "rssi": net.rssi, "ip": net.ip, "ssid": net.ssid, "reason": net.reason}


def proto_of_dev(fields: Mapping[str, str]) -> int:
    """The HB1 version a DEV frame offers; 1 when PROTO is missing or unreadable."""
    proto = _int_or_none(fields.get("PROTO"))
    return proto if proto is not None and proto >= 1 else 1


def rx_max_of_dev(fields: Mapping[str, str]) -> int:
    rx_max = _int_or_none(fields.get("RXMAX"))
    return rx_max if rx_max is not None and rx_max >= 256 else DEFAULT_RX_MAX


def settings_of_cfg(fields: Mapping[str, str]) -> Dict[str, str]:
    """CFG fields as stored: WIFI (the saved network name) decoded from base64."""
    settings = {key: str(value) for key, value in fields.items() if key != "SEQ"}
    if "WIFI" in settings:
        settings["WIFI"] = b64_decode_text(settings["WIFI"]) or ""
    return settings


# ---- cadence -----------------------------------------------------------------------------------------------------


class V2Schedule:
    """Which version 2 frames are due: HELLO every 5 s and at once on a change, SYS every second, WORK at once on a
    change or every 10 s; while the display sleeps only HELLO. Time is passed in, so tests use a fake clock.
    """

    ORDER = ("HELLO", "SYS", "WORK")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Everything due now: a new version 2 link, a wake or a reboot."""
        self._next: Dict[str, float] = {kind: float("-inf") for kind in self.ORDER}
        self._sent_key: Dict[str, Hashable] = {}

    def _changed(self, kind: str, keys: Mapping[str, Hashable]) -> bool:
        return kind in keys and keys[kind] != self._sent_key.get(kind)

    def due(self, now: float, *, sleeping: bool, keys: Mapping[str, Hashable]) -> list[str]:
        """The frame types to send now, in order. keys holds the content of HELLO and WORK, to see changes."""
        return [
            kind
            for kind in self.ORDER
            if not (sleeping and kind != "HELLO") and (now >= self._next[kind] or self._changed(kind, keys))
        ]

    def sent(self, kind: str, now: float, key: Hashable = None) -> None:
        period = FRAME_PERIODS[kind]
        on_time = now >= self._next[kind]
        # A frame sent on time keeps its beat (no drift from the loop's tick); one sent for a change starts a new one.
        following = self._next[kind] + period if on_time else now + period
        self._next[kind] = following if following > now else now + period
        self._sent_key[kind] = key


__all__ = [
    "ACK_DEADLINE_S",
    "DisplayCommand",
    "NetReport",
    "V2Schedule",
    "b64_decode_text",
    "b64_text",
    "build_ack_line",
    "build_frame",
    "docker_rows",
    "esp_wifi_line",
    "hello_change_key",
    "hello_fields",
    "parse_cmd",
    "parse_net",
    "sys_fields",
    "vm_rows",
    "work_fields_from_status",
]
