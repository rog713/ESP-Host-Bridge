from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Sequence

from .base import (
    CleanerSet,
    CommandContext,
    CommandSpec,
    ConfigFieldSpec,
    DashboardCardSpec,
    DashboardDetailSpec,
    DashboardGroupSpec,
    IntegrationSpec,
    PollContext,
)
from .docker import DOCKER_INTEGRATION
from .host import HOST_INTEGRATION
from .unraid import UNRAID_INTEGRATION
from .vms import VMS_INTEGRATION
from ..telemetry.hostinfo import HostDescription, current_host

_REGISTERED_INTEGRATIONS: tuple[IntegrationSpec, ...] = (
    HOST_INTEGRATION,
    UNRAID_INTEGRATION,
    DOCKER_INTEGRATION,
    VMS_INTEGRATION,
)


_BUILTIN_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        command_id="host_shutdown",
        owner_id="host",
        patterns=("shutdown",),
        match_kind="exact",
        label="Shutdown Host",
        destructive=True,
        confirmation_text="Shut down the host",
    ),
    CommandSpec(
        command_id="host_restart",
        owner_id="host",
        patterns=("restart", "reboot"),
        match_kind="exact",
        label="Restart Host",
        destructive=True,
        confirmation_text="Restart the host",
    ),
)

def get_registered_integrations() -> tuple[IntegrationSpec, ...]:
    return _REGISTERED_INTEGRATIONS


def _visible_integrations(host: HostDescription) -> tuple[IntegrationSpec, ...]:
    return tuple(
        integration
        for integration in _REGISTERED_INTEGRATIONS
        if (not integration.homeassistant_only or host.is_homeassistant)
        and (integration.integration_id != "unraid" or host.is_unraid)
    )


def _visible_commands(host: HostDescription) -> tuple[CommandSpec, ...]:
    out: list[CommandSpec] = []
    for spec in get_registered_commands():
        if not spec.homeassistant_enabled and host.is_homeassistant:
            continue
        out.append(spec)
    return tuple(out)


def get_integration_spec(integration_id: str) -> Optional[IntegrationSpec]:
    target = str(integration_id or "").strip().lower()
    if not target:
        return None
    for integration in _REGISTERED_INTEGRATIONS:
        if integration.integration_id == target:
            return integration
    return None


def integration_dashboard_snapshot(*, host: Optional[HostDescription] = None) -> list[Dict[str, Any]]:
    host = host or current_host()
    rows: list[Dict[str, Any]] = []
    visible_commands = _visible_commands(host)
    for integration in _visible_integrations(host):
        label = (
            str(integration.homeassistant_title or "").strip()
            if host.is_homeassistant and str(integration.homeassistant_title or "").strip()
            else str(integration.title or integration.integration_id).strip()
        )
        action_group_title = (
            str(integration.homeassistant_action_group_title or "").strip()
            if host.is_homeassistant and str(integration.homeassistant_action_group_title or "").strip()
            else str(integration.action_group_title or label).strip()
        )
        rows.append(
            {
                "integration_id": integration.integration_id,
                "label": label,
                "icon_class": str(integration.icon_class or "mdi-puzzle-outline"),
                "sort_order": int(integration.sort_order),
                "action_group_title": action_group_title or label,
                "command_count": len([spec for spec in visible_commands if spec.owner_id == integration.integration_id]),
            }
        )
    rows.sort(key=lambda row: (int(row.get("sort_order", 100)), str(row.get("label", ""))))
    return rows


def _dashboard_card_snapshot(card: DashboardCardSpec, *, host: HostDescription) -> Dict[str, Any]:
    label = (
        str(card.homeassistant_label or "").strip()
        if host.is_homeassistant and str(card.homeassistant_label or "").strip()
        else str(card.label or card.card_id).strip()
    )
    subtext = (
        str(card.homeassistant_subtext or "").strip()
        if host.is_homeassistant and str(card.homeassistant_subtext or "").strip()
        else str(card.subtext or "").strip()
    )
    return {
        "card_id": card.card_id,
        "label": label,
        "render_kind": str(card.render_kind or "text"),
        "metric_key": str(card.metric_key or "").strip() or None,
        "secondary_metric_key": str(card.secondary_metric_key or "").strip() or None,
        "tertiary_metric_key": str(card.tertiary_metric_key or "").strip() or None,
        "subtext": subtext or None,
        "severity_kind": str(card.severity_kind or "").strip() or None,
        "spark_keys": list(card.spark_keys),
        "spark_color": str(card.spark_color or "").strip() or None,
    }


def _dashboard_group_snapshot(
    integration: IntegrationSpec, group: DashboardGroupSpec, *, host: HostDescription
) -> Dict[str, Any]:
    title = (
        str(group.homeassistant_title or "").strip()
        if host.is_homeassistant and str(group.homeassistant_title or "").strip()
        else str(group.title or integration.title or integration.integration_id).strip()
    )
    return {
        "integration_id": integration.integration_id,
        "group_id": group.group_id,
        "title": title,
        "icon_class": str(group.icon_class or integration.icon_class or "mdi-view-dashboard-outline"),
        "span_class": str(group.span_class or "span6"),
        "cards": [_dashboard_card_snapshot(card, host=host) for card in group.cards],
    }


def monitor_dashboard_snapshot(*, host: Optional[HostDescription] = None) -> list[Dict[str, Any]]:
    host = host or current_host()
    rows: list[Dict[str, Any]] = []
    for integration in _visible_integrations(host):
        for group in integration.dashboard_groups:
            rows.append(_dashboard_group_snapshot(integration, group, host=host))
    return rows


def _dashboard_detail_snapshot(detail: DashboardDetailSpec, *, host: HostDescription) -> Dict[str, Any]:
    title = (
        str(detail.homeassistant_title or "").strip()
        if host.is_homeassistant and str(detail.homeassistant_title or "").strip()
        else str(detail.title or detail.detail_id).strip()
    )
    waiting_text = (
        str(detail.homeassistant_waiting_text or "").strip()
        if host.is_homeassistant and str(detail.homeassistant_waiting_text or "").strip()
        else str(detail.waiting_text or "").strip()
    )
    show_all_text = (
        str(detail.homeassistant_show_all_text or "").strip()
        if host.is_homeassistant and str(detail.homeassistant_show_all_text or "").strip()
        else str(detail.show_all_text or "").strip()
    )
    icon_class = (
        str(detail.homeassistant_icon_class or "").strip()
        if host.is_homeassistant and str(detail.homeassistant_icon_class or "").strip()
        else str(detail.icon_class or "mdi-apps").strip()
    )
    return {
        "detail_id": detail.detail_id,
        "title": title,
        "icon_class": icon_class,
        "render_kind": str(detail.render_kind or "list"),
        "waiting_text": waiting_text,
        "show_all_text": show_all_text,
        "span_class": str(detail.span_class or "span6"),
    }


def monitor_detail_snapshot(*, host: Optional[HostDescription] = None) -> list[Dict[str, Any]]:
    host = host or current_host()
    rows: list[Dict[str, Any]] = []
    for integration in _visible_integrations(host):
        for detail in integration.dashboard_details:
            row = _dashboard_detail_snapshot(detail, host=host)
            row["integration_id"] = integration.integration_id
            sort_order = int(integration.sort_order)
            row["sort_order"] = sort_order
            rows.append(row)
    rows.sort(key=lambda row: (int(row.get("sort_order", 100)), str(row.get("detail_id", ""))))
    for row in rows:
        row.pop("sort_order", None)
    return rows


def monitor_detail_payload_snapshot(
    last_metrics: Dict[str, Any], *, host: Optional[HostDescription] = None
) -> Dict[str, Dict[str, Any]]:
    host = host or current_host()
    payloads: Dict[str, Dict[str, Any]] = {}
    metrics = last_metrics if isinstance(last_metrics, dict) else {}
    for integration in _visible_integrations(host):
        if integration.detail_payloads is None:
            continue
        payloads.update(integration.detail_payloads(metrics, host))
    return payloads


def get_registered_commands() -> tuple[CommandSpec, ...]:
    out: list[CommandSpec] = list(_BUILTIN_COMMANDS)
    for integration in _REGISTERED_INTEGRATIONS:
        out.extend(integration.commands)
    return tuple(out)


def get_registered_config_fields() -> tuple[ConfigFieldSpec, ...]:
    out: list[ConfigFieldSpec] = []
    for integration in _REGISTERED_INTEGRATIONS:
        out.extend(integration.config_fields)
    return tuple(out)


def get_registered_secret_config_fields() -> tuple[ConfigFieldSpec, ...]:
    return tuple(field for field in get_registered_config_fields() if field.secret)


def get_registered_secret_config_field_names() -> tuple[str, ...]:
    return tuple(field.name for field in get_registered_secret_config_fields())


def validate_integration_cfg(cfg: Dict[str, Any], cleaners: CleanerSet) -> list[str]:
    errors: list[str] = []
    for integration in _REGISTERED_INTEGRATIONS:
        if integration.validate_cfg is None:
            continue
        errors.extend(integration.validate_cfg(cfg, cleaners))
    return errors


def integration_cfg_to_agent_args(cfg: Dict[str, Any], cleaners: CleanerSet) -> list[str]:
    argv: list[str] = []
    for integration in _REGISTERED_INTEGRATIONS:
        if integration.cfg_to_agent_args is None:
            continue
        argv.extend(integration.cfg_to_agent_args(cfg, cleaners))
    return argv


def poll_integrations(ctx: PollContext) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for integration in _visible_integrations(ctx.host):
        if integration.poll is None:
            continue
        out[integration.integration_id] = integration.poll(ctx)
    return out


def dispatch_integration_command(cmd: str, ctx: CommandContext) -> bool:
    command = match_registered_command(cmd)
    if command is None:
        return False
    for integration in _REGISTERED_INTEGRATIONS:
        if integration.integration_id != command.owner_id:
            continue
        if integration.handle_command is None:
            continue
        if integration.handle_command(cmd, ctx):
            return True
    return False


def _command_matches(spec: CommandSpec, cmd: str) -> bool:
    text = str(cmd or "").strip()
    if not text:
        return False
    text_l = text.lower()
    for pattern in spec.patterns:
        needle = str(pattern or "").strip().lower()
        if not needle:
            continue
        if spec.match_kind == "prefix":
            if text_l.startswith(needle):
                return True
        else:
            if text_l == needle:
                return True
    return False


def match_registered_command(cmd: str) -> Optional[CommandSpec]:
    for spec in get_registered_commands():
        if _command_matches(spec, cmd):
            return spec
    return None


def command_registry_snapshot(*, host: Optional[HostDescription] = None) -> list[Dict[str, Any]]:
    host = host or current_host()
    out: list[Dict[str, Any]] = []
    for spec in _visible_commands(host):
        out.append(
            {
                "command_id": spec.command_id,
                "owner_id": spec.owner_id,
                "patterns": list(spec.patterns),
                "match_kind": spec.match_kind,
                "label": spec.label,
                "destructive": spec.destructive,
                "confirmation_text": spec.confirmation_text or None,
                "homeassistant_enabled": spec.homeassistant_enabled,
            }
        )
    return out


def integration_health_snapshot(polled: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for integration in _REGISTERED_INTEGRATIONS:
        payload = polled.get(integration.integration_id) or {}
        health = payload.get("health")
        if isinstance(health, dict):
            out[integration.integration_id] = dict(health)
            continue
        out[integration.integration_id] = {
            "integration_id": integration.integration_id,
            "enabled": bool(payload.get("enabled", False)),
            "available": None,
            "source": None,
            "last_refresh_ts": None,
            "last_success_ts": None,
            "last_error": None,
            "last_error_ts": None,
            "commands": [spec.command_id for spec in integration.commands],
            "api_ok": payload.get("api_ok"),
        }
    return out


def redact_agent_command_args(argv: Sequence[Any], mask: str = "...") -> list[Any]:
    redacted = list(argv)
    secret_flags = {
        str(field.cli_flag or "").strip()
        for field in get_registered_secret_config_fields()
        if str(field.cli_flag or "").strip()
    }
    if not secret_flags:
        return redacted
    i = 0
    while i < len(redacted):
        part = str(redacted[i] or "")
        if part in secret_flags and i + 1 < len(redacted):
            redacted[i + 1] = mask
            i += 2
            continue
        for flag in secret_flags:
            prefix = flag + "="
            if part.startswith(prefix):
                redacted[i] = prefix + mask
                break
        i += 1
    return redacted
