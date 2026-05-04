from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict

from ..metrics import docker_summary_counts, vm_summary_counts
from ..poll_profiles import POLL_BUCKET_MEDIUM, normalize_poll_profile, resolve_profile_interval
from ..zimaos_api import (
    ZIMAOS_API_DEFAULT_URL,
    get_zimaos_status_bundle,
    normalize_zimaos_app_data,
    normalize_zimaos_vm_data,
)
from .base import (
    CleanerSet,
    ConfigFieldSpec,
    DashboardCardSpec,
    DashboardDetailSpec,
    DashboardGroupSpec,
    IntegrationSpec,
    PollContext,
)

ZIMAOS_WARN_INTERVAL_SECONDS = 30.0
ZIMAOS_DEFAULT_DOCKER_COUNTS = {"running": 0, "stopped": 0, "unhealthy": 0}
ZIMAOS_DEFAULT_VM_COUNTS = {"running": 0, "stopped": 0, "paused": 0, "other": 0}

ZIMAOS_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="zimaos_platform",
        title="ZimaOS Platform",
        render_kind="status_list",
        waiting_text="Waiting for ZimaOS platform data...",
        show_all_text="Show platform details",
        span_class="span6",
    ),
    DashboardDetailSpec(
        detail_id="zimaos_storage",
        title="ZimaOS Storage / RAID",
        render_kind="status_list",
        waiting_text="Waiting for ZimaOS storage data...",
        show_all_text="Show all storage details",
        span_class="span6",
    ),
)

ZIMAOS_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="zimaos_storage_summary",
        title="ZimaOS Storage",
        icon_class="mdi-harddisk",
        cards=(
            DashboardCardSpec(
                card_id="ZimaStorageUsage",
                label="Storage Usage",
                render_kind="percent_one_decimal",
                metric_key="DISKPCT",
                subtext="Primary pool usage",
                severity_kind="disk_usage",
                spark_keys=("DISKPCT",),
                spark_color="#10b981",
            ),
            DashboardCardSpec(
                card_id="ZimaStoragePools",
                label="Storage Pools",
                render_kind="integer",
                metric_key="ZSTORAGES",
                subtext="Configured pools",
                severity_kind="always_ok",
                spark_keys=("ZSTORAGES",),
                spark_color="#60a5fa",
            ),
            DashboardCardSpec(
                card_id="ZimaStorageDisks",
                label="Disks",
                render_kind="integer",
                metric_key="ZDISKS",
                subtext="Detected disks",
                severity_kind="always_ok",
                spark_keys=("ZDISKS",),
                spark_color="#f59e0b",
            ),
            DashboardCardSpec(
                card_id="ZimaStorageRaid",
                label="RAID Arrays",
                render_kind="integer",
                metric_key="ZRAIDS",
                subtext="Configured arrays",
                severity_kind="always_ok",
                spark_keys=("ZRAIDS",),
                spark_color="#a78bfa",
            ),
        ),
    ),
)

ZIMAOS_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "zimaos_api_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable ZimaOS API",
        hint="Use the ZimaOS OpenAPI as the preferred source for apps and virtual machines on a ZimaOS host.",
        section_key="zimaos_api",
    ),
    ConfigFieldSpec(
        "zimaos_api_url",
        "str",
        ZIMAOS_API_DEFAULT_URL,
        cli_flag="--zimaos-api-url",
        label="API Base URL",
        hint=f"Base URL for the ZimaOS API, for example <code>{ZIMAOS_API_DEFAULT_URL}</code>.",
        section_key="zimaos_api",
    ),
    ConfigFieldSpec(
        "zimaos_api_key",
        "str",
        "",
        secret=True,
        cli_flag="--zimaos-api-key",
        label="API Key",
        hint="Bearer/API key used to authenticate against the ZimaOS API.",
        section_key="zimaos_api",
    ),
    ConfigFieldSpec(
        "zimaos_api_interval",
        "float",
        5.0,
        cli_flag="--zimaos-api-interval",
        label="API Poll Interval (s)",
        hint="How often ZimaOS API data is refreshed. <code>5</code> is a good default.",
        section_key="zimaos_api",
        input_step="0.1",
    ),
)


def _zimaos_platform_mode() -> bool:
    return os.environ.get("ESP_HOST_BRIDGE_PLATFORM_MODE", "").strip().lower() == "zimaos"


def _cache(state: Any) -> Dict[str, Any]:
    integration_cache = getattr(state, "integration_cache", None)
    if not isinstance(integration_cache, dict):
        integration_cache = {}
        setattr(state, "integration_cache", integration_cache)
    cached = integration_cache.get("zimaos")
    if not isinstance(cached, dict):
        cached = {
            "bundle": {},
            "apps_items": [],
            "apps_counts": dict(ZIMAOS_DEFAULT_DOCKER_COUNTS),
            "vm_items": [],
            "vm_counts": dict(ZIMAOS_DEFAULT_VM_COUNTS),
            "last_refresh_ts": 0.0,
            "last_success_ts": 0.0,
            "last_warn_ts": 0.0,
            "last_error": "",
            "last_error_ts": 0.0,
            "available": None,
            "api_ok": None,
            "source": "disabled",
        }
        integration_cache["zimaos"] = cached
    return cached


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("zimaos_api_enabled"), False) or _zimaos_platform_mode()
    interval = clean.clean_float(cfg.get("zimaos_api_interval"), 0.0)
    if interval < 0.0:
        errors.append("zimaos_api_interval must be >= 0")
    if enabled:
        if not clean.clean_str(cfg.get("zimaos_api_url"), ""):
            errors.append("zimaos_api_url is required when ZimaOS API polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    profile = normalize_poll_profile(cfg.get("poll_profile"))
    argv = [
        "--zimaos-api-interval",
        str(
            resolve_profile_interval(
                clean.clean_float(cfg.get("zimaos_api_interval"), 5.0),
                default_interval=5.0,
                profile=profile,
                bucket=POLL_BUCKET_MEDIUM,
                floor=2.0,
            )
        ),
    ]
    url = clean.clean_str(cfg.get("zimaos_api_url"), ZIMAOS_API_DEFAULT_URL)
    key = clean.clean_str(cfg.get("zimaos_api_key"), "")
    if url:
        argv += ["--zimaos-api-url", url]
    if key:
        argv += ["--zimaos-api-key", key]
    if clean.clean_bool(cfg.get("zimaos_api_enabled"), False) or _zimaos_platform_mode():
        argv.append("--enable-zimaos-api")
    return argv


def poll(ctx: PollContext) -> Dict[str, Any]:
    cache = _cache(ctx.state)
    enabled = bool(getattr(ctx.args, "enable_zimaos_api", False)) and not ctx.homeassistant_mode
    profile = normalize_poll_profile(getattr(ctx.args, "poll_profile", "standard"))
    interval = max(
        0.0,
        float(
            resolve_profile_interval(
                getattr(ctx.args, "zimaos_api_interval", 5.0),
                default_interval=5.0,
                profile=profile,
                bucket=POLL_BUCKET_MEDIUM,
                floor=2.0,
            )
            or 0.0
        ),
    )

    if enabled and interval > 0.0 and (
        not cache.get("last_refresh_ts") or (ctx.now - float(cache.get("last_refresh_ts") or 0.0)) >= interval
    ):
        try:
            bundle = get_zimaos_status_bundle(ctx.args.zimaos_api_url, ctx.args.zimaos_api_key, timeout=ctx.args.timeout)
            apps_items = normalize_zimaos_app_data(bundle.get("apps"))
            vm_items = normalize_zimaos_vm_data(bundle.get("vms"))
            cache["bundle"] = bundle
            cache["apps_items"] = apps_items
            cache["apps_counts"] = docker_summary_counts(apps_items)
            cache["vm_items"] = vm_items
            cache["vm_counts"] = vm_summary_counts(vm_items)
            cache["available"] = True
            cache["api_ok"] = True
            cache["source"] = "zimaos_api"
            cache["last_success_ts"] = ctx.now
            cache["last_error"] = ""
            cache["last_error_ts"] = 0.0
        except Exception as exc:
            cache["available"] = False
            cache["api_ok"] = False
            cache["source"] = "zimaos_api"
            cache["last_error"] = str(exc).strip()[:200]
            cache["last_error_ts"] = ctx.now
            last_warn_ts = float(cache.get("last_warn_ts") or 0.0)
            if (ctx.now - last_warn_ts) >= ZIMAOS_WARN_INTERVAL_SECONDS:
                logging.warning(
                    "ZimaOS API unavailable via %s; keeping ZimaOS-backed data empty (%s)",
                    getattr(ctx.args, "zimaos_api_url", ZIMAOS_API_DEFAULT_URL),
                    exc,
                )
                cache["last_warn_ts"] = ctx.now
        cache["last_refresh_ts"] = ctx.now

    if not enabled:
        cache["available"] = None
        cache["api_ok"] = None
        cache["source"] = "disabled"
        cache["bundle"] = {}
        cache["apps_items"] = []
        cache["apps_counts"] = dict(ZIMAOS_DEFAULT_DOCKER_COUNTS)
        cache["vm_items"] = []
        cache["vm_counts"] = dict(ZIMAOS_DEFAULT_VM_COUNTS)

    last_refresh_ts = float(cache.get("last_refresh_ts") or 0.0)
    last_success_ts = float(cache.get("last_success_ts") or 0.0)
    last_error_ts = float(cache.get("last_error_ts") or 0.0)
    last_error = str(cache.get("last_error") or "").strip()
    bundle = dict(cache.get("bundle") or {})
    return {
        "enabled": enabled,
        "api_ok": cache.get("api_ok"),
        "source": cache.get("source") or "disabled",
        "bundle": bundle,
        "system": dict(bundle.get("system") or {}) if isinstance(bundle.get("system"), dict) else {},
        "storage": dict(bundle.get("storage") or {}) if isinstance(bundle.get("storage"), dict) else {},
        "apps_items": list(cache.get("apps_items") or []),
        "apps_counts": dict(cache.get("apps_counts") or ZIMAOS_DEFAULT_DOCKER_COUNTS),
        "vm_items": list(cache.get("vm_items") or []),
        "vm_counts": dict(cache.get("vm_counts") or ZIMAOS_DEFAULT_VM_COUNTS),
        "health": {
            "integration_id": "zimaos",
            "enabled": enabled,
            "available": cache.get("available"),
            "source": str(cache.get("source") or "disabled"),
            "last_refresh_ts": last_refresh_ts or None,
            "last_success_ts": last_success_ts or None,
            "last_error": last_error or None,
            "last_error_ts": last_error_ts or None,
            "commands": [],
            "api_ok": cache.get("api_ok"),
        },
    }


def _fmt_bytes(value: Any) -> str:
    try:
        size = float(value)
    except Exception:
        return "--"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    idx = 0
    while size >= 1024.0 and idx < (len(units) - 1):
        size /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(size)} {units[idx]}"
    return f"{size:.1f} {units[idx]}"


def _fmt_hours(value: Any) -> str:
    try:
        hours = int(float(value))
    except Exception:
        return ""
    if hours < 0:
        return ""
    return f"{hours}h"


def _fmt_gib_from_bytes(value: Any) -> str:
    try:
        size = float(value) / (1024.0 ** 3)
    except Exception:
        return ""
    if size <= 0:
        return ""
    return f"{size:.1f} GiB"


def detail_payloads(last_metrics: Dict[str, Any], homeassistant_mode: bool) -> Dict[str, Dict[str, Any]]:
    _ = homeassistant_mode
    bundle_raw = last_metrics.get("ZIMAOS_BUNDLE")
    if isinstance(bundle_raw, str) and bundle_raw.strip():
        try:
            bundle = json.loads(bundle_raw)
        except Exception:
            bundle = {}
    else:
        bundle = {}
    storage = bundle.get("storage") if isinstance(bundle, dict) else {}
    if not isinstance(storage, dict):
        storage = {}
    system = bundle.get("system") if isinstance(bundle, dict) else {}
    if not isinstance(system, dict):
        system = {}
    device = system.get("device") if isinstance(system.get("device"), dict) else {}
    items: list[dict[str, Any]] = []
    platform_items: list[dict[str, Any]] = []

    if device:
        device_model = str(device.get("device_model") or "").strip()
        os_version = str(device.get("os_version") or "").strip()
        device_name = str(device.get("device_name") or "").strip()
        cpu = device.get("cpu") if isinstance(device.get("cpu"), dict) else {}
        memory = device.get("memory") if isinstance(device.get("memory"), dict) else {}
        gpu_list = device.get("gpu") if isinstance(device.get("gpu"), list) else []
        cpu_model = str(cpu.get("model") or "").strip()
        cpu_cores = cpu.get("cores")
        cpu_threads = cpu.get("threads")
        memory_total = _fmt_gib_from_bytes(memory.get("total_byte"))
        memory_type = str(memory.get("type") or "").strip()
        memory_freq = str(memory.get("frequency") or "").strip()
        gpu_text = str(gpu_list[0] or "").strip() if gpu_list else ""

        if device_name or device_model or os_version:
            bits = [bit for bit in (device_name, device_model, os_version) if bit]
            platform_items.append({"name": "System", "state_text": " • ".join(bits), "state_class": "up"})
        if cpu_model or cpu_cores or cpu_threads:
            bits = [cpu_model]
            if cpu_cores not in (None, ""):
                bits.append(f"{cpu_cores} cores")
            if cpu_threads not in (None, ""):
                bits.append(f"{cpu_threads} threads")
            platform_items.append({"name": "CPU", "state_text": " • ".join(bit for bit in bits if bit), "state_class": "up"})
        if memory_total or memory_type or memory_freq:
            bits = [bit for bit in (memory_total, memory_type, memory_freq) if bit]
            platform_items.append({"name": "Memory", "state_text": " • ".join(bits), "state_class": "up"})
        if gpu_text:
            platform_items.append({"name": "GPU", "state_text": gpu_text, "state_class": "up"})

    storages = storage.get("storages")
    if isinstance(storages, list):
        for row in storages:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("path") or "Storage").strip() or "Storage"
            ext = row.get("extensions") if isinstance(row.get("extensions"), dict) else {}
            used = _fmt_bytes(ext.get("used")) if ext else "--"
            size = _fmt_bytes(ext.get("size")) if ext else "--"
            health = ext.get("health") if ext else None
            storage_type = str(row.get("type") or "").strip()
            path = str(row.get("path") or "").strip()
            bits = []
            if storage_type:
                bits.append(storage_type)
            if path:
                bits.append(path)
            bits.append(f"{used} / {size}")
            state_class = "up" if health is not False else "down"
            state_text = " • ".join(bit for bit in bits if bit)
            items.append({"name": name, "state_text": state_text, "state_class": state_class})

    disk = storage.get("disk")
    disk_rows = disk.get("data") if isinstance(disk, dict) else disk if isinstance(disk, list) else []
    if isinstance(disk_rows, list):
        for row in disk_rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("model") or row.get("path") or "Disk").strip() or "Disk"
            temp = row.get("temperature")
            dtype = str(row.get("disk_type") or "").strip()
            iface = str(row.get("disk_interface") or "").strip()
            health = row.get("health")
            supported = row.get("support")
            read_only = bool(row.get("read_only"))
            rota = row.get("rota")
            size = _fmt_bytes(row.get("size"))
            power_on = _fmt_hours(row.get("power_on_hours"))
            bits = []
            if temp not in (None, ""):
                bits.append(f"{temp}°C")
            if dtype:
                bits.append(dtype)
            if iface:
                bits.append(iface)
            if size != "--":
                bits.append(size)
            if power_on:
                bits.append(power_on)
            if read_only:
                bits.append("Read-only")
            if rota is True:
                bits.append("Rotational")
            bits.append("Healthy" if health is not False else "Issue")
            state_class = "up"
            if health is False:
                state_class = "down"
            elif supported is False or read_only:
                state_class = "warn"
            items.append(
                {
                    "name": name,
                    "state_text": " • ".join(bits),
                    "state_class": state_class,
                }
            )

    raid = storage.get("raid")
    raid_rows = raid.get("data") if isinstance(raid, dict) else raid if isinstance(raid, list) else []
    if isinstance(raid_rows, list) and raid_rows:
        for row in raid_rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("uuid") or "RAID").strip() or "RAID"
            status = str(row.get("raid_status") or row.get("status") or "Unknown").strip() or "Unknown"
            level = row.get("raid_level")
            size = _fmt_bytes(row.get("size"))
            state_class = "up" if status.lower() in ("ok", "idle", "active", "healthy") else "warn"
            level_text = f"RAID {level}" if level not in (None, "", -1) else "RAID"
            detail_bits = [level_text, status]
            if size != "--":
                detail_bits.append(size)
            items.append({"name": name, "state_text": " • ".join(detail_bits), "state_class": state_class})
    elif not items:
        items.append({"name": "RAID", "state_text": "No arrays configured", "state_class": "other"})

    storage_count = len(storages) if isinstance(storages, list) else 0
    disk_count = len(disk_rows) if isinstance(disk_rows, list) else 0
    raid_count = len(raid_rows) if isinstance(raid_rows, list) else 0
    if items:
        hint = f"{storage_count} pool{'s' if storage_count != 1 else ''} • {disk_count} disk{'s' if disk_count != 1 else ''} • {raid_count} array{'s' if raid_count != 1 else ''}"
    else:
        hint = "Waiting for ZimaOS storage data..."
    return {
        "zimaos_platform": {
            "kind": "status_list",
            "items": platform_items,
            "hint": "Waiting for ZimaOS platform data..." if not platform_items else "Device metadata from ZimaOS API",
        },
        "zimaos_storage": {
            "kind": "status_list",
            "items": items,
            "hint": hint,
        }
    }


ZIMAOS_INTEGRATION = IntegrationSpec(
    integration_id="zimaos",
    title="ZimaOS API",
    section_key="zimaos_api",
    icon_class="mdi-cube-outline",
    sort_order=14,
    action_group_title="ZimaOS API",
    config_fields=ZIMAOS_CONFIG_FIELDS,
    dashboard_groups=ZIMAOS_DASHBOARD_GROUPS,
    dashboard_details=ZIMAOS_DASHBOARD_DETAILS,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    detail_payloads=detail_payloads,
)
