from __future__ import annotations

import logging
from typing import Any, Dict

from ..telemetry import telemetry_of, wall_ts
from ..unraid_api import get_unraid_disk_temp_c
from .base import (
    CleanerSet,
    ConfigFieldSpec,
    DashboardCardSpec,
    DashboardGroupSpec,
    IntegrationSpec,
    PollContext,
    SetupActionSpec,
    SetupChoiceSpec,
)

HOST_POWER_COMMAND_IDS = ["host_shutdown", "host_restart"]

HOST_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "iface",
        "str",
        "",
        cli_flag="--iface",
        label="Network Interface",
        hint="Blank for auto-detect.",
        section_key="telemetry_sources",
        input_id="ifaceInput",
    ),
    ConfigFieldSpec(
        "disk_device",
        "str",
        "",
        cli_flag="--disk-device",
        label="Disk Device",
        hint="Blank for auto-detect.",
        section_key="telemetry_sources",
        input_id="diskDeviceInput",
    ),
    ConfigFieldSpec(
        "disk_temp_device",
        "str",
        "",
        cli_flag="--disk-temp-device",
        label="Disk Temperature Sensor",
        hint="Optional device override, such as <code>/dev/nvme0</code>.",
        section_key="telemetry_sources",
        input_id="diskTempDeviceInput",
    ),
    ConfigFieldSpec(
        "cpu_temp_sensor",
        "str",
        "",
        cli_flag="--cpu-temp-sensor",
        label="CPU Temperature Sensor",
        hint="Blank for auto-detect.",
        section_key="telemetry_sources",
        input_id="cpuTempSensorInput",
        chip_id="cpuTempSensorChip",
    ),
)

HOST_SETUP_CHOICES = (
    SetupChoiceSpec(
        label="Detected Interfaces",
        section_key="telemetry_sources",
        select_id="ifaceSelect",
        placeholder="(click Refresh Interfaces)",
        refresh_button_id="refreshIfaceBtn",
        refresh_button_label="Refresh Interfaces",
        result_id="ifaceResult",
        buttons=(SetupActionSpec("useIfaceBtn", "Use Interface"),),
    ),
    SetupChoiceSpec(
        label="Detected Disk Devices",
        section_key="telemetry_sources",
        select_id="diskDeviceSelect",
        placeholder="(click Refresh Disks)",
        refresh_button_id="refreshDiskBtn",
        refresh_button_label="Refresh Disks",
        result_id="diskResult",
        buttons=(
            SetupActionSpec("useDiskBtn", "Use for Disk"),
            SetupActionSpec("useDiskTempBtn", "Use for Temp"),
            SetupActionSpec("useDiskBothBtn", "Use for Both"),
        ),
    ),
    SetupChoiceSpec(
        label="Detected CPU Temperature Sensors",
        section_key="telemetry_sources",
        select_id="cpuTempSensorSelect",
        placeholder="(click Refresh CPU Temperature Sensors)",
        refresh_button_id="refreshCpuTempSensorBtn",
        refresh_button_label="Refresh CPU Temperature Sensors",
        result_id="cpuTempSensorResult",
        buttons=(SetupActionSpec("useCpuTempSensorBtn", "Use Sensor"),),
    ),
)

HOST_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="host_system",
        title="System",
        icon_class="mdi-chart-box-outline",
        cards=(
            DashboardCardSpec(
                card_id="CPU",
                label="CPU Usage",
                render_kind="percent_one_decimal",
                metric_key="CPU",
                subtext="Current load",
                severity_kind="cpu_pct",
                spark_keys=("CPU",),
                spark_color="#60a5fa",
            ),
            DashboardCardSpec(
                card_id="MEM",
                label="Memory Usage",
                render_kind="percent_one_decimal",
                metric_key="MEM",
                subtext="Used memory",
                severity_kind="mem_pct",
                spark_keys=("MEM",),
                spark_color="#34d399",
            ),
            DashboardCardSpec(
                card_id="TEMP",
                label="CPU Temperature",
                render_kind="temp_one_decimal",
                metric_key="TEMP",
                subtext="CPU sensor",
                severity_kind="cpu_temp",
                spark_keys=("TEMP",),
                spark_color="#fb923c",
            ),
            DashboardCardSpec(
                card_id="UP",
                label="Uptime",
                render_kind="uptime",
                metric_key="UP",
                severity_kind="always_ok",
                spark_keys=("UP",),
                spark_color="#a78bfa",
            ),
        ),
    ),
    DashboardGroupSpec(
        group_id="host_network_storage",
        title="Network & Storage",
        icon_class="mdi-lan",
        cards=(
            DashboardCardSpec(
                card_id="NET",
                label="Network RX / TX",
                render_kind="pair_round",
                metric_key="RX",
                secondary_metric_key="TX",
                subtext="RX / TX kbps",
                severity_kind="traffic_pair",
                spark_keys=("RX", "TX"),
                spark_color="#22d3ee",
            ),
            DashboardCardSpec(
                card_id="DISKIO",
                label="Disk Read / Write",
                render_kind="pair_round",
                metric_key="DISKR",
                secondary_metric_key="DISKW",
                subtext="Read / Write kB/s",
                severity_kind="disk_io_pair",
                spark_keys=("DISKR", "DISKW"),
                spark_color="#f472b6",
            ),
            DashboardCardSpec(
                card_id="DISK",
                label="Disk Temperature",
                render_kind="disk_temp_usage",
                metric_key="DISK",
                secondary_metric_key="DISKTAV",
                tertiary_metric_key="ACTIVE_DISK",
                subtext="Disk sensor",
                severity_kind="disk_temp",
                spark_keys=("DISK",),
                spark_color="#f59e0b",
            ),
            DashboardCardSpec(
                card_id="DISKPCT",
                label="Disk Usage",
                render_kind="percent_one_decimal",
                metric_key="DISKPCT",
                secondary_metric_key="ACTIVE_DISK",
                subtext="Disk",
                severity_kind="disk_usage",
                spark_keys=("DISKPCT",),
                spark_color="#10b981",
            ),
        ),
    ),
)


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    argv: list[str] = []
    for key, flag in (
        ("iface", "--iface"),
        ("disk_device", "--disk-device"),
        ("disk_temp_device", "--disk-temp-device"),
        ("cpu_temp_sensor", "--cpu-temp-sensor"),
    ):
        value = clean.clean_str(cfg.get(key), "")
        if value:
            argv += [flag, value]
    return argv


def _or_zero(value: Any) -> float:
    # Version 1 frames and the web page show an unreadable value as 0, as they always have; "unknown" names them so
    # HB1 version 2 sends them empty.
    return float(value) if value is not None else 0.0


def _part(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, dict) else None


def _disk_temp(telemetry: Any, args: Any) -> tuple[Any, str]:
    """(°C or None, disk) from Unraid's own report while its API answers, else from the local disk temperature."""
    if telemetry.unraid_ok is not None and telemetry.unraid_ok():
        bundle = _part(telemetry.value("unraid"), "bundle") or {}
        hint = getattr(args, "disk_temp_device", None) or getattr(args, "disk_device", None)
        return get_unraid_disk_temp_c(bundle, hint), str(hint or "array")
    reading = telemetry.value("disk_temp")
    return _part(reading, "c"), str(_part(reading, "device") or "")


def read_host_metrics(telemetry: Any, args: Any) -> Dict[str, Any]:
    """The host readings from the latest-values store. A missing or stale reading is None, listed in "unknown"."""
    cpu_pct = telemetry.value("cpu_pct")
    mem_pct = telemetry.value("mem_pct")
    uptime_s = telemetry.value("uptime_s")
    cpu_temp = telemetry.value("cpu_temp")
    net = telemetry.value("net")
    disk_io = telemetry.value("disk_io")
    usage = telemetry.value("disk_usage")
    disk_temp_c, disk_temp_device = _disk_temp(telemetry, args)
    values = {
        "cpu_pct": cpu_pct,
        "mem_pct": mem_pct,
        "uptime_s": uptime_s,
        "cpu_temp_c": _part(cpu_temp, "c"),
        "disk_temp_c": disk_temp_c,
        "disk_usage_pct": _part(usage, "pct"),
        "rx_kbps": _part(net, "rx_kbps"),
        "tx_kbps": _part(net, "tx_kbps"),
        "disk_r_kbs": _part(disk_io, "read_kbs"),
        "disk_w_kbs": _part(disk_io, "write_kbs"),
    }
    metrics: Dict[str, Any] = {name: _or_zero(value) for name, value in values.items()}
    metrics.update(
        {
            "cpu_temp_available": values["cpu_temp_c"] is not None,
            "disk_temp_available": values["disk_temp_c"] is not None,
            "active_iface": str(_part(net, "iface") or ""),
            "active_disk": str(_part(disk_io, "disk") or ""),
            "active_cpu_temp_sensor": str(_part(cpu_temp, "sensor") or ""),
            "disk_temp_device": disk_temp_device,
            "unknown": sorted(name for name, value in values.items() if value is None),
        }
    )
    return metrics


def poll(ctx: PollContext) -> Dict[str, Any]:
    """Reads the host values the telemetry sources keep current; does no I/O itself."""
    telemetry = telemetry_of(ctx.state)
    notes: list[str] = []
    if telemetry is None:
        metrics: Dict[str, Any] = {}
        available = None
        sources: list[Dict[str, Any]] = []
        newest = None
    else:
        metrics = read_host_metrics(telemetry, ctx.args)
        available = len(metrics["unknown"]) < 10
        sources = telemetry.report()
        for key in ("net", "disk_io"):
            note = _part(telemetry.value(key), "note")
            if note:
                notes.append(f"{key}: {note}")
        stamps = [wall_ts(telemetry.store.sample(k), telemetry.clock) for k in ("cpu_pct", "mem_pct", "net")]
        newest = max((t for t in stamps if t is not None), default=None)
    errors = [f"{row['key']}: {row['error']}" for row in sources if row.get("error")]
    return {
        "enabled": True,
        "metrics": metrics,
        "health": {
            "integration_id": "host",
            "enabled": True,
            "available": available,
            "source": f"telemetry:{telemetry.provider}" if telemetry is not None else "not started",
            "last_refresh_ts": newest,
            "last_success_ts": newest,
            "last_error": "; ".join(errors)[:200] or None,
            "last_error_ts": None,
            "commands": list(HOST_POWER_COMMAND_IDS),
            "api_ok": None,
            "sources": sources,
            "notes": notes,
        },
    }


HOST_INTEGRATION = IntegrationSpec(
    integration_id="host",
    title="Telemetry Sources",
    section_key="telemetry_sources",
    icon_class="mdi-chip",
    sort_order=0,
    action_group_title="Host Power",
    config_fields=HOST_CONFIG_FIELDS,
    setup_choices=HOST_SETUP_CHOICES,
    dashboard_groups=HOST_DASHBOARD_GROUPS,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
)
