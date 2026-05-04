from __future__ import annotations

import argparse
import atexit
import html
import importlib
import json
import logging
import math
import os
import re
import secrets
import shlex
import ssl
import sys
import time
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote_plus

from flask import Response, url_for

from .config import (
    _clean_bool,
    _clean_str,
    REDACTED_SECRET_TEXT,
    atomic_write_json,
    cfg_from_form,
    default_webui_config_path,
    ensure_webui_session_secret,
    migrate_legacy_webui_config,
    load_cfg,
    normalize_cfg,
    poll_profile_interval_defaults,
    preserve_secret_fields,
    redact_cfg,
    secret_placeholder_text,
    validate_cfg,
    webui_default_cfg,
)
from .poll_profiles import (
    POLL_PROFILE_CHOICES,
    POLL_PROFILE_LABELS,
    POLL_PROFILE_LUDICROUS,
    POLL_PROFILE_MANUAL,
    POLL_PROFILE_SPORT,
    POLL_PROFILE_STANDARD,
    normalize_poll_profile,
)
from .integrations import (
    get_integration_spec,
    get_registered_integrations,
)
from .metrics import detect_hardware_choices
from .runtime import (
    APP_VERSION,
    HOST_NAME,
    MDI_CODEPOINT_CACHE_PATH,
    MDI_FONT_CSS_URL,
    WEBUI_DEFAULT_PORT,
    _mdi_codepoint_map_cache,
    _mdi_codepoint_map_cache_err,
    _mdi_codepoint_map_lock,
    build_host_power_command_defaults,
    build_host_power_command_previews,
    build_browser_status_payload,
    fmt_ts,
    is_home_assistant_app_mode,
    is_unraid_plugin_mode,
    is_zimaos_plugin_mode,
    RunnerManager,
)
from .serial import list_serial_port_choices, test_serial_open
from .ui_assets import load_host_ui_css, load_host_ui_js


def _asset_version_token(asset_name: str) -> str:
    asset_path = Path(__file__).resolve().parent / str(asset_name or "").strip()
    try:
        return str(int(asset_path.stat().st_mtime))
    except Exception:
        return APP_VERSION


def _normalize_art_or_passthrough(body: bytes, fallback_mimetype: str, source_label: str) -> tuple[bytes, str]:
    try:
        media_art = importlib.import_module("esp_host_bridge.media_art")
        return media_art.normalize_for_device(body)
    except Exception as exc:
        logging.warning(
            "failed to normalize %s artwork (%s); serving upstream bytes",
            source_label,
            exc,
        )
        return body, (fallback_mimetype or "image/jpeg")


def _normalize_ingress_prefix(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    return text.rstrip("/") or "/"


def _apply_ingress_script_name_middleware(app: Any) -> None:
    original_wsgi_app = app.wsgi_app

    def ingress_wsgi_app(environ: dict[str, Any], start_response: Any) -> Any:
        prefix = _normalize_ingress_prefix(
            str(
                environ.get("HTTP_X_INGRESS_PATH")
                or environ.get("HTTP_X_FORWARDED_PREFIX")
                or ""
            )
        )
        if prefix and prefix != "/":
            environ["SCRIPT_NAME"] = prefix
            path_info = str(environ.get("PATH_INFO") or "")
            if path_info.startswith(prefix):
                trimmed = path_info[len(prefix):] or "/"
                environ["PATH_INFO"] = trimmed if trimmed.startswith("/") else f"/{trimmed}"
        return original_wsgi_app(environ, start_response)

    app.wsgi_app = ingress_wsgi_app


def _redir(value: str, key: str = "msg"):
    from flask import redirect

    return redirect(f"{url_for('index')}?{key}={quote_plus(value)}")

def _render_mode_toggle_html() -> str:
    return (
        '<div class="mode-toggle">'
        '<button id="viewSetupBtn" class="secondary" type="button">Setup</button>'
        '<button id="viewMonitorBtn" class="secondary" type="button">Dashboard</button>'
        '<button id="viewLogsBtn" class="secondary" type="button">Logs</button>'
        "</div>"
    )

def _render_theme_toggle_html() -> str:
    return (
        '<div class="theme-toggle" role="group" aria-label="Theme mode">'
        '<button class="active" type="button" data-theme-mode="auto">Auto</button>'
        '<button type="button" data-theme-mode="light">Light</button>'
        '<button type="button" data-theme-mode="dark">Dark</button>'
        "</div>"
    )

def _render_bridge_mark_html() -> str:
    return (
        '<svg viewBox="0 0 24 24" aria-hidden="true">'
        '<path d="M5 15.5V8.8"></path>'
        '<path d="M19 15.5V8.8"></path>'
        '<path d="M7.5 15.5h9"></path>'
        '<path d="M5 9h3.2"></path>'
        '<path d="M15.8 9H19"></path>'
        '<path d="M8.2 9c1.2-2.2 2.3-3.2 3.8-3.2S14.6 6.8 15.8 9"></path>'
        '<circle cx="5" cy="17.8" r="1.2"></circle>'
        '<circle cx="19" cy="17.8" r="1.2"></circle>'
        "</svg>"
    )


def _render_favicon_svg() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="16" fill="#eef4ff"/>'
        '<g fill="none" stroke="#4a86ff" stroke-linecap="round" stroke-linejoin="round" stroke-width="4.2">'
        '<path d="M16 42V24"/>'
        '<path d="M48 42V24"/>'
        '<path d="M22 42h20"/>'
        '<path d="M16 25h8"/>'
        '<path d="M40 25h8"/>'
        '<path d="M24 25c2.7-5 5.2-7.2 8-7.2s5.3 2.2 8 7.2"/>'
        '<circle cx="16" cy="48" r="3"/>'
        '<circle cx="48" cy="48" r="3"/>'
        '</g>'
        '</svg>'
    )


def _integration_title(integration_id: str, homeassistant_mode: bool) -> str:
    spec = get_integration_spec(integration_id)
    if spec is None:
        return integration_id
    if homeassistant_mode and spec.homeassistant_title:
        return spec.homeassistant_title
    return spec.title or integration_id


def _render_config_field_input(
    field: Any,
    cfg: Dict[str, Any],
    homeassistant_mode: bool,
    *,
    row_class: str = "",
) -> str:
    field_name = str(field.name)
    label = str((field.homeassistant_label if homeassistant_mode else field.label) or field_name)
    hint = str((field.homeassistant_hint if homeassistant_mode else field.hint) or "")
    value = cfg.get(field_name, field.default)
    secret_field = bool(getattr(field, "secret", False))

    if homeassistant_mode and getattr(field, "readonly_when_homeassistant", False):
        readonly_value = str(field.homeassistant_value or value or "")
        control = f'<div class="hint" style="margin-bottom:6px;"><code>{html.escape(readonly_value)}</code></div>'
    elif getattr(field, "checkbox", False):
        checked_attr = " checked" if _clean_bool(value, bool(field.default)) else ""
        control = f'<input name="{html.escape(field_name)}" type="checkbox"{checked_attr}>'
    elif str(field.kind) in {"float", "int"}:
        step = str(field.input_step or ("0.1" if str(field.kind) == "float" else "1"))
        number_value = html.escape(str(value))
        default_value = poll_profile_interval_defaults().get(field_name)
        profile_attrs = ""
        if default_value is not None:
            profile_attrs = f' data-profile-interval="1" data-profile-default="{html.escape(str(default_value))}"'
        control = f'<input name="{html.escape(field_name)}" type="number" step="{html.escape(step)}" value="{number_value}"{profile_attrs}>'
    else:
        if secret_field:
            input_attrs = [
                f'name="{html.escape(field_name)}"',
                'type="password"',
                'value=""',
                'autocomplete="off"',
                'spellcheck="false"',
            ]
            placeholder = secret_placeholder_text(bool(_clean_str(value, "")), REDACTED_SECRET_TEXT)
            if placeholder:
                input_attrs.append(f'placeholder="{html.escape(placeholder)}"')
                if hint:
                    hint = (
                        f'{hint} Leave blank to keep the current value. '
                        f'Stored value is masked as <code>{html.escape(placeholder)}</code>.'
                    )
                else:
                    hint = (
                        f'Leave blank to keep the current value. '
                        f'Stored value is masked as <code>{html.escape(placeholder)}</code>.'
                    )
        else:
            input_attrs = [f'name="{html.escape(field_name)}"', 'type="text"', f'value="{html.escape(str(value or ""))}"']
        input_id = str(getattr(field, "input_id", "") or "").strip()
        if input_id:
            input_attrs.append(f'id="{html.escape(input_id)}"')
        input_html = f'<input {" ".join(input_attrs)}>'
        if secret_field:
            reveal_button = (
                '<button class="secret-toggle-btn" type="button" '
                f'data-secret-toggle="{html.escape(field_name)}" '
                f'aria-label="Show {html.escape(label)}" '
                f'title="Show {html.escape(label)}">'
                '<span class="mdi mdi-eye-off-outline" aria-hidden="true"></span>'
                '</button>'
            )
            input_html = (
                '<div class="secret-input-wrap">'
                f'{input_html}'
                f'{reveal_button}'
                '</div>'
            )
        chip_id = str(getattr(field, "chip_id", "") or "").strip()
        if chip_id:
            control = (
                '<div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">'
                f'{input_html}<span id="{html.escape(chip_id)}" class="sensor-chip auto">Auto</span>'
                "</div>"
            )
        else:
            control = input_html

    hint_html = f'<div class="hint">{hint}</div>' if hint else ""
    row_classes = "row"
    if row_class.strip():
        row_classes = f'{row_classes} {html.escape(row_class.strip())}'
    return f'<div class="{row_classes}"><label>{html.escape(label)}</label><div>{control}{hint_html}</div></div>'


def _render_setup_choice_row(choice: Any, *, row_class: str = "") -> str:
    label = html.escape(str(choice.label or "Detected Choices"))
    select_id = html.escape(str(choice.select_id or ""))
    placeholder = html.escape(str(choice.placeholder or "(click Refresh)"))
    refresh_button_id = html.escape(str(choice.refresh_button_id or ""))
    refresh_button_label = html.escape(str(choice.refresh_button_label or "Refresh"))
    result_id = html.escape(str(choice.result_id or ""))
    buttons_html = "".join(
        f'<button id="{html.escape(str(btn.button_id))}" class="secondary" type="button">{html.escape(str(btn.label))}</button>'
        for btn in getattr(choice, "buttons", ()) or ()
    )
    hint = str(getattr(choice, "hint", "") or "")
    hint_html = f'<div class="hint">{hint}</div>' if hint else ""
    row_classes = "row"
    if row_class.strip():
        row_classes = f'{row_classes} {html.escape(row_class.strip())}'
    return (
        f'<div class="{row_classes}"><label>{label}</label><div>'
        '<div class="actions" style="margin-top:0;">'
        f'<select id="{select_id}" style="min-width:280px; flex:1;"><option value="">{placeholder}</option></select>'
        f'<button id="{refresh_button_id}" class="secondary" type="button">{refresh_button_label}</button>'
        f'{buttons_html}</div>{hint_html}<div id="{result_id}" class="hint" style="margin-top:6px;"></div><div id="{result_id}Active" class="hint" style="margin-top:4px;"></div></div></div>'
    )


def _render_setup_panel(
    panel_key: str,
    title: str,
    icon_class: str,
    body_html: str,
    *,
    description: str = "",
    extra_classes: str = "",
) -> str:
    title_html = html.escape(title)
    icon_html = html.escape(icon_class or "mdi-cog-outline")
    desc = str(description or "").strip()
    desc_html = f'<div class="setup-panel-copy">{html.escape(desc)}</div>' if desc else ""
    classes = "setup-panel"
    if extra_classes:
        classes = f"{classes} {extra_classes.strip()}"
    return (
        f'<section class="{classes}" data-setup-panel="{html.escape(panel_key)}">'
        '<div class="setup-panel-head">'
        f'<span class="section-icon setup-panel-icon" aria-hidden="true"><span class="mdi {icon_html}"></span></span>'
        f'<div><div class="setup-panel-title">{title_html}</div>{desc_html}</div>'
        "</div>"
        f'<div class="setup-panel-body">{body_html}</div>'
        "</section>"
    )


def _render_source_group(
    group_key: str,
    title: str,
    icon_text: str,
    rows_html: str,
    *,
    meta_text: str = "",
) -> str:
    meta_html = f'<div class="source-group-meta">{html.escape(meta_text)}</div>' if meta_text else ""
    return (
        f'<section class="source-group" data-source-group="{html.escape(group_key)}">'
        '<div class="source-group-head">'
        f'<div class="source-group-title"><span class="icon" aria-hidden="true">{html.escape(icon_text)}</span>{html.escape(title)}</div>'
        f'{meta_html}'
        '</div>'
        f'{rows_html}'
        '</section>'
    )


def _render_integration_setup_panel(
    cfg: Dict[str, Any], integration_id: str, homeassistant_mode: bool
) -> str:
    spec = get_integration_spec(integration_id)
    if spec is None:
        return ""
    if getattr(spec, "homeassistant_only", False) and not homeassistant_mode:
        return ""
    title = _integration_title(integration_id, homeassistant_mode)
    icon_class = str(spec.icon_class or "mdi-cog-outline")
    section_key = str(spec.section_key or integration_id)
    config_fields = [
        field
        for field in spec.config_fields
        if str(getattr(field, "section_key", "") or "") == section_key
    ]
    setup_choices = [
        choice
        for choice in (getattr(spec, "setup_choices", ()) or ())
        if str(getattr(choice, "section_key", "") or "") == section_key
        and not (homeassistant_mode and bool(getattr(choice, "homeassistant_hidden", False)))
    ]
    zimaos_mode = is_zimaos_plugin_mode() and not homeassistant_mode
    if zimaos_mode and integration_id == "docker":
        config_fields = [
            field for field in config_fields if str(getattr(field, "name", "") or "").strip() != "docker_socket"
        ]
        setup_choices = [
            choice
            for choice in setup_choices
            if str(getattr(choice, "select_id", "") or "").strip() != "dockerSocketSelect"
        ]
    elif zimaos_mode and integration_id == "vms":
        blocked_names = {"virsh_binary", "virsh_uri"}
        blocked_selects = {"virshBinarySelect", "virshUriSelect"}
        config_fields = [
            field
            for field in config_fields
            if str(getattr(field, "name", "") or "").strip() not in blocked_names
        ]
        setup_choices = [
            choice
            for choice in setup_choices
            if str(getattr(choice, "select_id", "") or "").strip() not in blocked_selects
        ]
    rows: list[str] = []
    if integration_id == "host":
        choice_by_select_id = {
            str(getattr(choice, "select_id", "") or "").strip(): choice for choice in setup_choices
        }
        field_by_name = {str(getattr(field, "name", "") or ""): field for field in config_fields}
        network_rows: list[str] = []
        if "iface" in field_by_name:
            network_rows.append(
                _render_config_field_input(
                    field_by_name["iface"],
                    cfg,
                    homeassistant_mode,
                    row_class="source-row",
                )
            )
        iface_choice = choice_by_select_id.get("ifaceSelect")
        if iface_choice is not None:
            network_rows.append(_render_setup_choice_row(iface_choice, row_class="source-row detect-row"))

        disk_rows: list[str] = []
        if "disk_device" in field_by_name:
            disk_rows.append(
                _render_config_field_input(
                    field_by_name["disk_device"],
                    cfg,
                    homeassistant_mode,
                    row_class="source-row",
                )
            )
        if "disk_temp_device" in field_by_name:
            disk_rows.append(
                _render_config_field_input(
                    field_by_name["disk_temp_device"],
                    cfg,
                    homeassistant_mode,
                    row_class="source-row",
                )
            )
        disk_choice = choice_by_select_id.get("diskDeviceSelect")
        if disk_choice is not None:
            disk_rows.append(_render_setup_choice_row(disk_choice, row_class="source-row detect-row"))

        thermal_rows: list[str] = []
        for field_name, select_id in (
            ("cpu_temp_sensor", "cpuTempSensorSelect"),
            ("gpu_sensor", "gpuSensorSelect"),
            ("fan_sensor", "fanSensorSelect"),
        ):
            field = field_by_name.get(field_name)
            if field is not None:
                thermal_rows.append(
                    _render_config_field_input(
                        field,
                        cfg,
                        homeassistant_mode,
                        row_class="source-row",
                    )
                )
            choice = choice_by_select_id.get(select_id)
            if choice is not None:
                thermal_rows.append(_render_setup_choice_row(choice, row_class="source-row detect-row"))

        source_items: list[tuple[str, str, str, str]] = []
        if network_rows:
            source_items.append(
                (
                    "network",
                    "Network",
                    "mdi-lan",
                    _render_source_group(
                        "network",
                        "Network",
                        "N",
                        "".join(network_rows),
                        meta_text="Interface selection and detected adapters.",
                    ),
                )
            )
        if disk_rows:
            source_items.append(
                (
                    "disk",
                    "Disk",
                    "mdi-harddisk",
                    _render_source_group(
                        "disk",
                        "Disk",
                        "D",
                        "".join(disk_rows),
                        meta_text="Storage telemetry and disk temperature mapping.",
                    ),
                )
            )
        if thermal_rows:
            source_items.append(
                (
                    "thermals",
                    "Thermals & Fans",
                    "mdi-thermometer-lines",
                    _render_source_group(
                        "thermals",
                        "Thermals & Fans",
                        "T",
                        "".join(thermal_rows),
                        meta_text="Temperature, GPU, and fan sensor overrides.",
                    ),
                )
            )
        rows = [
            _render_setup_subpane_group(
                "host_sources",
                source_items,
                default_key="network",
            )
        ] if source_items else []
    else:
        rows = [
            _render_config_field_input(field, cfg, homeassistant_mode)
            for field in config_fields
        ]
        rows.extend(_render_setup_choice_row(choice) for choice in setup_choices)
    if not rows:
        return ""
    rows_html = "\n      ".join(rows)
    return _render_setup_panel(
        section_key,
        title,
        icon_class,
        rows_html,
        description="",
    )


def _render_setup_subpane_group(
    group_key: str,
    items: list[tuple[str, str, str, str]],
    *,
    default_key: Optional[str] = None,
) -> str:
    visible_items = [(key, label, icon_class, panel_html) for key, label, icon_class, panel_html in items if panel_html]
    if not visible_items:
        return ""
    first_key = default_key if default_key and any(key == default_key for key, *_ in visible_items) else visible_items[0][0]
    buttons_html = "".join(
        (
            f'<button class="settings-subnav-btn{" active" if key == first_key else ""}" '
            f'type="button" data-subnav-group="{html.escape(group_key)}" data-subnav-target="{html.escape(key)}">'
            f'<span class="mdi {html.escape(icon_class)}" aria-hidden="true"></span>{html.escape(label)}</button>'
        )
        for key, label, icon_class, _ in visible_items
    )
    panes_html = "".join(
        (
            f'<div class="settings-subpane{" active" if key == first_key else ""}" '
            f'data-subpane-group="{html.escape(group_key)}" data-subpane-key="{html.escape(key)}">{panel_html}</div>'
        )
        for key, _, _, panel_html in visible_items
    )
    return (
        f'<div class="settings-subnav-wrap" data-subnav-wrap="{html.escape(group_key)}">'
        f'<div class="settings-subnav">{buttons_html}</div>'
        f'<div class="settings-subpanes">{panes_html}</div>'
        "</div>"
    )


def _render_setup_shell(
    *,
    quick_setup_html: str,
    connection_html: str,
    telemetry_html: str,
    sources_html: str,
    workloads_html: str,
    media_html: str,
    services_html: str,
    power_html: str,
    security_html: str,
    advanced_html: str,
) -> str:
    panes: list[tuple[str, str, str, str]] = [
        ("connection", "Connection", "mdi-usb-port", connection_html + telemetry_html),
        ("sources", "Sources", "mdi-chip", sources_html),
        ("workloads", "Workloads", "mdi-server-outline", workloads_html),
        ("media", "Media", "mdi-play-network", media_html),
        ("services", "Services", "mdi-shield-outline", services_html),
        ("power", "Power", "mdi-power", power_html),
        ("security", "Security", "mdi-lock-outline", security_html),
        ("advanced", "Advanced", "mdi-cog-outline", advanced_html),
    ]
    visible_panes = [(key, label, icon, pane_html) for key, label, icon, pane_html in panes if pane_html.strip()]
    nav_html = "".join(
        (
            f'<button class="settings-nav-btn{" active" if idx == 0 else ""}" type="button" '
            f'data-setup-nav="{html.escape(key)}">'
            f'<span class="mdi {html.escape(icon)}" aria-hidden="true"></span>'
            f'<span class="settings-nav-label">{html.escape(label)}</span>'
            "</button>"
        )
        for idx, (key, label, icon, _) in enumerate(visible_panes)
    )
    pane_html = "".join(
        (
            f'<section class="settings-pane{" active" if idx == 0 else ""}" data-setup-pane="{html.escape(key)}">{content}</section>'
        )
        for idx, (key, _, _, content) in enumerate(visible_panes)
    )
    return (
        '<div class="settings-shell">'
        '<aside class="settings-rail">'
        f'{quick_setup_html}'
        f'<nav class="settings-nav" aria-label="Setup categories">{nav_html}</nav>'
        '</aside>'
        f'<div class="settings-main">{pane_html}</div>'
        '</div>'
    )


def _render_monitor_dashboard_sections(groups: list[dict[str, Any]]) -> str:
    if not groups:
        return '<div class="monitor-note">Waiting for monitor dashboard metadata...</div>'
    sections: list[str] = []
    for group in groups:
        title = html.escape(str(group.get("title") or "Metrics"))
        icon_class = html.escape(str(group.get("icon_class") or "mdi-view-dashboard-outline"))
        span_class = html.escape(str(group.get("span_class") or "span6"))
        cards_html: list[str] = []
        for card in group.get("cards") or []:
            card_id = str(card.get("card_id") or "").strip()
            if not card_id:
                continue
            label = html.escape(str(card.get("label") or card_id))
            subtext = html.escape(str(card.get("subtext") or ""))
            spark_keys = card.get("spark_keys") if isinstance(card.get("spark_keys"), list) else []
            spark_html = f'<svg id="spark{html.escape(card_id)}"></svg>' if spark_keys else ""
            cards_html.append(
                f'<div class="mcard" id="mc{html.escape(card_id)}">'
                f'<div class="metric-label">{label}</div>'
                f'<div class="metric-value" id="mv{html.escape(card_id)}">--</div>'
                f'<div class="metric-sub" id="ms{html.escape(card_id)}">{subtext}</div>'
                f"{spark_html}"
                "</div>"
            )
        sections.append(
            f'<section class="mgroup {span_class}">'
            f'<h3><span class="gicon" aria-hidden="true"><span class="mdi {icon_class}"></span></span>{title}</h3>'
            f'<div class="mgroup-grid">{"".join(cards_html)}</div>'
            "</section>"
        )
    return "".join(sections)


def _render_monitor_detail_sections(details: list[dict[str, Any]]) -> str:
    if not details:
        return '<div class="monitor-note">Waiting for workload detail metadata...</div>'
    sections: list[str] = []
    for detail in details:
        detail_id = str(detail.get("detail_id") or "").strip()
        if not detail_id:
            continue
        title = html.escape(str(detail.get("title") or detail_id))
        span_class = html.escape(str(detail.get("span_class") or "span6"))
        waiting_text = html.escape(str(detail.get("waiting_text") or "Waiting for data..."))
        show_all_text = html.escape(str(detail.get("show_all_text") or "Show all"))
        render_kind = str(detail.get("render_kind") or "status_list")
        if render_kind == "activity_list":
            body = (
                f'<div class="mcard"><div class="metric-sub" id="{html.escape(detail_id)}MoreHint">{waiting_text}</div>'
                f'<div class="activity-empty" id="{html.escape(detail_id)}Empty">{waiting_text}</div>'
                f'<ul class="activity-list" id="{html.escape(detail_id)}PreviewList"></ul>'
                f'<details><summary class="monitor-note">{show_all_text}</summary>'
                f'<ul class="activity-list" id="{html.escape(detail_id)}AllList"></ul></details></div>'
            )
        elif render_kind == "media_session":
            body = (
                f'<div class="mcard"><div class="metric-sub" id="{html.escape(detail_id)}MoreHint">{waiting_text}</div>'
                f'<div class="media-session-card">'
                f'<div class="media-session-art-wrap">'
                f'<img class="media-session-art" id="{html.escape(detail_id)}Art" alt="" hidden>'
                f'<div class="media-session-art-empty" id="{html.escape(detail_id)}ArtEmpty">No artwork</div>'
                f'</div>'
                f'<div class="media-session-meta">'
                f'<div class="media-session-title" id="{html.escape(detail_id)}Title">Nothing Playing</div>'
                f'<div class="media-session-subtitle" id="{html.escape(detail_id)}Subtitle"></div>'
                f'<div class="media-session-row">'
                f'<span class="media-session-state" id="{html.escape(detail_id)}State">Idle</span>'
                f'<span class="media-session-time" id="{html.escape(detail_id)}Time"></span>'
                f'</div>'
                f'<div class="media-session-progress"><div class="media-session-progress-fill" id="{html.escape(detail_id)}ProgressFill"></div></div>'
                f'<div class="media-session-progress-label" id="{html.escape(detail_id)}ProgressLabel">0%</div>'
                f'</div></div></div>'
            )
        elif render_kind == "sab_combined":
            body = (
                f'<div class="mcard sab-combined-card">'
                f'<div class="sab-combined-grid">'
                f'<section class="sab-combined-section">'
                f'<div class="sab-combined-head">'
                f'<div class="sab-combined-label">Queue</div>'
                f'<div class="metric-sub" id="{html.escape(detail_id)}QueueHint">{waiting_text}</div>'
                f'</div>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}QueuePreviewList"></ul>'
                f'<details><summary class="monitor-note">Show all queue items</summary>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}QueueAllList"></ul></details>'
                f'</section>'
                f'<section class="sab-combined-section">'
                f'<div class="sab-combined-head">'
                f'<div class="sab-combined-label">Recent History</div>'
                f'<div class="metric-sub" id="{html.escape(detail_id)}HistoryHint">{waiting_text}</div>'
                f'</div>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}HistoryPreviewList"></ul>'
                f'<details><summary class="monitor-note">Show recent history</summary>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}HistoryAllList"></ul></details>'
                f'</section>'
                f'</div></div>'
            )
        else:
            body = (
                f'<div class="mcard"><div class="metric-sub" id="{html.escape(detail_id)}MoreHint">{waiting_text}</div>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}PreviewList"></ul>'
                f'<details><summary class="monitor-note">{show_all_text}</summary>'
                f'<ul class="docker-list" id="{html.escape(detail_id)}AllList"></ul></details></div>'
            )
        sections.append(
            f'<section class="mgroup {span_class}">'
            f'<h3><span class="gicon" aria-hidden="true"><span class="mdi mdi-apps"></span></span>{title}</h3>'
            f'<div class="mgroup-grid">{body}</div></section>'
        )
    return "".join(sections)


def _split_monitor_detail_sections(details: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    workload_sections: list[dict[str, Any]] = []
    activity_sections: list[dict[str, Any]] = []
    sidebar_sections: list[dict[str, Any]] = []
    for detail in details:
        render_kind = str(detail.get("render_kind") or "status_list").strip().lower()
        if render_kind == "media_session":
            sidebar_sections.append(detail)
        elif render_kind in {"activity_list", "sab_combined"}:
            activity_sections.append(detail)
        else:
            workload_sections.append(detail)
    return workload_sections, activity_sections, sidebar_sections


def _now_playing_source_text(detail: dict[str, Any]) -> str:
    detail_id = str(detail.get("detail_id") or "").strip().lower()
    if detail_id.startswith("plex"):
        return "Plex"
    if detail_id.startswith("jellyfin"):
        return "Jellyfin"
    return "Media"


def _render_now_playing_compact_card(detail: dict[str, Any], payloads: dict[str, Any]) -> str:
    detail_id = str(detail.get("detail_id") or "").strip()
    payload = payloads.get(detail_id) or {}
    hint = html.escape(str(payload.get("hint") or detail.get("waiting_text") or "Waiting for media session data..."))
    title = html.escape(str(payload.get("title") or "Nothing Playing"))
    subtitle = html.escape(str(payload.get("subtitle") or ""))
    state_text = html.escape(str(payload.get("state_text") or "Idle"))
    time_text = html.escape(str(payload.get("time_text") or ""))
    try:
        progress_pct = max(0, min(100, int(round(float(payload.get("progress_pct") or 0)))))
    except Exception:
        progress_pct = 0
    source_text = html.escape(_now_playing_source_text(detail))
    safe_id = html.escape(detail_id)
    return (
        '<section class="now-playing-media-card">'
        '<div class="now-playing-media-head">'
        f'<span class="now-playing-media-source" id="{safe_id}CompactSource">{source_text}</span>'
        f'<span class="monitor-note" id="{safe_id}CompactHint">{hint}</span>'
        '</div>'
        '<div class="media-session-card now-playing-media-body">'
        f'<div class="media-session-art-wrap now-playing-media-art-wrap"><img class="media-session-art" id="{safe_id}CompactArt" alt="" hidden>'
        f'<div class="media-session-art-empty" id="{safe_id}CompactArtEmpty">No artwork</div></div>'
        '<div class="media-session-meta now-playing-media-meta">'
        f'<div class="media-session-title now-playing-media-title" id="{safe_id}CompactTitle">{title}</div>'
        f'<div class="media-session-subtitle now-playing-media-subtitle" id="{safe_id}CompactSubtitle">{subtitle}</div>'
        '<div class="media-session-row">'
        f'<span class="media-session-state" id="{safe_id}CompactState">{state_text}</span>'
        f'<span class="media-session-time" id="{safe_id}CompactTime">{time_text}</span>'
        '</div>'
        f'<div class="media-session-progress"><div class="media-session-progress-fill" id="{safe_id}CompactProgressFill" style="width:{progress_pct}%;"></div></div>'
        f'<div class="media-session-progress-label" id="{safe_id}CompactProgressLabel">{progress_pct}%</div>'
        '</div></div>'
        '</section>'
    )


def _render_now_playing_compact(details: list[dict[str, Any]], payloads: dict[str, Any]) -> str:
    media_details = [
        detail
        for detail in details
        if str(detail.get("render_kind") or "").strip().lower() == "media_session"
    ]
    if not media_details:
        return ""
    cards_html = "".join(_render_now_playing_compact_card(detail, payloads) for detail in media_details)
    return (
        '<section class="now-playing-compact-card">'
        '<div class="now-playing-compact-head">'
        '<div class="now-playing-compact-titlewrap">'
        '<span class="gicon" aria-hidden="true"><span class="mdi mdi-apps"></span></span>'
        '<span class="now-playing-compact-label">Now Playing</span>'
        '</div>'
        '</div>'
        f'<div class="now-playing-compact-grid">{cards_html}</div>'
        '</section>'
    )


def _dashboard_status_class(value: str) -> str:
    text = str(value or "").strip().lower()
    if text in {"running", "connected", "live", "ready", "awake"}:
        return "ok"
    if text in {"stopped", "disconnected", "stale", "offline", "sleeping"}:
        return "danger"
    if text in {"delayed", "waiting", "unknown", "--"}:
        return "warn"
    return ""


def _dashboard_wifi_signal_class(rssi_raw: Any) -> str:
    try:
        rssi = float(rssi_raw)
    except Exception:
        return "warn"
    if rssi >= -67.0:
        return "ok"
    if rssi >= -78.0:
        return "warn"
    return "danger"


def _dashboard_wifi_signal_text(rssi_raw: Any) -> str:
    try:
        rssi = float(rssi_raw)
    except Exception:
        return "--"
    return f"{int(round(rssi))} dBm"


def _fmt_uptime_short(value: Any) -> str:
    try:
        x = max(0.0, float(value))
    except Exception:
        return "--"
    if x < 60.0:
        return f"{round(x)}s"
    if x < 3600.0:
        return f"{round(x / 60.0)}m"
    if x < 86400.0:
        return f"{round(x / 3600.0)}h"
    return f"{round(x / 86400.0)}d"


def _platform_mode_label(value: Any) -> str:
    mode = str(value or "").strip().lower().replace("-", "").replace("_", "")
    if mode == "homeassistant":
        return "Home Assistant"
    if mode == "unraid":
        return "Unraid"
    if mode == "zimaos":
        return "ZimaOS"
    return "Standalone"


def _render_dashboard_status_row(st: dict[str, Any]) -> str:
    comm = st.get("comm_status") if isinstance(st.get("comm_status"), dict) else {}
    esp = st.get("esp_status") if isinstance(st.get("esp_status"), dict) else {}
    age_raw = st.get("last_metrics_age_s")
    try:
        age = float(age_raw)
    except Exception:
        age = float("nan")

    agent_text = "Running" if st.get("running") else "Stopped"
    serial_connected = comm.get("serial_connected")
    serial_text = "Live" if serial_connected is True else "Offline" if serial_connected is False else "Unknown"
    wifi_state = str(esp.get("wifi_state") or "").strip().upper()
    wifi_text = "Connected" if wifi_state == "CONNECTED" else "Offline" if wifi_state == "DISCONNECTED" else "Unknown"
    wifi_ip = str(esp.get("wifi_ip") or "").strip() or "--"
    wifi_ip_class = "ok" if wifi_ip != "--" else "warn" if wifi_state == "CONNECTED" else "danger"
    wifi_signal_text = _dashboard_wifi_signal_text(esp.get("wifi_rssi_dbm"))
    wifi_signal_class = _dashboard_wifi_signal_class(esp.get("wifi_rssi_dbm")) if wifi_text == "Connected" else _dashboard_status_class(wifi_text)
    if not math.isfinite(age):
        telemetry_text = "Waiting"
    elif age <= 3:
        telemetry_text = "Live"
    elif age <= 10:
        telemetry_text = "Delayed"
    else:
        telemetry_text = "Stale"
    display_sleeping = esp.get("display_sleeping")
    display_text = "Sleeping" if display_sleeping is True else "Awake" if display_sleeping is False else "Display --"
    mode_text = _platform_mode_label(st.get("platform_mode"))

    return (
        '<section class="dashboard-status-row" aria-label="Bridge status">'
        '<div class="status-grid status-grid-inline">'
        f'<div class="status-box"><div class="k">Agent</div><div class="v {html.escape(_dashboard_status_class(agent_text))}" data-live-status="agent">{html.escape(agent_text)}</div></div>'
        f'<div class="status-box"><div class="k">Serial</div><div class="v {html.escape(_dashboard_status_class(serial_text))}" data-live-status="serial">{html.escape(serial_text)}</div></div>'
        f'<div class="status-box"><div class="k">ESP Wi-Fi</div><div class="v {html.escape(_dashboard_status_class(wifi_text))}" data-live-status="wifi">{html.escape(wifi_text)}</div></div>'
        f'<div class="status-box"><div class="k">Telemetry</div><div class="v {html.escape(_dashboard_status_class(telemetry_text))}" data-live-status="telemetry">{html.escape(telemetry_text)}</div></div>'
        f'<div class="status-box"><div class="k">Wi-Fi IP</div><div class="v v-sm {html.escape(wifi_ip_class)}" data-live-status="wifi-ip">{html.escape(wifi_ip)}</div></div>'
        f'<div class="status-box"><div class="k">Wi-Fi Signal</div><div class="v v-sm {html.escape(wifi_signal_class)}" data-live-status="wifi-signal">{html.escape(wifi_signal_text)}</div></div>'
        f'<div class="status-box"><div class="k">Mode</div><div class="v v-sm ok" data-live-status="platform-mode">{html.escape(mode_text)}</div></div>'
        f'<div class="status-box"><div class="k">Display</div><div class="v {html.escape(_dashboard_status_class(display_text))}" data-live-status="display">{html.escape(display_text)}</div></div>'
        '</div>'
        '</section>'
    )


def _render_speed_profile_switch(st: dict[str, Any]) -> str:
    profile = normalize_poll_profile(st.get("poll_profile"))
    buttons = []
    for key in (
        POLL_PROFILE_STANDARD,
        POLL_PROFILE_SPORT,
        POLL_PROFILE_LUDICROUS,
        POLL_PROFILE_MANUAL,
    ):
        label = POLL_PROFILE_LABELS.get(key, key.title())
        active = " active" if profile == key else ""
        pressed = "true" if profile == key else "false"
        buttons.append(
            f'<button class="speed-profile-btn{active}" type="button" data-speed-profile="{html.escape(key)}" aria-pressed="{pressed}">{html.escape(label)}</button>'
        )
    label = POLL_PROFILE_LABELS.get(profile, POLL_PROFILE_LABELS[POLL_PROFILE_STANDARD])
    return (
        '<section class="speed-profile-panel" aria-label="Speed profile">'
        '<div class="speed-profile-head">'
        '<div class="speed-profile-title"><span class="mdi mdi-speedometer" aria-hidden="true"></span>Speed Profile</div>'
        f'<div id="speedProfileStatus" class="speed-profile-status">{html.escape(label)}</div>'
        '</div>'
        f'<div id="speedProfileSwitch" class="speed-profile-switch">{"".join(buttons)}</div>'
        '</section>'
    )


def _render_live_status_card(
    st: dict[str, Any],
    *,
    start_action: str,
    restart_action: str,
    stop_action: str,
    index_action: str,
    logout_action: str,
    auth_required: bool,
) -> str:
    return f"""
    <section class="side-card">
      <div class="side-card-head">
        <div>
          <div class="side-card-title">Bridge Status</div>
        </div>
      </div>
      <div class="status-grid">
        <div class="status-box">
          <div class="k">Agent</div>
          <div class="v" id="statusAgent" data-live-status="agent">{'Running' if st['running'] else 'Stopped'}</div>
        </div>
        <div class="status-box">
          <div class="k">Serial</div>
          <div class="v" id="serialHealth" data-live-status="serial">Unknown</div>
        </div>
        <div class="status-box">
          <div class="k">ESP Wi-Fi</div>
          <div class="v" id="espWifiStatus" data-live-status="wifi">--</div>
        </div>
        <div class="status-box">
          <div class="k">Telemetry</div>
          <div class="v" id="telemetryHealth" data-live-status="telemetry">Waiting</div>
        </div>
        <div class="status-box">
          <div class="k">Wi-Fi IP</div>
          <div class="v v-sm" id="espWifiIpStatus" data-live-status="wifi-ip">--</div>
        </div>
        <div class="status-box">
          <div class="k">Wi-Fi Signal</div>
          <div class="v v-sm" id="espWifiSignalStatus" data-live-status="wifi-signal">--</div>
        </div>
        <div class="status-box">
          <div class="k">Mode</div>
          <div class="v v-sm ok" id="platformModeStatus" data-live-status="platform-mode">{html.escape(_platform_mode_label(st.get("platform_mode")))}</div>
        </div>
        <div class="status-box">
          <div class="k">Display</div>
          <div class="v" id="displaySleepStatus" data-live-status="display">--</div>
        </div>
      </div>
      <div class="actions side-actions" style="margin: 0;">
        <form method="post" action="{html.escape(start_action)}" style="display:inline;"><button class="secondary" type="submit">Start</button></form>
        <form method="post" action="{html.escape(restart_action)}" style="display:inline;"><button type="submit">Restart</button></form>
        <form method="post" action="{html.escape(stop_action)}" style="display:inline;"><button class="danger" type="submit">Stop</button></form>
        <form method="get" action="{html.escape(index_action)}" style="display:inline;"><button class="secondary" type="submit">Refresh</button></form>
        {'<form method="post" action="' + html.escape(logout_action) + '" style="display:inline;"><button class="secondary" type="submit">Sign Out</button></form>' if auth_required else ''}
      </div>
    </section>
    """


def _preview_page_map(preview_ui: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = preview_ui.get("pages") if isinstance(preview_ui, dict) else {}
    return rows if isinstance(rows, dict) else {}


def _render_preview_tabs(preview_ui: dict[str, Any]) -> str:
    tabs = preview_ui.get("tabs") if isinstance(preview_ui, dict) else []
    if not isinstance(tabs, list):
        tabs = []
    buttons: list[str] = []
    for tab in tabs:
        page_id = str(tab.get("page_id") or "").strip()
        if not page_id:
            continue
        label = html.escape(str(tab.get("label") or page_id))
        icon_class = html.escape(str(tab.get("icon_class") or "mdi-application-outline"))
        buttons.append(
            f'<button class="secondary" type="button" data-esp-page="{html.escape(page_id)}">'
            f'<span class="mdi {icon_class}" aria-hidden="true"></span>{label}</button>'
        )
    return "".join(buttons)


def _render_preview_home_buttons(preview_ui: dict[str, Any], parent_page: str = "home") -> str:
    launcher_buttons = preview_ui.get("launcher_buttons") if isinstance(preview_ui, dict) else {}
    if isinstance(launcher_buttons, dict):
        buttons = launcher_buttons.get(parent_page)
    else:
        buttons = None
    if not isinstance(buttons, list):
        buttons = preview_ui.get("home_buttons") if isinstance(preview_ui, dict) and parent_page == "home" else []
    if not isinstance(buttons, list):
        buttons = []
    rows: list[str] = []
    for button in buttons:
        target_page = str(button.get("target_page") or "").strip()
        position = str(button.get("position") or "").strip()
        if not target_page or not position:
            continue
        title = html.escape(str(button.get("title") or target_page))
        icon_class = html.escape(str(button.get("icon_class") or "mdi-circle-outline"))
        long_target_page = str(button.get("long_target_page") or "").strip()
        long_attr = f' data-esp-long-nav="{html.escape(long_target_page)}"' if long_target_page else ""
        rows.append(
            f'<div class="esp-home-btn {html.escape(position)}" data-esp-nav="{html.escape(target_page)}"{long_attr} title="{title}">'
            f'<span class="mdi {icon_class}"></span></div>'
        )
    return "".join(rows)


def _preview_modal_meta(preview_ui: dict[str, Any], target: str) -> dict[str, Any]:
    modals = preview_ui.get("modals") if isinstance(preview_ui, dict) else {}
    modal = modals.get(target) if isinstance(modals, dict) else None
    return modal if isinstance(modal, dict) else {}


def _render_preview_page(page: dict[str, Any]) -> str:
    page_id = str(page.get("page_id") or "").strip()
    dom_id = html.escape(str(page.get("dom_id") or ""))
    active_class = " active" if page_id == "home" else ""
    render_kind = str(page.get("render_kind") or "blank").strip()
    render_data = page.get("render_data") if isinstance(page.get("render_data"), dict) else {}

    if render_kind == "home":
        buttons_id = html.escape(str(render_data.get("buttons_id") or "espHomeNavButtons"))
        center_icon_class = html.escape(str(render_data.get("center_icon_class") or "mdi-database-outline"))
        body = (
            '<div class="esp-home-full">'
            '<div class="esp-home-canvas">'
            '<div class="esp-home-cross-v top"></div>'
            '<div class="esp-home-cross-v bottom"></div>'
            '<div class="esp-home-cross-h left"></div>'
            '<div class="esp-home-cross-h right"></div>'
            '<div class="esp-home-ring"></div>'
            f'<div id="{buttons_id}"></div>'
            f'<div class="esp-home-center" title="Screen Saver"><span class="mdi {center_icon_class}"></span></div>'
            '</div></div>'
        )
    elif render_kind == "dual_metric_graph":
        left_label = html.escape(str(render_data.get("left_label") or ""))
        left_value_id = html.escape(str(render_data.get("left_value_id") or ""))
        left_unit = html.escape(str(render_data.get("left_unit") or ""))
        left_dot_class = html.escape(str(render_data.get("left_dot_class") or "left"))
        right_label = html.escape(str(render_data.get("right_label") or ""))
        right_value_id = html.escape(str(render_data.get("right_value_id") or ""))
        right_unit = html.escape(str(render_data.get("right_unit") or ""))
        right_dot_class = html.escape(str(render_data.get("right_dot_class") or "right"))
        graph_id = html.escape(str(render_data.get("graph_id") or ""))
        loading_id = html.escape(str(render_data.get("loading_id") or ""))
        scale_id = html.escape(str(render_data.get("scale_id") or ""))
        scale_html = f'<div class="esp-sys-scale" id="{scale_id}">1 MB/s</div>' if scale_id else ""
        body = (
            '<div class="esp-dualmetric-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-dualmetric-card">'
            '<div class="esp-dualmetric-stats">'
            f'<div class="esp-dualmetric-dot {left_dot_class}"></div>'
            f'<div class="esp-dualmetric-lbl left">{left_label}</div>'
            f'<div class="esp-dualmetric-val left" id="{left_value_id}">--</div>'
            f'<div class="esp-dualmetric-unit left">{left_unit}</div>'
            f'<div class="esp-dualmetric-dot {right_dot_class}"></div>'
            f'<div class="esp-dualmetric-lbl right">{right_label}</div>'
            f'<div class="esp-dualmetric-val right" id="{right_value_id}">--</div>'
            f'<div class="esp-dualmetric-unit right">{right_unit}</div>'
            '</div>'
            '<div class="esp-sys-chartbox">'
            f'<div id="{graph_id}"></div>'
            f'<div class="esp-sys-loading" id="{loading_id}">Loading...</div>'
            f'{scale_html}'
            '</div></div></div>'
        )
    elif render_kind == "system_graph":
        left_label = html.escape(str(render_data.get("left_label") or "CPU"))
        left_value_id = html.escape(str(render_data.get("left_value_id") or ""))
        left_unit = html.escape(str(render_data.get("left_unit") or "%"))
        right_label = html.escape(str(render_data.get("right_label") or "MEMORY"))
        right_value_id = html.escape(str(render_data.get("right_value_id") or ""))
        right_unit = html.escape(str(render_data.get("right_unit") or "%"))
        graph_id = html.escape(str(render_data.get("graph_id") or ""))
        loading_id = html.escape(str(render_data.get("loading_id") or ""))
        body = (
            '<div class="esp-sys-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-sys-card">'
            '<div class="esp-sys-stats">'
            '<div class="esp-sys-dot cpu"></div>'
            f'<div class="esp-sys-t" style="left:42px; top:12px;">{left_label}</div>'
            f'<div class="esp-sys-v" id="{left_value_id}" style="left:42px; top:22px;">--</div>'
            f'<div class="esp-sys-u cpu">{left_unit}</div>'
            '<div class="esp-sys-dot mem"></div>'
            f'<div class="esp-sys-t" style="left:226px; top:12px;">{right_label}</div>'
            f'<div class="esp-sys-v mem" id="{right_value_id}" style="left:226px; top:22px;">--</div>'
            f'<div class="esp-sys-u mem">{right_unit}</div>'
            '</div>'
            '<div class="esp-sys-chartbox">'
            f'<div id="{graph_id}"></div>'
            f'<div class="esp-sys-loading" id="{loading_id}">Loading...</div>'
            '</div></div></div>'
        )
    elif render_kind == "metric_graph":
        dot_class = html.escape(str(render_data.get("dot_class") or ""))
        value_class = html.escape(str(render_data.get("value_class") or ""))
        metric_title = html.escape(str(render_data.get("metric_title") or "Metric"))
        value_id = html.escape(str(render_data.get("value_id") or ""))
        unit = html.escape(str(render_data.get("unit") or ""))
        graph_id = html.escape(str(render_data.get("graph_id") or ""))
        loading_id = html.escape(str(render_data.get("loading_id") or ""))
        body = (
            '<div class="esp-metric-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-metric-card">'
            '<div class="esp-metric-stats">'
            f'<div class="esp-metric-dot{dot_class}"></div>'
            f'<div class="esp-metric-title">{metric_title}</div>'
            f'<div class="esp-metric-value{value_class}" id="{value_id}">--</div>'
            f'<div class="esp-metric-unit">{unit}</div>'
            '</div>'
            '<div class="esp-sys-chartbox">'
            f'<div id="{graph_id}"></div>'
            f'<div class="esp-sys-loading" id="{loading_id}">Loading...</div>'
            '</div></div></div>'
        )
    elif render_kind == "workload_list":
        rows_id = html.escape(str(render_data.get("rows_id") or ""))
        empty_id = html.escape(str(render_data.get("empty_id") or ""))
        icon_class = html.escape(str(page.get("home_button_icon_class") or page.get("tab_icon_class") or "mdi-puzzle-outline"))
        body = (
            '<div class="esp-workload-page">'
            '<div class="esp-page-hint"></div>'
            f'<div class="esp-workload-list" id="{rows_id}"></div>'
            f'<div class="esp-workload-empty" id="{empty_id}" hidden>'
            f'<div class="esp-workload-empty-icon"><span class="mdi {icon_class}"></span></div>'
            '<div class="esp-workload-empty-title"></div>'
            '<div class="esp-workload-empty-subtitle"></div>'
            '</div></div>'
        )
    elif render_kind == "sabnzbd":
        status_id = html.escape(str(render_data.get("status_id") or ""))
        speed_id = html.escape(str(render_data.get("speed_id") or ""))
        queue_rows_id = html.escape(str(render_data.get("queue_rows_id") or ""))
        queue_empty_id = html.escape(str(render_data.get("queue_empty_id") or ""))
        history_rows_id = html.escape(str(render_data.get("history_rows_id") or ""))
        history_empty_id = html.escape(str(render_data.get("history_empty_id") or ""))
        body = (
            '<div class="esp-sab-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-sab-card">'
            '<div class="esp-sab-top">'
            '<div class="esp-sab-stat"><div class="esp-sab-stat-label">STATUS</div>'
            f'<div class="esp-sab-stat-value" id="{status_id}">--</div></div>'
            '<div class="esp-sab-stat"><div class="esp-sab-stat-label">SPEED</div>'
            f'<div class="esp-sab-stat-value" id="{speed_id}">--</div></div>'
            '</div>'
            '<div class="esp-sab-sections">'
            '<div class="esp-sab-section">'
            '<div class="esp-sab-section-title">CURRENT</div>'
            f'<div class="esp-sab-empty" id="{queue_empty_id}">No queue items</div>'
            f'<div class="esp-sab-list" id="{queue_rows_id}"></div>'
            '</div>'
            '<div class="esp-sab-section">'
            '<div class="esp-sab-section-title">HISTORY</div>'
            f'<div class="esp-sab-empty" id="{history_empty_id}">No recent history</div>'
            f'<div class="esp-sab-list" id="{history_rows_id}"></div>'
            '</div>'
            '</div>'
            '</div></div>'
        )
    elif render_kind == "pihole":
        status_id = html.escape(str(render_data.get("status_id") or ""))
        queries_id = html.escape(str(render_data.get("queries_id") or ""))
        blocked_id = html.escape(str(render_data.get("blocked_id") or ""))
        pct_id = html.escape(str(render_data.get("pct_id") or ""))
        clients_id = html.escape(str(render_data.get("clients_id") or ""))
        domains_id = html.escape(str(render_data.get("domains_id") or ""))
        detail_id = html.escape(str(render_data.get("detail_id") or ""))
        body = (
            '<div class="esp-pihole-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-pihole-card">'
            '<div class="esp-pihole-head">'
            '<div class="esp-pihole-stat"><div class="esp-pihole-stat-label">BLOCKING</div>'
            f'<div class="esp-pihole-stat-value" id="{status_id}">--</div></div>'
            '</div>'
            '<div class="esp-pihole-grid">'
            '<div class="esp-pihole-metric"><div class="esp-pihole-metric-label">QUERIES</div>'
            f'<div class="esp-pihole-metric-value" id="{queries_id}">--</div></div>'
            '<div class="esp-pihole-metric"><div class="esp-pihole-metric-label">BLOCKED</div>'
            f'<div class="esp-pihole-metric-value" id="{blocked_id}">--</div></div>'
            '<div class="esp-pihole-metric"><div class="esp-pihole-metric-label">% BLOCKED</div>'
            f'<div class="esp-pihole-metric-value" id="{pct_id}">--</div></div>'
            '<div class="esp-pihole-metric"><div class="esp-pihole-metric-label">CLIENTS</div>'
            f'<div class="esp-pihole-metric-value" id="{clients_id}">--</div></div>'
            '</div>'
            f'<div class="esp-pihole-detail" id="{domains_id}">Waiting for Pi-hole data</div>'
            f'<div class="esp-pihole-subdetail" id="{detail_id}">Waiting for Host Bridge</div>'
            '</div></div>'
        )
    elif render_kind == "pihole_ctrl_1":
        badge_id = html.escape(str(render_data.get("badge_id") or ""))
        state_id = html.escape(str(render_data.get("state_id") or ""))
        detail_id = html.escape(str(render_data.get("detail_id") or ""))
        body = (
            '<div class="esp-pihole-page esp-pihole-control-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-pihole-card esp-pihole-control-card">'
            '<div class="esp-pihole-head">'
            '<div class="esp-pihole-stat"><div class="esp-pihole-stat-label">STATUS</div>'
            f'<div class="esp-pihole-stat-value" id="{badge_id}">WAITING</div></div>'
            '</div>'
            f'<div class="esp-pihole-detail esp-pihole-control-title" id="{state_id}">Waiting for Pi-hole data</div>'
            f'<div class="esp-pihole-subdetail esp-pihole-control-subdetail" id="{detail_id}">Use a control button</div>'
            '<div class="esp-pihole-actions">'
            '<button class="esp-pihole-action positive" type="button" data-esp-preview-surface="pihole" data-esp-preview-command="pihole_block_on">Enable Blocking</button>'
            '<button class="esp-pihole-action danger" type="button" data-esp-preview-surface="pihole" data-esp-preview-command="pihole_block_off">Disable Blocking</button>'
            '</div>'
            '</div></div>'
        )
    elif render_kind == "pihole_ctrl_2":
        badge_id = html.escape(str(render_data.get("badge_id") or ""))
        state_id = html.escape(str(render_data.get("state_id") or ""))
        detail_id = html.escape(str(render_data.get("detail_id") or ""))
        body = (
            '<div class="esp-pihole-page esp-pihole-control-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-pihole-card esp-pihole-control-card">'
            '<div class="esp-pihole-head">'
            '<div class="esp-pihole-stat"><div class="esp-pihole-stat-label">STATUS</div>'
            f'<div class="esp-pihole-stat-value" id="{badge_id}">WAITING</div></div>'
            '</div>'
            f'<div class="esp-pihole-detail esp-pihole-control-title" id="{state_id}">Restart Pi-hole DNS</div>'
            f'<div class="esp-pihole-subdetail esp-pihole-control-subdetail" id="{detail_id}">Use the control button</div>'
            '<div class="esp-pihole-actions">'
            '<button class="esp-pihole-action primary" type="button" data-esp-preview-surface="pihole" data-esp-preview-command="pihole_restart_dns">Restart DNS</button>'
            '</div>'
            '</div></div>'
        )
    elif render_kind in {"plex_now_playing", "jellyfin_now_playing"}:
        art_id = html.escape(str(render_data.get("art_id") or ""))
        title_id = html.escape(str(render_data.get("title_id") or ""))
        subtitle_id = html.escape(str(render_data.get("subtitle_id") or ""))
        status_id = html.escape(str(render_data.get("status_id") or ""))
        time_id = html.escape(str(render_data.get("time_id") or ""))
        progress_label_id = html.escape(str(render_data.get("progress_label_id") or ""))
        progress_fill_id = html.escape(str(render_data.get("progress_fill_id") or ""))
        empty_id = html.escape(str(render_data.get("empty_id") or ""))
        body = (
            '<div class="esp-plex-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-plex-card">'
            '<div class="esp-plex-art-wrap">'
            f'<img class="esp-plex-art" id="{art_id}" alt="" hidden>'
            f'<div class="esp-plex-empty" id="{empty_id}">No art</div>'
            '</div>'
            '<div class="esp-plex-meta">'
            f'<div class="esp-plex-title" id="{title_id}">Nothing Playing</div>'
            f'<div class="esp-plex-subtitle" id="{subtitle_id}"></div>'
            '<div class="esp-plex-row">'
            f'<div class="esp-plex-state" id="{status_id}">Idle</div>'
            f'<div class="esp-plex-time" id="{time_id}"></div>'
            '</div>'
            '<div class="esp-plex-progress"><div class="esp-plex-progress-fill" id="' + progress_fill_id + '"></div></div>'
            f'<div class="esp-plex-progress-label" id="{progress_label_id}">0%</div>'
            '</div></div></div>'
        )
    elif render_kind == "activity_list":
        rows_id = html.escape(str(render_data.get("rows_id") or ""))
        empty_id = html.escape(str(render_data.get("empty_id") or ""))
        body = (
            '<div class="esp-activity-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-activity-card">'
            f'<div class="esp-activity-empty" id="{empty_id}">Waiting for recent activity...</div>'
            f'<div class="esp-activity-rows" id="{rows_id}"></div>'
            '</div></div>'
        )
    elif render_kind == "uptime":
        status_id = html.escape(str(render_data.get("status_id") or ""))
        value_id = html.escape(str(render_data.get("value_id") or ""))
        body = (
            '<div class="esp-uptime-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-uptime-card">'
            f'<div class="esp-uptime-status" id="{status_id}"></div>'
            f'<div class="esp-uptime-value" id="{value_id}">--</div>'
            '</div></div>'
        )
    elif render_kind == "hostname":
        value_id = html.escape(str(render_data.get("value_id") or ""))
        waiting_text = html.escape(str(render_data.get("waiting_text") or "Waiting for host..."))
        body = (
            '<div class="esp-hostname-page">'
            '<div class="esp-page-hint"></div>'
            '<div class="esp-hostname-card">'
            f'<div class="esp-hostname-value" id="{value_id}">{waiting_text}</div>'
            '</div></div>'
        )
    elif render_kind == "brightness":
        label = html.escape(str(render_data.get("label") or "Screen Brightness"))
        fill_id = html.escape(str(render_data.get("fill_id") or ""))
        knob_id = html.escape(str(render_data.get("knob_id") or ""))
        value_id = html.escape(str(render_data.get("value_id") or ""))
        body = (
            '<div class="esp-settings1-page">'
            '<div class="esp-page-hint"></div>'
            f'<div class="esp-settings1-label">{label}</div>'
            '<div class="esp-settings1-slider">'
            '<div class="esp-settings1-track">'
            f'<div class="esp-settings1-fill" id="{fill_id}"></div>'
            f'<div class="esp-settings1-knob" id="{knob_id}"></div>'
            '</div></div>'
            f'<div class="esp-settings1-value" id="{value_id}">255</div>'
            '</div>'
        )
    elif render_kind == "power":
        status_id = html.escape(str(render_data.get("status_id") or ""))
        body = (
            '<div class="esp-power-exact">'
            '<div class="esp-page-hint"></div>'
            f'<div class="esp-power-status" id="{status_id}" hidden></div>'
            '<div class="esp-power-btn shutdown">Shutdown</div>'
            '<div class="esp-power-btn restart">Restart</div>'
            '</div>'
        )
    else:
        body = '<div class="esp-page-hint"></div>'

    return f'<div class="esp-page{active_class}" id="{dom_id}">{body}</div>'


def _render_preview_pages(preview_ui: dict[str, Any]) -> str:
    page_map = _preview_page_map(preview_ui)
    page_order = preview_ui.get("page_order") if isinstance(preview_ui, dict) else []
    if not isinstance(page_order, list):
        page_order = []
    rows: list[str] = []
    for page_id in page_order:
        page = page_map.get(str(page_id))
        if isinstance(page, dict):
            rows.append(_render_preview_page(page))
    return "".join(rows)


def _render_summary_bar(chips: list[dict[str, Any]]) -> str:
    if not chips:
        return ""
    return "".join(
        f'<div class="summary-chip"><div class="k">{html.escape(str(chip.get("label") or chip.get("chip_id") or "Summary"))}</div>'
        f'<div class="v" id="sum{html.escape(str(chip.get("chip_id") or "Value"))}">--</div></div>'
        for chip in chips
    )


def _render_preview_cards(cards: list[dict[str, Any]]) -> str:
    if not cards:
        return '<div class="metric-card"><div class="metric-label">Telemetry</div><div class="metric-value">Waiting...</div><div class="metric-sub">No preview metadata</div></div>'
    return "".join(
        f'<div class="metric-card">'
        f'<div class="metric-label"><span class="metric-icon" aria-hidden="true"><span class="mdi {html.escape(str(card.get("icon_class") or "mdi-chart-box-outline"))}"></span></span>{html.escape(str(card.get("label") or card.get("card_id") or "Metric"))}</div>'
        f'<div class="metric-value" id="m{html.escape(str(card.get("card_id") or "Metric"))}">Waiting...</div>'
        f'<div class="metric-sub">{html.escape(str(card.get("subtext") or ""))}</div>'
        f'</div>'
        for card in cards
    )


def _preview_action_group(groups: list[dict[str, Any]], target: str) -> dict[str, Any]:
    needle = str(target or "").strip().lower()
    for group in groups:
        if str(group.get("target") or "").strip().lower() == needle:
            return group
    return {}


def _render_preview_action_buttons(groups: list[dict[str, Any]], target: str) -> str:
    group = _preview_action_group(groups, target)
    actions = group.get("actions") if isinstance(group, dict) else []
    if not isinstance(actions, list):
        actions = []
    out: list[str] = []
    for action in actions:
        command_id = html.escape(str(action.get("command_id") or ""))
        label = html.escape(str(action.get("label") or action.get("command_id") or "--"))
        button_class = html.escape(str(action.get("button_class") or "secondary"))
        out.append(
            f'<button class="esp-modal-action {button_class}" type="button" '
            f'data-esp-preview-command="{command_id}">{label}</button>'
        )
    return "".join(out)


def _render_preview_action_footnote(groups: list[dict[str, Any]], target: str) -> str:
    group = _preview_action_group(groups, target)
    return html.escape(str(group.get("footnote") or "")) if isinstance(group, dict) else ""

def page_html(title: str, body: str) -> Any:
    mode_toggle_html = _render_mode_toggle_html()
    theme_toggle_html = _render_theme_toggle_html()
    bridge_mark_html = _render_bridge_mark_html()
    if is_home_assistant_app_mode():
        host_ui_css_tag = f"<style>{load_host_ui_css()}</style>"
    else:
        host_ui_css_url = url_for("host_static_asset", asset_name="host_ui.css", v=_asset_version_token("host_ui.css"))
        host_ui_css_tag = f'<link rel="stylesheet" href="{html.escape(host_ui_css_url)}">'
    body_html = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <link rel="icon" href="/favicon.ico">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@mdi/font@7.4.47/css/materialdesignicons.min.css">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Arimo:wght@400;700&family=Material+Symbols+Outlined:opsz,wght,FILL,GRAD@48,400,0,0&display=swap">
  <link rel="stylesheet" href="https://fonts.googleapis.com/icon?family=Material+Icons">
  {host_ui_css_tag}
</head>
<body>
  <div class="shell">
    <div class="topbar">
      <div>
        <div class="brandline">
          <span class="title-badge" aria-hidden="true">{bridge_mark_html}</span>
          <div>
            <h1>{html.escape(title)}</h1>
          </div>
        </div>
      </div>
      <div class="topbar-actions">
        {theme_toggle_html}
        <div class="top-chip"><span class="top-chip-dot" aria-hidden="true"></span>Version: {html.escape(APP_VERSION)}</div>
        {mode_toggle_html}
      </div>
    </div>
    <div class="wrap">{body}</div>
  </div>
</body>
</html>
"""
    resp = Response(body_html, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    return resp

def _load_mdi_codepoint_map(force: bool = False) -> dict[str, int]:
    global _mdi_codepoint_map_cache, _mdi_codepoint_map_cache_err
    with _mdi_codepoint_map_lock:
        if _mdi_codepoint_map_cache is not None and not force:
            return _mdi_codepoint_map_cache
        if not force:
            try:
                if MDI_CODEPOINT_CACHE_PATH.exists():
                    raw = json.loads(MDI_CODEPOINT_CACHE_PATH.read_text(encoding="utf-8", errors="ignore"))
                    if isinstance(raw, dict):
                        cached: dict[str, int] = {}
                        for k, v in raw.items():
                            try:
                                name = str(k).strip().lower()
                                if not name.startswith("mdi-"):
                                    continue
                                cached[name] = int(v)
                            except Exception:
                                continue
                        if cached:
                            _mdi_codepoint_map_cache = cached
                            _mdi_codepoint_map_cache_err = None
                            return cached
            except Exception:
                pass
        req = urllib.request.Request(
            MDI_FONT_CSS_URL,
            headers={"User-Agent": "esp-host-bridge/1.0"},
        )
        try:
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - fixed HTTPS URL
                    css = resp.read().decode("utf-8", errors="ignore")
            except Exception as first_err:
                # Local networks with intercepting proxies can break cert validation.
                retry_unverified = isinstance(first_err, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(first_err)
                if not retry_unverified:
                    raise
                ctx = ssl._create_unverified_context()  # type: ignore[attr-defined]
                with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:  # nosec B310 - fixed HTTPS URL
                    css = resp.read().decode("utf-8", errors="ignore")
        except Exception as e:
            _mdi_codepoint_map_cache_err = str(e)
            if _mdi_codepoint_map_cache is not None:
                return _mdi_codepoint_map_cache
            raise
        out: dict[str, int] = {}
        for name, cp_hex in re.findall(
            r'\.(mdi-[a-z0-9-]+)::?before\s*\{[^}]*content:\s*"\\([0-9A-Fa-f]+)"',
            css,
            flags=re.IGNORECASE,
        ):
            try:
                out[name.lower()] = int(cp_hex, 16)
            except Exception:
                continue
        if not out:
            raise RuntimeError("Failed to parse MDI CSS codepoint map")
        _mdi_codepoint_map_cache = out
        _mdi_codepoint_map_cache_err = None
        try:
            MDI_CODEPOINT_CACHE_PATH.write_text(
                json.dumps(out, separators=(",", ":"), sort_keys=True),
                encoding="utf-8",
            )
        except Exception:
            pass
        return out

def mdi_lookup_glyph(name: str) -> tuple[Optional[str], Optional[int], Optional[str]]:
    raw = str(name or "").strip().lower()
    if not raw:
        return None, None, "Missing icon name"
    if raw.startswith("mdi "):
        raw = raw.replace(" ", "-", 1)
    if not raw.startswith("mdi-"):
        raw = "mdi-" + raw
    try:
        cmap = _load_mdi_codepoint_map()
    except Exception as e:
        return raw, None, f"Failed to fetch MDI map: {e}"
    cp = cmap.get(raw)
    if cp is None:
        return raw, None, "MDI icon not found"
    return raw, cp, None

def _register_host_static_routes_fallback(app: Any, *, route_prefix: str = "/static/host") -> None:
    endpoint = "host_static_asset"
    if endpoint in getattr(app, "view_functions", {}):
        return

    base_dir = Path(__file__).resolve().parent
    asset_map = {
        "host_ui.js": (base_dir / "host_ui.js", "application/javascript"),
        "host_ui.css": (base_dir / "host_ui.css", "text/css"),
    }

    @app.get(f"{route_prefix}/<path:asset_name>", endpoint=endpoint)
    def host_static_asset_route(asset_name: str) -> Any:
        from flask import Response

        entry = asset_map.get(str(asset_name or "").strip().lower())
        if entry is None:
            return Response("Not Found", status=404, mimetype="text/plain")

        asset_path, mimetype = entry
        try:
            payload = asset_path.read_text(encoding="utf-8", errors="ignore")
        except Exception as e:
            logging.warning("host static asset unavailable at %s (%s)", asset_path, e)
            payload = ""
        resp = Response(payload, status=200, mimetype=mimetype)
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

def create_app(
    *,
    autostart_override: Optional[bool] = None,
) -> Any:
    try:
        from flask import Flask, Response, jsonify, redirect, request, send_file, session
        from werkzeug.security import check_password_hash, generate_password_hash
    except Exception as e:
        raise RuntimeError("Flask is required for webui mode. Install with: pip install flask") from e

    app = Flask(__name__, static_folder=None)
    _apply_ingress_script_name_middleware(app)
    cfg_path, cfg_migrated, cfg_migrated_from = migrate_legacy_webui_config(default_webui_config_path())
    def _env_flag(name: str, default: bool) -> bool:
        raw = os.environ.get(name)
        if raw is None:
            return default
        return str(raw).strip().lower() not in {"0", "false", "no", "off"}

    autostart = _env_flag("AUTOSTART", True) if autostart_override is None else bool(autostart_override)
    python_bin = os.environ.get("WEBUI_PYTHON", sys.executable or "python3")
    self_script = Path(__file__).resolve()
    package_module = ((__package__ or "").split(".", 1)[0] or None)
    pub = RunnerManager(self_script=self_script, python_bin=python_bin, package_module=package_module)
    if cfg_migrated and cfg_migrated_from is not None and hasattr(pub, "log_event"):
        pub.log_event(f"[config migrated] {cfg_migrated_from} -> {cfg_path}")
    initial_cfg = load_cfg(cfg_path)
    initial_cfg, secret_updated = ensure_webui_session_secret(initial_cfg)
    if secret_updated:
        atomic_write_json(cfg_path, initial_cfg)
    app.secret_key = str(initial_cfg.get("webui_session_secret") or secrets.token_hex(32))

    try:
        from esp_host_bridge.ui_assets import register_host_static_routes
    except Exception:
        try:
            from ui_assets import register_host_static_routes
        except Exception as e:
            logging.warning(
                "ui_assets import failed; using inline static asset fallback (%s)",
                e,
            )
            register_host_static_routes = _register_host_static_routes_fallback

    register_host_static_routes(app)

    @app.get("/favicon.ico")
    def favicon() -> Any:
        resp = Response(_render_favicon_svg(), status=200, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    def _webui_auth_required() -> bool:
        cfg = load_cfg(cfg_path)
        return _clean_bool(cfg.get("webui_auth_enabled"), False) and bool(_clean_str(cfg.get("webui_password_hash"), ""))

    def _safe_next_target(value: str) -> str:
        text = str(value or "").strip()
        if not text.startswith("/"):
            return "/"
        if text.startswith("//"):
            return "/"
        return text

    def _login_redirect() -> Any:
        next_target = _safe_next_target(request.full_path if request.query_string else request.path)
        return redirect(f"{url_for('login')}?next={quote_plus(next_target)}")

    @app.before_request
    def require_webui_login() -> Any:
        path = request.path or "/"
        if not _webui_auth_required():
            return None
        if path in {"/login", "/logout", "/api/status"}:
            return None
        if path.startswith("/static/host/"):
            return None
        if session.get("webui_authenticated") is True:
            return None
        if path.startswith("/api/"):
            return jsonify({"ok": False, "message": "Authentication required"}), 401
        return _login_redirect()

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Any:
        cfg = load_cfg(cfg_path)
        homeassistant_mode = is_home_assistant_app_mode()
        auth_enabled = _clean_bool(cfg.get("webui_auth_enabled"), False)
        password_hash = _clean_str(cfg.get("webui_password_hash"), "")
        if not auth_enabled or not password_hash:
            return redirect(url_for("index"))

        next_target = _safe_next_target(request.values.get("next", "/"))
        error = ""
        if request.method == "POST":
            submitted_password = str(request.form.get("password") or "")
            if submitted_password and check_password_hash(password_hash, submitted_password):
                session["webui_authenticated"] = True
                return redirect(next_target)
            error = "Incorrect password."

        err_html = f'<div class="err">{html.escape(error)}</div>' if error else ""
        if homeassistant_mode:
            host_ui_css_tag = f"<style>{load_host_ui_css()}</style>"
        else:
            host_ui_css_url = url_for("host_static_asset", asset_name="host_ui.css", v=_asset_version_token("host_ui.css"))
            host_ui_css_tag = f'<link rel="stylesheet" href="{html.escape(host_ui_css_url)}">'
        login_action = url_for("login")
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Host Bridge Login</title>
  <link rel="icon" href="/favicon.ico">
  {host_ui_css_tag}
</head>
<body>
  <div class="shell" style="max-width:520px;">
    <div class="card">
      <h1 style="margin-top:0;">Host Bridge</h1>
      <p class="hint">Direct Web UI access is protected. Enter the password to continue.</p>
      {err_html}
      <form method="post" action="{html.escape(login_action)}">
        <input type="hidden" name="next" value="{html.escape(next_target)}">
        <div class="row"><label>Password</label><div><input name="password" type="password" autocomplete="current-password"></div></div>
        <div class="actions"><button type="submit">Sign In</button></div>
      </form>
    </div>
  </div>
</body>
</html>"""

    @app.post("/logout")
    def logout() -> Any:
        session.pop("webui_authenticated", None)
        return redirect(url_for("login"))

    @app.get("/")
    def index() -> str:
        cfg = load_cfg(cfg_path)
        homeassistant_mode = is_home_assistant_app_mode()
        st = build_browser_status_payload(
            pub.status(),
            homeassistant_mode=homeassistant_mode,
            redact_mask=REDACTED_SECRET_TEXT,
        )
        logs = pub.logs_tail_text()
        comm_logs = pub.comm_logs_tail_text()
        msg = request.args.get("msg", "").strip()
        err = request.args.get("err", "").strip()

        msg_html = f'<div class="ok">{html.escape(msg)}</div>' if msg else ""
        err_html = f'<div class="err">{html.escape(err)}</div>' if err else ""
        logout_action = url_for("logout")
        save_action = url_for("save")
        start_action = url_for("start_proc")
        restart_action = url_for("restart_proc")
        stop_action = url_for("stop_proc")
        index_action = url_for("index")
        if homeassistant_mode:
            host_ui_js_tag = f"<script>{load_host_ui_js()}</script>"
        else:
            host_ui_js_url = url_for("host_static_asset", asset_name="host_ui.js", v=_asset_version_token("host_ui.js"))
            host_ui_js_tag = f'<script src="{html.escape(host_ui_js_url)}"></script>'
        summary_bar = st.get("summary_bar") or []
        preview_cards = st.get("preview_cards") or []
        preview_ui = st.get("preview_ui") or {}
        preview_pages = _preview_page_map(preview_ui)
        preview_home = preview_pages.get("home", {})
        docker_modal = _preview_modal_meta(preview_ui, "docker")
        vms_modal = _preview_modal_meta(preview_ui, "vms")
        preview_action_groups = st.get("preview_action_groups") or []
        monitor_dashboard = st.get("monitor_dashboard") or []
        monitor_details = st.get("monitor_details") or []
        monitor_detail_payloads = st.get("monitor_detail_payloads") or {}
        monitor_detail_workloads, monitor_detail_activity, _monitor_detail_sidebar = _split_monitor_detail_sections(monitor_details)
        zimaos_mode = is_zimaos_plugin_mode() and not homeassistant_mode
        if homeassistant_mode:
            power_commands_body = """
      <div class=\"row\"><label>Power Control Path</label><div><input type=\"text\" value=\"Home Assistant Supervisor host API\" readonly><div class=\"hint\">Uses <code>POST /host/shutdown</code> for <code>CMD=shutdown</code> and <code>POST /host/reboot</code> for <code>CMD=restart</code> / <code>CMD=reboot</code>.</div></div></div>
      <div class=\"row\"><label>Allow Host Commands</label><div><input name=\"allow_host_cmds\" type=\"checkbox\" {'checked' if cfg.get('allow_host_cmds') else ''}><div class=\"hint\">Lets the ESP request direct host power actions like shutdown and restart through Home Assistant Supervisor.</div></div></div>
            """
        elif zimaos_mode:
            power_readonly_attr = ''
            shutdown_value = html.escape(str(cfg.get('shutdown_cmd', '')))
            restart_value = html.escape(str(cfg.get('restart_cmd', '')))
            power_commands_body = f"""
      <div class=\"row\"><label>ZimaOS Power Path</label><div><input type=\"text\" value=\"sudo systemctl poweroff / sudo systemctl reboot\" readonly><div class=\"hint\">ZimaOS runs Host Bridge as a normal user. The recommended path is <code>systemctl poweroff</code> and <code>systemctl reboot</code> with <code>Use sudo for Host Commands</code> enabled.</div></div></div>
      <div class=\"row\"><label>Shutdown Command</label><div><input id=\"shutdownCmdInput\" name=\"shutdown_cmd\" type=\"text\" value=\"{shutdown_value}\"{power_readonly_attr}><div class=\"hint\">Override only if this ZimaOS host needs a different command. Default path: <code>systemctl poweroff</code>.</div></div></div>
      <div class=\"row\"><label>Restart Command</label><div><input id=\"restartCmdInput\" name=\"restart_cmd\" type=\"text\" value=\"{restart_value}\"{power_readonly_attr}><div class=\"hint\">Override only if this ZimaOS host needs a different command. Default path: <code>systemctl reboot</code>.</div></div></div>
      <div class=\"row\"><label>Allow Host Commands</label><div><input name=\"allow_host_cmds\" type=\"checkbox\" {'checked' if cfg.get('allow_host_cmds') else ''}><div class=\"hint\">Allows the ESP to request direct host shutdown or restart on this ZimaOS box.</div></div></div>
      <div class=\"row\"><label>Use sudo for Host Commands</label><div><input name=\"host_cmd_use_sudo\" type=\"checkbox\" {'checked' if cfg.get('host_cmd_use_sudo') else ''}><div class=\"hint\">Recommended on ZimaOS. Configure sudoers for <code>systemctl poweroff</code> and <code>systemctl reboot</code> for the Host Bridge service user.</div></div></div>
            """
        else:
            power_readonly_attr = ''
            host_power_detect_hint = "Auto-fills common power commands for this operating system. Review before saving."
            shutdown_command_hint = "Optional override for <code>CMD=shutdown</code>. Example: <code>systemctl poweroff</code>"
            restart_command_hint = "Optional override for <code>CMD=restart</code> / <code>CMD=reboot</code>."
            host_cmd_use_sudo_hint = "Only enable if you configured sudo permissions for this process."
            power_commands_body = f"""
      <div class=\"row\"><label>Host Power Command Defaults</label><div><button id=\"detectHostPowerBtn\" class=\"secondary\" type=\"button\">Detect Host Commands</button><div class=\"hint\">{host_power_detect_hint}</div><div id=\"hostPowerDetectResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
      <div class=\"row\"><label>Shutdown Command</label><div><input id=\"shutdownCmdInput\" name=\"shutdown_cmd\" type=\"text\" value=\"{html.escape(str(cfg.get('shutdown_cmd', '')))}\"{power_readonly_attr}><div class=\"hint\">{shutdown_command_hint}</div></div></div>
      <div class=\"row\"><label>Restart Command</label><div><input id=\"restartCmdInput\" name=\"restart_cmd\" type=\"text\" value=\"{html.escape(str(cfg.get('restart_cmd', '')))}\"{power_readonly_attr}><div class=\"hint\">{restart_command_hint}</div></div></div>
      <div class=\"row\"><label>Allow Host Commands</label><div><input name=\"allow_host_cmds\" type=\"checkbox\" {'checked' if cfg.get('allow_host_cmds') else ''}><div class=\"hint\">Lets the ESP request direct host power actions like shutdown/restart. Leave off unless you need it.</div></div></div>
      <div class=\"row\"><label>Use sudo for Host Commands</label><div><input name=\"host_cmd_use_sudo\" type=\"checkbox\" {'checked' if cfg.get('host_cmd_use_sudo') else ''}><div class=\"hint\">{host_cmd_use_sudo_hint}</div></div></div>
            """
        saved_webui_password_placeholder = secret_placeholder_text(
            bool(_clean_str(cfg.get("webui_password_hash"), "")),
            REDACTED_SECRET_TEXT,
        )
        webui_password_hint = (
            f'Leave blank to keep the current password. Stored value is masked as <code>{html.escape(saved_webui_password_placeholder)}</code>. Disable protection to remove it.'
            if saved_webui_password_placeholder
            else "Leave blank to keep the current password. Disable protection to remove it."
        )
        connection_rows = f"""
      <div class=\"row\"><label>Serial Port</label><div><div style=\"display:flex; align-items:center; gap:8px; flex-wrap:wrap;\"><input id=\"serialPortInput\" name=\"serial_port\" type=\"text\" value=\"{html.escape(str(cfg.get('serial_port', '')))}\"><span id=\"serialPortChip\" class=\"sensor-chip auto\">Auto</span></div><div class=\"hint\">Use a stable path like <code>/dev/serial/by-id/&lt;device&gt;</code> on Linux/Unraid. Leave it blank for auto-detect, or enter <code>NONE</code> to run without opening a USB serial device.</div></div></div>
      <div class=\"row\"><label>Detected Ports</label><div><div class=\"actions\" style=\"margin-top:0;\"><select id=\"serialPortsSelect\" style=\"min-width:280px; flex:1;\"><option value=\"\">(click Refresh Ports)</option></select><button id=\"refreshPortsBtn\" class=\"secondary\" type=\"button\">Refresh Ports</button><button id=\"useSelectedPortBtn\" class=\"secondary\" type=\"button\">Use Port</button></div><div class=\"hint\">Choose a detected port, then click <b>Use Port</b> to copy it into Serial Port.</div><div id=\"portsResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
      <div class=\"row\"><label>Baud Rate</label><div><input id=\"baudInput\" name=\"baud\" type=\"number\" value=\"{html.escape(str(cfg.get('baud', 115200)))}\"><div class=\"hint\">Most setups use <code>115200</code>.</div></div></div>
      <div class=\"row\"><label>Port Test</label><div><button id=\"testSerialBtn\" class=\"secondary\" type=\"button\">Test Port</button><div class=\"hint\">Checks whether the selected Serial Port opens cleanly. For <code>NONE</code>, it confirms serial bypass mode instead.</div><div id=\"testSerialResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
        """
        current_profile = normalize_poll_profile(cfg.get('poll_profile'))
        telemetry_rows = f"""
      <div class=\"row\"><label>Speed Profile</label><div><select name=\"poll_profile\" id=\"pollProfileSelect\"><option value=\"standard\" {'selected' if current_profile == POLL_PROFILE_STANDARD else ''}>Standard</option><option value=\"sport\" {'selected' if current_profile == POLL_PROFILE_SPORT else ''}>Sport</option><option value=\"ludicrous\" {'selected' if current_profile == POLL_PROFILE_LUDICROUS else ''}>Ludicrous</option><option value=\"manual\" {'selected' if current_profile == POLL_PROFILE_MANUAL else ''}>Manual</option></select><div class=\"hint\">Standard, Sport, and Ludicrous reset polling intervals to the defaults and apply the selected cadence. Manual unlocks custom per-integration intervals.</div></div></div>
      <div class=\"row\"><label>Update Interval (s)</label><div><input name=\"interval\" type=\"number\" step=\"0.1\" value=\"{html.escape(str(cfg.get('interval', 1.0)))}\" data-profile-interval=\"1\" data-profile-default=\"1.0\"><div class=\"hint\">How often metrics are sent to the ESP device. Editable when Speed Profile is Manual.</div></div></div>
      <div class=\"row\"><label>Connection Timeout (s)</label><div><input name=\"timeout\" type=\"number\" step=\"0.1\" value=\"{html.escape(str(cfg.get('timeout', 2.0)))}\"><div class=\"hint\">Timeout used for serial reads and host metric checks.</div></div></div>
        """
        connection_html = (
            _render_setup_panel(
                "bridge_connection",
                "Bridge Connection",
                "mdi-usb-port",
                connection_rows,
                description="",
            )
            + _render_setup_panel(
                "telemetry",
                "Telemetry",
                "mdi-chart-line",
                telemetry_rows,
                description="",
            )
        )
        host_setup_html = _render_integration_setup_panel(cfg, "host", homeassistant_mode)
        activity_setup_html = _render_integration_setup_panel(cfg, "activity", homeassistant_mode)
        sources_html = "".join(part for part in (host_setup_html, activity_setup_html) if part)
        workloads_html = _render_setup_subpane_group(
            "workloads",
            [
                ("vms", "Virtual Machines" if not homeassistant_mode else "Integrations", "mdi-monitor-multiple", _render_integration_setup_panel(cfg, "vms", homeassistant_mode)),
                ("docker", "Docker" if not homeassistant_mode else "Add-ons", "mdi-docker", _render_integration_setup_panel(cfg, "docker", homeassistant_mode)),
            ],
            default_key="vms",
        )
        media_html = _render_setup_subpane_group(
            "media",
            [
                ("sabnzbd", "SABnzbd", "mdi-download-network-outline", _render_integration_setup_panel(cfg, "sabnzbd", homeassistant_mode)),
                ("plex", "Plex", "mdi-play-box-outline", _render_integration_setup_panel(cfg, "plex", homeassistant_mode)),
                ("jellyfin", "Jellyfin", "mdi-jellyfish-outline", _render_integration_setup_panel(cfg, "jellyfin", homeassistant_mode)),
            ],
            default_key="sabnzbd",
        )
        service_panels = []
        if is_unraid_plugin_mode() and not homeassistant_mode:
            service_panels.append(("unraid", "Unraid API", "mdi-server-network", _render_integration_setup_panel(cfg, "unraid", homeassistant_mode)))
        service_panels.append(("pihole", "Pi-hole", "mdi-shield-outline", _render_integration_setup_panel(cfg, "pihole", homeassistant_mode)))
        services_html = _render_setup_subpane_group(
            "services",
            service_panels,
            default_key=service_panels[0][0] if service_panels else "pihole",
        )
        power_html = _render_setup_panel(
            "power_commands",
            "Power Commands",
            "mdi-power",
            power_commands_body,
            description="",
        )
        security_html = _render_setup_panel(
            "direct_webui_security",
            "Direct Web UI Security",
            "mdi-lock-outline",
            f"""
      <div class=\"row\"><label>Protect Direct Web UI</label><div><input name=\"webui_auth_enabled\" type=\"checkbox\" {'checked' if cfg.get('webui_auth_enabled') else ''}><div class=\"hint\">Requires a password for direct Web UI access.</div></div></div>
      <div class=\"row\"><label>New Password</label><div><div class=\"secret-input-wrap\"><input name=\"webui_password\" type=\"password\" autocomplete=\"new-password\" placeholder=\"{html.escape(saved_webui_password_placeholder)}\"><button class=\"secret-toggle-btn\" type=\"button\" data-secret-toggle=\"webui_password\" aria-label=\"Show password\" title=\"Show password\"><span class=\"mdi mdi-eye-off-outline\" aria-hidden=\"true\"></span></button></div><div class=\"hint\">{webui_password_hint}</div></div></div>
            """,
            description="",
        )
        advanced_html = _render_setup_panel(
            "advanced_ui",
            "Advanced",
            "mdi-cog-outline",
            f"""
      <div class=\"hint\">Config file: <code>{html.escape(str(cfg_path))}</code></div>
      <div class=\"hint\">Script path: <code>{html.escape(str(self_script))}</code></div>
      <div class=\"hint\">Autostart: <code>{'enabled' if autostart else 'disabled'}</code></div>
            """,
            description="",
        )
        setup_shell_html = _render_setup_shell(
            quick_setup_html="",
            connection_html=connection_html,
            telemetry_html="",
            sources_html=sources_html,
            workloads_html=workloads_html,
            media_html=media_html,
            services_html=services_html,
            power_html=power_html,
            security_html=security_html,
            advanced_html=advanced_html,
        )
        body = f"""
<div id=\"setupView\" class=\"grid\">
  <div class=\"card\">
    {msg_html}
    {err_html}
    <section class="setup-live-metrics">
      <div class="setup-live-metrics-head">
        <div class="side-card-title">Live Metrics</div>
      </div>
      <div class="metrics-grid metrics-grid-setup-top" id="metricsPreview">{_render_preview_cards(preview_cards)}</div>
    </section>
    <form method=\"post\" action=\"{html.escape(save_action)}\">
      {setup_shell_html}
      <div class=\"actions form-actions-sticky\">
        <button type=\"submit\">Save + Restart</button>
        <button class=\"secondary\" type=\"submit\" formaction=\"{html.escape(save_action)}?restart=0\">Save Only</button>
      </div>
    </form>
  </div>
</div>
<div id="monitorView" class="card">
  <div class="monitor-shell">
    <div class="dashboard-head">
      <div class="dashboard-title">Dashboard</div>
    </div>
    {_render_dashboard_status_row(st)}
    {_render_speed_profile_switch(st)}
    <div class="dashboard-grid">
      <div class="dashboard-main">
        <section class="dashboard-section">
          <div class="card-head">
            <div>
              <div class="card-title">Preview</div>
            </div>
          </div>
          <div class="preview-shell">
            <div class="preview-frame">
              <div class="esp-preview-wrap">
                <div class="esp-preview-toolbar">
                  <div class="esp-preview-tabs" id="espPreviewTabs">{_render_preview_tabs(preview_ui)}</div>
                </div>
                <div class="esp-shell">
                  <div class="esp-viewport" id="espPreviewViewport">
                    <div class="esp-display-stage" id="espPreviewStage">
                      <div class="esp-screen home-mode" id="espPreviewScreen" tabindex="0">
                        <div class="esp-top" id="espPreviewTop">
                          <div class="esp-top-title" id="espTopTitle">{html.escape(str(preview_home.get('title') or 'HOME'))}</div>
                          <div class="esp-top-pills" id="espTopPills"></div>
                          <div class="esp-page-indicator" id="espPageIndicator" aria-hidden="true"></div>
                        </div>
                        {_render_preview_pages(preview_ui)}
                        <div class="esp-preview-modal" id="espDockerModal" hidden>
                          <div class="esp-preview-modal-card">
                            <div class="esp-preview-modal-header">
                              <div class="esp-preview-modal-heading">
                                <span class="mdi {html.escape(str(docker_modal.get('icon_class') or 'mdi-docker'))}"></span>
                                <div>
                                  <div class="esp-preview-modal-title">{html.escape(str(docker_modal.get('title') or 'Docker'))}</div>
                                  <div class="esp-preview-modal-subtitle">{html.escape(str(docker_modal.get('subtitle') or 'Container control'))}</div>
                                </div>
                              </div>
                              <button class="esp-preview-modal-close" type="button" data-esp-modal-close="docker" aria-label="Close Docker preview">
                                <span class="mdi mdi-close"></span>
                              </button>
                            </div>
                            <div class="esp-preview-modal-body">
                              <div class="esp-preview-modal-name" id="espDockerModalName">--</div>
                              <div class="esp-state-pill other esp-preview-modal-status" id="espDockerModalStatus"></div>
                              <div class="esp-preview-modal-detail" id="espDockerModalDetail"></div>
                            </div>
                            <div class="esp-preview-modal-footer" id="espDockerModalActions">
                              {_render_preview_action_buttons(preview_action_groups, "docker")}
                            </div>
                          </div>
                        </div>
                        <div class="esp-preview-modal" id="espVmsModal" hidden>
                          <div class="esp-preview-modal-card">
                            <div class="esp-preview-modal-header">
                              <div class="esp-preview-modal-heading">
                                <span class="mdi {html.escape(str(vms_modal.get('icon_class') or 'mdi-monitor-multiple'))}"></span>
                                <div>
                                  <div class="esp-preview-modal-title">{html.escape(str(vms_modal.get('title') or 'VMS'))}</div>
                                  <div class="esp-preview-modal-subtitle">{html.escape(str(vms_modal.get('subtitle') or 'Virtual machine control'))}</div>
                                </div>
                              </div>
                              <button class="esp-preview-modal-close" type="button" data-esp-modal-close="vms" aria-label="Close VM preview">
                                <span class="mdi mdi-close"></span>
                              </button>
                            </div>
                            <div class="esp-preview-modal-body">
                              <div class="esp-preview-modal-name" id="espVmsModalName">--</div>
                              <div class="esp-state-pill other esp-preview-modal-status" id="espVmsModalStatus"></div>
                              <div class="esp-preview-modal-detail" id="espVmsModalDetail"></div>
                            </div>
                            <div class="esp-preview-modal-footer" id="espVmsModalActions">
                              {_render_preview_action_buttons(preview_action_groups, "vms")}
                            </div>
                            <div class="esp-preview-modal-footnote" id="espVmsModalFootnote">{_render_preview_action_footnote(preview_action_groups, "vms")}</div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
                <div class="esp-preview-meta"><span id="espFooterPage">Preview • {html.escape(str(preview_home.get('footer') or 'HOME'))}</span></div>
              </div>
            </div>
            <div class="preview-notes">
              <div class="notes-block">
                <h4>Interaction Notes</h4>
                <ul>
                  <li>Swipe or tap HOME quadrants to move between pages.</li>
                  <li>Long-press Info for Activity.</li>
                  <li>Long-press workload rows for actions.</li>
                </ul>
              </div>
              <div id="monitorDetailSectionsSidebar">{_render_now_playing_compact(monitor_details, monitor_detail_payloads)}</div>
            </div>
          </div>
        </section>
        <details class="dashboard-section dashboard-collapsible" data-section-key="dashboard_live_metrics" open>
          <summary class="card-head">
            <div>
              <div class="card-title">Live Metrics</div>
            </div>
          </summary>
          <div class="dashboard-section-body">
            <div id="monitorDashboardSections">{_render_monitor_dashboard_sections(monitor_dashboard)}</div>
          </div>
        </details>
        <details class="dashboard-section dashboard-collapsible" data-section-key="dashboard_workloads" open>
          <summary class="card-head">
            <span class="card-head-copy">
              <span class="card-title">Current Workloads</span>
            </span>
          </summary>
          <div class="dashboard-section-body">
            <div id="monitorDetailSectionsWorkloads">{_render_monitor_detail_sections(monitor_detail_workloads)}</div>
          </div>
        </details>
        <details class="dashboard-section dashboard-collapsible" data-section-key="dashboard_activity" open>
          <summary class="card-head">
            <span class="card-head-copy">
              <span class="card-title">Recent Activity</span>
            </span>
          </summary>
          <div class="dashboard-section-body">
            <div id="monitorDetailSectionsActivity">{_render_monitor_detail_sections(monitor_detail_activity)}</div>
          </div>
        </details>
      </div>
    </div>
  </div>
</div>
<div id="logsView" class="card">
  <div class="logs-shell">
    <div class="dashboard-head">
      <div class="dashboard-title">Logs</div>
      <div class="actions logs-toolbar-main">
        <form method="post" action="{html.escape(start_action)}" style="display:inline;"><button class="secondary" type="submit">Start</button></form>
        <form method="post" action="{html.escape(restart_action)}" style="display:inline;"><button type="submit">Restart</button></form>
        <form method="post" action="{html.escape(stop_action)}" style="display:inline;"><button class="danger" type="submit">Stop</button></form>
      </div>
    </div>
    <div class="logs-grid">
      <div class="logs-main">
        <section class="dashboard-section logs-section">
          <div class="card-head">
            <div>
              <div class="card-title">Bridge Events</div>
            </div>
          </div>
          <div class="dashboard-section-body">
            <div class="logs-toolbar">
              <div class="actions logs-toolbar-main">
                <button id="clearCommLogsBtn" class="secondary" type="button">Clear</button>
                <button id="downloadCommLogsBtn" class="secondary" type="button">Download</button>
              </div>
              <div class="logs-filter-pills" role="group" aria-label="Bridge log controls">
                <button id="toggleCommFollowBtn" class="secondary logs-filter-pill" type="button" aria-pressed="true">Follow</button>
              </div>
            </div>
            <pre id="commLogs">{html.escape(comm_logs) if comm_logs else 'No communication events yet. Serial disconnects/reconnects will appear here.'}</pre>
          </div>
        </section>
        <section class="dashboard-section logs-section">
          <div class="card-head">
            <div>
              <div class="card-title">Agent Output</div>
            </div>
          </div>
          <div class="dashboard-section-body">
            <div class="logs-toolbar">
              <div class="actions logs-toolbar-main">
                <button id="clearLogsBtn" class="secondary" type="button">Clear</button>
                <button id="downloadLogsBtn" class="secondary" type="button">Download</button>
              </div>
              <div class="logs-filter-pills" role="group" aria-label="Agent log filters">
                <button id="logsFilterAllBtn" class="secondary logs-filter-pill" type="button" aria-pressed="true">All</button>
                <button id="logsFilterIssuesBtn" class="secondary logs-filter-pill" type="button" aria-pressed="false">Warnings / Errors</button>
                <button id="toggleHideMetricLogsBtn" class="secondary logs-filter-pill" type="button" aria-pressed="false">Hide Frames</button>
                <button id="toggleLogsFollowBtn" class="secondary logs-filter-pill" type="button" aria-pressed="true">Follow</button>
              </div>
            </div>
            <pre id="logs">{html.escape(logs) if logs else 'No logs yet. Start the agent or click Refresh to load recent output.'}</pre>
          </div>
        </section>
      </div>
    </div>
  </div>
</div>
<script>
window.__HOST_METRICS_BOOT__ = {{
  nextLogId: {st['next_log_id']},
  nextCommLogId: {st.get('next_comm_log_id', 1)},
  preview_ui: {json.dumps(preview_ui)},
  routes: {json.dumps({
      "status": url_for("api_status"),
      "logs": url_for("api_logs"),
      "logs_clear": url_for("api_logs_clear"),
      "logs_text": url_for("api_logs_text"),
      "comm_logs": url_for("api_comm_logs"),
      "comm_logs_clear": url_for("api_comm_logs_clear"),
      "comm_logs_text": url_for("api_comm_logs_text"),
      "hardware_choices": url_for("api_hardware_choices"),
      "ports": url_for("api_ports"),
      "test_serial": url_for("api_test_serial"),
      "poll_profile": url_for("api_poll_profile"),
      "host_power_defaults": url_for("api_host_power_defaults") if not homeassistant_mode else "",
      "config_secret_base": url_for("api_config_secret", field_name="__FIELD__"),
      "plex_art": url_for("api_plex_art"),
      "jellyfin_art": url_for("api_jellyfin_art"),
  })},
}};
try {{
  const url = new URL(window.location.href);
  if (url.searchParams.has("msg") || url.searchParams.has("err")) {{
    url.searchParams.delete("msg");
    url.searchParams.delete("err");
    window.history.replaceState(null, "", url.toString());
  }}
}} catch (err) {{
  console.warn("Unable to clear one-time status URL parameters", err);
}}
</script>
{host_ui_js_tag}
"""
        return page_html("Host Bridge", body)

    @app.post("/save")
    def save() -> Any:
        cfg = cfg_from_form(request.form)
        existing_cfg = load_cfg(cfg_path)
        cfg = preserve_secret_fields(cfg, existing_cfg)
        cfg["webui_session_secret"] = _clean_str(existing_cfg.get("webui_session_secret"), "")
        cfg["webui_password_hash"] = _clean_str(existing_cfg.get("webui_password_hash"), "")
        auth_enabled = _clean_bool(cfg.get("webui_auth_enabled"), False)
        submitted_password = _clean_str(request.form.get("webui_password"), "")
        if auth_enabled:
            if submitted_password:
                cfg["webui_password_hash"] = generate_password_hash(submitted_password)
            elif not cfg["webui_password_hash"]:
                return _redir("password is required when direct Web UI protection is enabled", key="err")
        else:
            cfg["webui_password_hash"] = ""
        cfg, secret_updated = ensure_webui_session_secret(cfg)
        ok, message = validate_cfg(cfg)
        if not ok:
            return _redir(message, key="err")
        atomic_write_json(cfg_path, cfg)
        if secret_updated:
            app.secret_key = str(cfg.get("webui_session_secret") or app.secret_key)
        restart = int(request.args.get("restart", "1"))
        if restart:
            ok_run, message_run = pub.restart(cfg)
            if not ok_run:
                return _redir(message_run, key="err")
            return redirect(f"{url_for('index')}?msg=Saved+and+restarted")
        return redirect(f"{url_for('index')}?msg=Saved")

    @app.post("/start")
    def start_proc() -> Any:
        cfg = load_cfg(cfg_path)
        ok, message = pub.start(cfg)
        return _redir(message, key="msg" if ok else "err")

    @app.post("/restart")
    def restart_proc() -> Any:
        cfg = load_cfg(cfg_path)
        ok, message = pub.restart(cfg)
        return _redir(message, key="msg" if ok else "err")

    @app.post("/stop")
    def stop_proc() -> Any:
        ok, message = pub.stop()
        return _redir(message, key="msg" if ok else "err")

    @app.get("/api/status")
    def api_status() -> Any:
        cfg = load_cfg(cfg_path)
        status = build_browser_status_payload(
            pub.status(),
            homeassistant_mode=is_home_assistant_app_mode(),
            redact_mask=REDACTED_SECRET_TEXT,
        )
        profile = normalize_poll_profile(cfg.get("poll_profile"))
        status["poll_profile"] = profile
        status["poll_profile_label"] = POLL_PROFILE_LABELS.get(profile, POLL_PROFILE_LABELS[POLL_PROFILE_STANDARD])
        if not is_unraid_plugin_mode():
            status["integration_dashboard"] = [
                row for row in list(status.get("integration_dashboard", []) or [])
                if str((row or {}).get("integration_id") or "").strip().lower() != "unraid"
            ]
            health = status.get("integration_health")
            if isinstance(health, dict):
                health.pop("unraid", None)
        if not is_zimaos_plugin_mode():
            status["integration_dashboard"] = [
                row for row in list(status.get("integration_dashboard", []) or [])
                if str((row or {}).get("integration_id") or "").strip().lower() != "zimaos"
            ]
            health = status.get("integration_health")
            if isinstance(health, dict):
                health.pop("zimaos", None)
        elif is_zimaos_plugin_mode():
            health = status.get("integration_health")
            enabled_ids = {"host", "zimaos"}
            if isinstance(health, dict):
                for key, value in health.items():
                    if not isinstance(value, dict):
                        continue
                    key_norm = str(key).strip().lower()
                    if bool(value.get("enabled")):
                        enabled_ids.add(key_norm)
            status["integration_dashboard"] = [
                row for row in list(status.get("integration_dashboard", []) or [])
                if str((row or {}).get("integration_id") or "").strip().lower() in enabled_ids
            ]
            if isinstance(health, dict):
                status["integration_health"] = {
                    key: value
                    for key, value in health.items()
                    if str(key).strip().lower() in enabled_ids
                }
        return jsonify(status)

    @app.get("/api/plex/art")
    def api_plex_art() -> Any:
        from .integrations import plex as plex_mod

        cfg = load_cfg(cfg_path)
        base_url = str(cfg.get("plex_url") or "").strip()
        token = str(cfg.get("plex_token") or "").strip()
        metrics = pub.status().get("last_metrics") or {}
        art_path = str(metrics.get("PLEXART") or "").strip()
        if not base_url or not token or not art_path:
            return Response("Not Found", status=404, mimetype="text/plain")
        try:
            body, mimetype = plex_mod.fetch_art(base_url, token, art_path, timeout=5.0)
        except Exception as exc:
            logging.warning("failed to proxy Plex artwork (%s)", exc)
            return Response("Not Found", status=404, mimetype="text/plain")
        body, mimetype = _normalize_art_or_passthrough(body, mimetype, "Plex")
        resp = Response(body, status=200, mimetype=mimetype)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/jellyfin/art")
    def api_jellyfin_art() -> Any:
        from .integrations import jellyfin as jellyfin_mod

        cfg = load_cfg(cfg_path)
        base_url = str(cfg.get("jellyfin_url") or "").strip()
        token = str(cfg.get("jellyfin_token") or "").strip()
        metrics = pub.status().get("last_metrics") or {}
        art_path = str(metrics.get("JELLYART") or "").strip()
        if not base_url or not token or not art_path:
            return Response("Not Found", status=404, mimetype="text/plain")
        try:
            body, mimetype = jellyfin_mod.fetch_art(base_url, token, art_path, timeout=5.0)
        except Exception as exc:
            logging.warning("failed to proxy Jellyfin artwork (%s)", exc)
            return Response("Not Found", status=404, mimetype="text/plain")
        body, mimetype = _normalize_art_or_passthrough(body, mimetype, "Jellyfin")
        resp = Response(body, status=200, mimetype=mimetype)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/config")
    def api_config() -> Any:
        return jsonify(redact_cfg(load_cfg(cfg_path), REDACTED_SECRET_TEXT))

    @app.post("/api/poll-profile")
    def api_poll_profile() -> Any:
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            payload = {}
        profile = normalize_poll_profile(payload.get("poll_profile"), "")
        if profile not in POLL_PROFILE_CHOICES:
            return jsonify({"ok": False, "message": "poll_profile must be standard, sport, ludicrous, or manual"}), 400
        existing_cfg = load_cfg(cfg_path)
        cfg = normalize_cfg({**existing_cfg, "poll_profile": profile})
        cfg = preserve_secret_fields(cfg, existing_cfg, include_builtin=True)
        cfg["webui_session_secret"] = _clean_str(existing_cfg.get("webui_session_secret"), "")
        cfg["webui_password_hash"] = _clean_str(existing_cfg.get("webui_password_hash"), "")
        ok_valid, msg_valid = validate_cfg(cfg)
        if not ok_valid:
            return jsonify({"ok": False, "message": msg_valid}), 400
        atomic_write_json(cfg_path, cfg)
        ok, message = pub.restart(cfg)
        return jsonify(
            {
                "ok": ok,
                "message": message,
                "poll_profile": profile,
                "poll_profile_label": POLL_PROFILE_LABELS.get(profile, POLL_PROFILE_LABELS[POLL_PROFILE_STANDARD]),
                "config": redact_cfg(cfg, REDACTED_SECRET_TEXT),
            }
        ), (200 if ok else 400)

    @app.get("/api/config-secret/<field_name>")
    def api_config_secret(field_name: str) -> Any:
        allowed = {str(field.name) for field in get_registered_integrations() for field in field.config_fields if getattr(field, "secret", False)}
        field_key = str(field_name or "").strip()
        if field_key not in allowed:
            return jsonify({"ok": False, "error": "unknown secret field"}), 404
        cfg = load_cfg(cfg_path)
        value = _clean_str(cfg.get(field_key), "")
        resp = jsonify({"ok": True, "field": field_key, "value": value})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/ports")
    def api_ports() -> Any:
        return jsonify({"ports": list_serial_port_choices()})

    @app.get("/api/hardware-choices")
    def api_hardware_choices() -> Any:
        return jsonify(detect_hardware_choices())

    @app.post("/api/test-serial")
    def api_test_serial() -> Any:
        payload = request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            port = payload.get("port")
            baud = payload.get("baud", 115200)
        else:
            port = None
            baud = 115200
        ok, message = test_serial_open(None if port is None else str(port), baud)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    if not is_home_assistant_app_mode():
        @app.get("/api/host-power-defaults")
        def api_host_power_defaults() -> Any:
            return jsonify(build_host_power_command_defaults())

    @app.get("/api/logs")
    def api_logs() -> Any:
        since = request.args.get("since", default="1")
        try:
            since_id = max(1, int(since))
        except ValueError:
            since_id = 1
        rows, next_id = pub.logs_since(since_id)
        return jsonify({"lines": rows, "next": next_id})

    @app.post("/api/logs/clear")
    def api_logs_clear() -> Any:
        pub.clear_logs()
        return jsonify({"ok": True, "message": "Logs cleared"})

    @app.get("/api/logs/text")
    def api_logs_text() -> Any:
        body = pub.logs_all_text() or "No logs yet. Start the agent or click Refresh to load recent output.\n"
        ts = time.strftime("%Y%m%d-%H%M%S")
        return Response(
            body,
            mimetype="text/plain",
            headers={"Content-Disposition": f'attachment; filename="esp-host-bridge-{ts}.log"'},
        )

    @app.get("/api/comm-logs")
    def api_comm_logs() -> Any:
        since = request.args.get("since", default="1")
        try:
            since_id = max(1, int(since))
        except ValueError:
            since_id = 1
        rows, next_id = pub.comm_logs_since(since_id)
        return jsonify({"lines": rows, "next": next_id})

    @app.post("/api/comm-logs/clear")
    def api_comm_logs_clear() -> Any:
        pub.clear_comm_logs()
        return jsonify({"ok": True, "message": "Communication logs cleared"})

    @app.get("/api/comm-logs/text")
    def api_comm_logs_text() -> Any:
        body = pub.comm_logs_all_text() or "No communication events yet. Serial disconnects/reconnects will appear here.\n"
        ts = time.strftime("%Y%m%d-%H%M%S")
        return Response(
            body,
            mimetype="text/plain",
            headers={"Content-Disposition": f'attachment; filename="esp-host-bridge-comm-{ts}.log"'},
        )


    @app.post("/api/start")
    def api_start() -> Any:
        payload = request.get_json(silent=True) or {}
        existing_cfg = load_cfg(cfg_path)
        cfg = normalize_cfg(payload) if isinstance(payload, dict) and payload else existing_cfg
        cfg = preserve_secret_fields(cfg, existing_cfg, include_builtin=True)
        cfg["webui_session_secret"] = _clean_str(existing_cfg.get("webui_session_secret"), "")
        cfg["webui_password_hash"] = _clean_str(existing_cfg.get("webui_password_hash"), "")
        ok_valid, msg_valid = validate_cfg(cfg)
        if not ok_valid:
            return jsonify({"ok": False, "message": msg_valid}), 400
        ok, message = pub.start(cfg)
        if ok and isinstance(payload, dict) and payload:
            atomic_write_json(cfg_path, cfg)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    @app.post("/api/stop")
    def api_stop() -> Any:
        ok, message = pub.stop()
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    @app.post("/api/restart")
    def api_restart() -> Any:
        payload = request.get_json(silent=True) or {}
        existing_cfg = load_cfg(cfg_path)
        cfg = normalize_cfg(payload) if isinstance(payload, dict) and payload else existing_cfg
        cfg = preserve_secret_fields(cfg, existing_cfg, include_builtin=True)
        cfg["webui_session_secret"] = _clean_str(existing_cfg.get("webui_session_secret"), "")
        cfg["webui_password_hash"] = _clean_str(existing_cfg.get("webui_password_hash"), "")
        ok_valid, msg_valid = validate_cfg(cfg)
        if not ok_valid:
            return jsonify({"ok": False, "message": msg_valid}), 400
        if isinstance(payload, dict) and payload:
            atomic_write_json(cfg_path, cfg)
        ok, message = pub.restart(cfg)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    def maybe_autostart() -> None:
        if not autostart:
            return
        cfg = load_cfg(cfg_path)
        ok, msg = validate_cfg(cfg)
        if not ok:
            pub.log_event(f"[autostart skipped] {msg}")
            return
        ok_start, message = pub.start(cfg)
        if ok_start:
            pub.log_event("[autostart enabled]")
        else:
            pub.log_event(f"[autostart skipped] {message}")

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        cfg_seed, _ = ensure_webui_session_secret(webui_default_cfg())
        atomic_write_json(cfg_path, cfg_seed)
    maybe_autostart()
    atexit.register(pub.stop_noexcept)
    return app

def run_webui(args: argparse.Namespace) -> int:
    app = create_app()
    port = int(args.port or os.environ.get("WEBUI_PORT", str(WEBUI_DEFAULT_PORT)))
    host = args.host or os.environ.get("WEBUI_HOST", "0.0.0.0")
    app.run(host=host, port=port, debug=False)
    return 0

def webui_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="esp-host-bridge webui")
    ap.add_argument("--host", default=None, help="Bind host (default from WEBUI_HOST or 0.0.0.0)")
    ap.add_argument("--port", type=int, default=None, help="Bind port (default from WEBUI_PORT or 8654)")
    return ap
