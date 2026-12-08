from __future__ import annotations

from typing import Any, Dict

from ..telemetry import telemetry_of, wall_ts
from ..telemetry.model import container_counts, vm_counts
from ..unraid_api import UNRAID_API_DEFAULT_URL, UNRAID_API_FALLBACK_URLS
from .base import CleanerSet, ConfigFieldSpec, IntegrationSpec, PollContext

UNRAID_DEFAULT_COUNTS = {"running": 0, "stopped": 0, "unhealthy": 0}
UNRAID_DEFAULT_VM_COUNTS = {"running": 0, "stopped": 0, "paused": 0, "other": 0}

UNRAID_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "unraid_api_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable Unraid API",
        hint="Use GraphQL for array, Docker, and VM data.",
        section_key="unraid_api",
    ),
    ConfigFieldSpec(
        "unraid_api_url",
        "str",
        UNRAID_API_DEFAULT_URL,
        cli_flag="--unraid-api-url",
        label="GraphQL URL",
        hint=(
            f"Default local endpoint is <code>{UNRAID_API_DEFAULT_URL}</code>. "
            f"If that fails, the bridge also tries <code>{UNRAID_API_FALLBACK_URLS[0]}</code>."
        ),
        section_key="unraid_api",
    ),
    ConfigFieldSpec(
        "unraid_api_key",
        "str",
        "",
        secret=True,
        cli_flag="--unraid-api-key",
        label="API Key",
        hint=(
            "Sent as the <code>x-api-key</code> header. Create a Unraid key with at least "
            "<code>INFO:READ_ANY</code>, <code>ARRAY:READ_ANY</code>, <code>DOCKER:READ_ANY</code>, "
            "<code>VMS:READ_ANY</code>, and <code>DISK:READ_ANY</code>."
        ),
        section_key="unraid_api",
    ),
    ConfigFieldSpec(
        "unraid_api_interval",
        "float",
        5.0,
        cli_flag="--unraid-api-interval",
        label="API Poll Interval (s)",
        hint="",
        section_key="unraid_api",
        input_step="0.1",
    ),
)


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("unraid_api_enabled"), False)
    interval = clean.clean_float(cfg.get("unraid_api_interval"), 0.0)
    if interval < 0.0:
        errors.append("unraid_api_interval must be >= 0")
    if enabled:
        if not clean.clean_str(cfg.get("unraid_api_url"), ""):
            errors.append("unraid_api_url is required when Unraid API polling is enabled")
        if not clean.clean_str(cfg.get("unraid_api_key"), ""):
            errors.append("unraid_api_key is required when Unraid API polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    argv = [
        "--unraid-api-interval",
        str(max(0.0, clean.clean_float(cfg.get("unraid_api_interval"), 5.0))),
    ]
    url = clean.clean_str(cfg.get("unraid_api_url"), UNRAID_API_DEFAULT_URL)
    key = clean.clean_str(cfg.get("unraid_api_key"), "")
    if url:
        argv += ["--unraid-api-url", url]
    if key:
        argv += ["--unraid-api-key", key]
    if clean.clean_bool(cfg.get("unraid_api_enabled"), False):
        argv.append("--enable-unraid-api")
    return argv


def poll(ctx: PollContext) -> Dict[str, Any]:
    """The Unraid API's latest bundle from the telemetry store; does no I/O itself."""
    enabled = bool(getattr(ctx.args, "enable_unraid_api", False)) and not ctx.host.is_homeassistant
    telemetry = telemetry_of(ctx.state)
    sample = telemetry.store.sample("unraid") if (enabled and telemetry is not None) else None
    fresh = telemetry.store.fresh("unraid") if (enabled and telemetry is not None) else None
    value = fresh.value if (fresh is not None and fresh.error is None and isinstance(fresh.value, dict)) else {}
    bundle = dict(value.get("bundle") or {})
    containers = list(value.get("containers") or [])
    machines = list(value.get("vms") or [])
    if not enabled:
        available = None
    elif sample is None:
        available = None
    else:
        available = bool(value)
    error = sample.error if sample is not None else None
    if enabled and sample is not None and not value and not error:
        error = "no fresh answer"
    stamp = wall_ts(sample, telemetry.clock) if (telemetry is not None and sample is not None) else None
    return {
        "enabled": enabled,
        "api_ok": available,
        "source": "unraid_graphql" if enabled else "disabled",
        "bundle": bundle,
        "array": dict(bundle.get("array") or {}) if isinstance(bundle.get("array"), dict) else {},
        "info": dict(bundle.get("info") or {}) if isinstance(bundle.get("info"), dict) else {},
        "docker_items": [c.as_item() for c in containers],
        "docker_counts": container_counts(containers) if containers else dict(UNRAID_DEFAULT_COUNTS),
        "vm_items": [v.as_item() for v in machines],
        "vm_counts": vm_counts(machines) if machines else dict(UNRAID_DEFAULT_VM_COUNTS),
        "health": {
            "integration_id": "unraid",
            "enabled": enabled,
            "available": available,
            "source": "unraid_graphql" if enabled else "disabled",
            "last_refresh_ts": stamp,
            "last_success_ts": stamp if available else None,
            "last_error": error or None,
            "last_error_ts": None,
            "commands": [],
            "api_ok": available,
        },
    }


UNRAID_INTEGRATION = IntegrationSpec(
    integration_id="unraid",
    title="Unraid API",
    section_key="unraid_api",
    icon_class="mdi-server-network",
    sort_order=15,
    action_group_title="Unraid API",
    config_fields=UNRAID_CONFIG_FIELDS,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
)
