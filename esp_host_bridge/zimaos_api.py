from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterable

from .metrics import normalize_docker_data, safe_float

ZIMAOS_API_DEFAULT_URL = "http://127.0.0.1"
ZIMAOS_APPS_PATHS = (
    "/v2/app_management/web/appgrid",
    "/v2/app_management/apps",
    "/v2/app_management/compose",
)
ZIMAOS_VMS_PATHS = (
    "/v2/virt_management/domain",
)
ZIMAOS_SYSTEM_PATHS = (
    "/v2/zimaos/device/info",
    "/v2/zimaos/network/interfaces",
    "/v2/zimaos/gpu/status",
)
ZIMAOS_STORAGE_PATHS = (
    "/v2/local_storage/storages",
    "/v2/local_storage/disk",
    "/v2/local_storage/raid",
)


def _request_json(url: str, api_key: str, timeout: float) -> Any:
    req = urllib.request.Request(url)
    token = str(api_key or "").strip()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("X-Api-Key", token)
        req.add_header("x-api-key", token)
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8", errors="ignore"))


def _request_action(url: str, api_key: str, timeout: float, *, method: str, payload: Any) -> Any:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method)
    token = str(api_key or "").strip()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("X-Api-Key", token)
        req.add_header("x-api-key", token)
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8", errors="ignore"))


def _candidate_url(base_url: str, path: str) -> str:
    base = str(base_url or ZIMAOS_API_DEFAULT_URL).rstrip("/")
    suffix = "/" + str(path or "").lstrip("/")
    return base + suffix


def _first_json(base_url: str, api_key: str, paths: Iterable[str], timeout: float) -> Any:
    last_error: Exception | None = None
    for path in paths:
        url = _candidate_url(base_url, path)
        try:
            return _request_json(url, api_key, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise
            last_error = exc
        except Exception as exc:  # pragma: no cover - network/runtime dependent
            last_error = exc
    if last_error is not None:
        raise last_error
    raise RuntimeError("No ZimaOS API paths configured")


def _extract_rows(payload: Any, *keys: str) -> list[dict[str, Any]]:
    current = payload
    for key in keys:
        if isinstance(current, dict):
            current = current.get(key)
        else:
            current = None
            break
    if isinstance(current, list):
        return [row for row in current if isinstance(row, dict)]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for candidate in ("items", "list", "rows", "data"):
            rows = payload.get(candidate)
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
    return []


def _zimaos_title_text(value: Any, fallback: str = "") -> str:
    if isinstance(value, str):
        text = value.strip()
        return text or fallback
    if isinstance(value, dict):
        for key in ("custom", "en_us", "en_US", "title", "name"):
            text = str(value.get(key) or "").strip()
            if text:
                return text
        for candidate in value.values():
            text = str(candidate or "").strip()
            if text:
                return text
    return str(fallback or "").strip()


def normalize_zimaos_app_data(payload: Any) -> list[dict[str, Any]]:
    rows = (
        _extract_rows(payload, "data")
        or
        _extract_rows(payload, "data", "items")
        or _extract_rows(payload, "data", "apps")
        or _extract_rows(payload, "data", "list")
        or _extract_rows(payload, "items")
        or _extract_rows(payload, "apps")
        or _extract_rows(payload, "list")
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        slug = str(
            row.get("name")
            or row.get("store_app_id")
            or row.get("appName")
            or row.get("app_name")
            or row.get("id")
            or "app"
        ).strip() or "app"
        state_raw = (
            row.get("state")
            or row.get("status")
            or row.get("app_status")
            or row.get("running_status")
            or row.get("health")
            or row.get("status_text")
        )
        title = _zimaos_title_text(row.get("title"), slug) or slug
        state_text = str(state_raw or "").strip()
        state_l = state_text.lower()
        is_running = (
            bool(row.get("running"))
            or str(row.get("status") or "").strip().lower() in ("running", "healthy", "started", "active")
            or any(token in state_l for token in ("running", "started", "healthy", "up", "active"))
        )
        status = state_text or ("running" if is_running else "stopped")
        out.append(
            {
                "id": row.get("id") or row.get("store_app_id") or row.get("appId") or slug,
                "name": title,
                "Names": [f"/{slug}"],
                "state": "running" if is_running else "stopped",
                "State": "running" if is_running else "stopped",
                "status": status,
                "Status": status,
                "auto_start": bool(row.get("auto_start") or row.get("autostart") or row.get("autoStart")),
            }
        )
    return normalize_docker_data(out)


def _merge_storage_payloads(storage_payload: Any, disk_payload: Any, raid_payload: Any) -> dict[str, Any]:
    return {
        "storages": storage_payload if isinstance(storage_payload, list) else storage_payload.get("data") if isinstance(storage_payload, dict) else [],
        "disk": disk_payload if isinstance(disk_payload, list) else dict(disk_payload or {}) if isinstance(disk_payload, dict) else {},
        "raid": raid_payload if isinstance(raid_payload, list) else dict(raid_payload or {}) if isinstance(raid_payload, dict) else {},
    }


def _merge_system_payloads(device_payload: Any, iface_payload: Any, gpu_payload: Any) -> dict[str, Any]:
    return {
        "device": dict(device_payload or {}) if isinstance(device_payload, dict) else {},
        "interfaces": iface_payload if isinstance(iface_payload, list) else [],
        "gpu": dict(gpu_payload or {}) if isinstance(gpu_payload, dict) else {},
    }


def get_zimaos_status_bundle(url: str, api_key: str, timeout: float) -> dict[str, Any]:
    apps = _first_json(url, api_key, ZIMAOS_APPS_PATHS, timeout)
    try:
        vms = _first_json(url, api_key, ZIMAOS_VMS_PATHS, timeout)
    except Exception:
        vms = {}
    try:
        device = _request_json(_candidate_url(url, "/v2/zimaos/device/info"), api_key, timeout)
    except Exception:
        device = {}
    try:
        interfaces = _request_json(_candidate_url(url, "/v2/zimaos/network/interfaces"), api_key, timeout)
    except Exception:
        interfaces = []
    try:
        gpu = _request_json(_candidate_url(url, "/v2/zimaos/gpu/status"), api_key, timeout)
    except Exception:
        gpu = {}
    try:
        storages = _request_json(_candidate_url(url, "/v2/local_storage/storages"), api_key, timeout)
    except Exception:
        storages = []
    try:
        disk = _request_json(_candidate_url(url, "/v2/local_storage/disk"), api_key, timeout)
    except Exception:
        disk = {}
    try:
        raid = _request_json(_candidate_url(url, "/v2/local_storage/raid"), api_key, timeout)
    except Exception:
        raid = {}
    return {
        "apps": apps if isinstance(apps, (dict, list)) else {},
        "vms": vms if isinstance(vms, (dict, list)) else {},
        "system": _merge_system_payloads(device, interfaces, gpu),
        "storage": _merge_storage_payloads(storages, disk, raid),
    }


def _classify_vm_state(state_raw: Any) -> tuple[str, str]:
    text = str(state_raw or "").strip().lower()
    if not text:
        return "stopped", "Stopped"
    if any(token in text for token in ("running", "idle", "active", "started", "up")):
        return "running", "Running"
    if any(token in text for token in ("paused", "suspended", "blocked")):
        return "paused", "Paused"
    if any(token in text for token in ("stopped", "shut", "off", "halted", "crashed")):
        return "stopped", "Stopped"
    return "other", text.title()


def normalize_zimaos_vm_data(payload: Any) -> list[dict[str, Any]]:
    rows = (
        _extract_rows(payload, "data")
        or _extract_rows(payload, "data", "items")
        or _extract_rows(payload, "data", "vms")
        or _extract_rows(payload, "items")
        or _extract_rows(payload, "vms")
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        domain = row.get("domain") if isinstance(row.get("domain"), dict) else {}
        domain_name = str(domain.get("name") or "").strip()
        name = str(
            domain.get("title")
            or row.get("title")
            or row.get("name")
            or row.get("vmName")
            or domain_name
            or row.get("id")
            or "VM"
        ).strip() or "VM"
        state_key, state_label = _classify_vm_state(row.get("state") or row.get("status"))
        vcpu_value = safe_float(
            (domain.get("vcpu") or {}).get("value") if isinstance(domain.get("vcpu"), dict) else domain.get("vcpu"),
            0,
        ) or 0
        memory_value = safe_float(
            (domain.get("memory") or {}).get("value") if isinstance(domain.get("memory"), dict) else domain.get("memory"),
            0,
        ) or 0
        max_mem_mib = int(memory_value / (1024 * 1024)) if memory_value > 1024 * 1024 else int(memory_value)
        out.append(
            {
                "id": row.get("id") or row.get("vmId") or domain_name or name,
                "uuid": row.get("uuid") or domain_name or None,
                "name": name,
                "state": state_key,
                "vcpus": int(safe_float(row.get("vcpus") or row.get("vcpu"), vcpu_value) or vcpu_value),
                "max_mem_mib": int(
                    safe_float(row.get("memoryMiB") or row.get("memory") or row.get("ramMiB"), max_mem_mib)
                    or max_mem_mib
                ),
                "state_label": state_label,
            }
        )
    return out


def get_zimaos_storage_usage_pct(bundle: dict[str, Any]) -> float | None:
    storage = bundle.get("storage")
    if not isinstance(storage, dict):
        return None
    storages = storage.get("storages")
    if not isinstance(storages, list):
        return None
    for row in storages:
        if not isinstance(row, dict):
            continue
        ext = row.get("extensions")
        if not isinstance(ext, dict):
            continue
        used = safe_float(ext.get("used"), None)
        size = safe_float(ext.get("size"), None)
        if used is None or size is None:
            continue
        value = (used * 100.0 / size) if size and size > 0 else None
        if value is not None:
            return value
    return None


def get_zimaos_disk_temp_c(bundle: dict[str, Any]) -> float | None:
    storage = bundle.get("storage")
    if not isinstance(storage, dict):
        return None
    disk = storage.get("disk")
    rows = None
    if isinstance(disk, dict):
        rows = disk.get("data")
    elif isinstance(disk, list):
        rows = disk
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = safe_float(row.get("temperature"), None)
        if value is not None and value > 0:
            return value
    return None


def set_zimaos_compose_app_status(url: str, api_key: str, timeout: float, app_id: str, action: str) -> Any:
    app = str(app_id or "").strip()
    value = str(action or "").strip().lower()
    if not app:
        raise ValueError("app_id is required")
    if value not in ("start", "stop", "restart"):
        raise ValueError(f"unsupported compose app action: {action!r}")
    endpoint = _candidate_url(url, f"/v2/app_management/compose/{urllib.parse.quote(app, safe='')}/status")
    return _request_action(endpoint, api_key, timeout, method="PUT", payload=value)


def set_zimaos_domain_status(url: str, api_key: str, timeout: float, domain_id: str, action: str) -> Any:
    domain = str(domain_id or "").strip()
    value = str(action or "").strip().lower()
    if not domain:
        raise ValueError("domain_id is required")
    if value not in ("power_on", "shut_down", "reboot", "force_off", "force_reset", "pause", "resume"):
        raise ValueError(f"unsupported domain action: {action!r}")
    endpoint = _candidate_url(url, f"/v2/virt_management/domain/{urllib.parse.quote(domain, safe='')}/status")
    return _request_action(endpoint, api_key, timeout, method="PUT", payload=value)
