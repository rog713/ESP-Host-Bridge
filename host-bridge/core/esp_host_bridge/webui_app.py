from __future__ import annotations


import argparse
import base64
import atexit
import html
import json
import logging
import math
import os
import secrets
from datetime import timedelta
from urllib.parse import urlparse
import shlex
import sys
from threading import Thread
import time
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
    preserve_secret_fields,
    redact_cfg,
    secret_placeholder_text,
    validate_cfg,
    webui_default_cfg,
)
from .integrations import (
    get_integration_spec,
    get_registered_integrations,
)
from .firmware_manager import FirmwareStore, Recovery
from .firmware_routes import register_firmware_routes, render_firmware_html as _render_firmware_html
from .metrics import detect_hardware_choices
from .runtime import (
    APP_VERSION,
    HOST_NAME,
    WEBUI_DEFAULT_PORT,
    build_host_power_command_defaults,
    build_browser_status_payload,
    check_host_power_command_permissions,
    fmt_ts,
    RunnerManager,
)
from .serial import list_serial_port_choices, test_serial_open
from .telemetry.hostinfo import HostDescription, current_host, platform_label, power_config_overrides
from .ui_assets import load_host_ui_css, load_host_ui_js


def _asset_version_token(asset_name: str) -> str:
    asset_path = Path(__file__).resolve().parent / str(asset_name or "").strip()
    try:
        return str(int(asset_path.stat().st_mtime))
    except Exception:
        return APP_VERSION


# The Home Assistant Supervisor's Ingress proxy, the only address Ingress requests come from.
HA_INGRESS_PROXY = "172.30.32.2"
WEBUI_PASSWORD_MIN = 8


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


def _apply_platform_power_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(cfg or {})
    out.update(power_config_overrides(current_host()))
    return out

def _render_mode_toggle_html() -> str:
    firmware_button = '<button id="viewFirmwareBtn" class="secondary" type="button">Firmware</button>'
    return (
        '<div class="mode-toggle">'
        '<button id="viewSetupBtn" class="secondary" type="button">Setup</button>'
        f'{firmware_button}'
        '<button id="viewMonitorBtn" class="secondary" type="button">Dashboard</button>'
        '<button id="viewPagesBtn" class="secondary" type="button">Pages</button>'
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


def _integration_title(integration_id: str, host: HostDescription) -> str:
    spec = get_integration_spec(integration_id)
    if spec is None:
        return integration_id
    if host.is_homeassistant and spec.homeassistant_title:
        return spec.homeassistant_title
    return spec.title or integration_id


def _render_config_field_input(
    field: Any,
    cfg: Dict[str, Any],
    host: HostDescription,
    *,
    row_class: str = "",
) -> str:
    ha = host.is_homeassistant
    field_name = str(field.name)
    label = str((field.homeassistant_label if ha else field.label) or field_name)
    hint = str((field.homeassistant_hint if ha else field.hint) or "")
    value = cfg.get(field_name, field.default)
    secret_field = bool(getattr(field, "secret", False))

    if ha and getattr(field, "readonly_when_homeassistant", False):
        readonly_value = str(field.homeassistant_value or value or "")
        control = f'<div class="hint" style="margin-bottom:6px;"><code>{html.escape(readonly_value)}</code></div>'
    elif getattr(field, "checkbox", False):
        checked_attr = " checked" if _clean_bool(value, bool(field.default)) else ""
        control = f'<input name="{html.escape(field_name)}" type="checkbox"{checked_attr}>'
    elif str(field.kind) in {"float", "int"}:
        step = str(field.input_step or ("0.1" if str(field.kind) == "float" else "1"))
        number_value = html.escape(str(value))
        control = f'<input name="{html.escape(field_name)}" type="number" step="{html.escape(step)}" value="{number_value}">'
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
    cfg: Dict[str, Any], integration_id: str, host: HostDescription
) -> str:
    ha = host.is_homeassistant
    spec = get_integration_spec(integration_id)
    if spec is None:
        return ""
    if getattr(spec, "homeassistant_only", False) and not ha:
        return ""
    title = _integration_title(integration_id, host)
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
        and not (ha and bool(getattr(choice, "homeassistant_hidden", False)))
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
                    host,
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
                    host,
                    row_class="source-row",
                )
            )
        if "disk_temp_device" in field_by_name:
            disk_rows.append(
                _render_config_field_input(
                    field_by_name["disk_temp_device"],
                    cfg,
                    host,
                    row_class="source-row",
                )
            )
        disk_choice = choice_by_select_id.get("diskDeviceSelect")
        if disk_choice is not None:
            disk_rows.append(_render_setup_choice_row(disk_choice, row_class="source-row detect-row"))

        thermal_rows: list[str] = []
        for field_name, select_id in (
            ("cpu_temp_sensor", "cpuTempSensorSelect"),
        ):
            field = field_by_name.get(field_name)
            if field is not None:
                thermal_rows.append(
                    _render_config_field_input(
                        field,
                        cfg,
                        host,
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
                        meta_text="",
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
                        meta_text="",
                    ),
                )
            )
        if thermal_rows:
            source_items.append(
                (
                    "thermals",
                    "CPU Temperature",
                    "mdi-thermometer-lines",
                    _render_source_group(
                        "thermals",
                        "CPU Temperature",
                        "T",
                        "".join(thermal_rows),
                        meta_text="",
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
            _render_config_field_input(field, cfg, host)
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
    services_html: str,
    power_html: str,
    security_html: str,
    advanced_html: str,
) -> str:
    panes: list[tuple[str, str, str, str]] = [
        ("connection", "Connection", "mdi-usb-port", connection_html + telemetry_html),
        ("sources", "Sources", "mdi-chip", sources_html),
        ("workloads", "Workloads", "mdi-server-outline", workloads_html),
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
        return '<div class="monitor-note">Loading dashboard...</div>'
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
        return '<div class="monitor-note">Loading workloads...</div>'
    sections: list[str] = []
    for detail in details:
        detail_id = str(detail.get("detail_id") or "").strip()
        if not detail_id:
            continue
        title = html.escape(str(detail.get("title") or detail_id))
        icon_class = html.escape(str(detail.get("icon_class") or "mdi-apps"))
        span_class = html.escape(str(detail.get("span_class") or "span6"))
        waiting_text = html.escape(str(detail.get("waiting_text") or "Waiting for data..."))
        show_all_text = html.escape(str(detail.get("show_all_text") or "Show all"))
        detail_id_html = html.escape(detail_id)
        body = (
            f'<div class="mcard">'
            f'<div class="workload-summary" id="{detail_id_html}Summary" hidden>'
            f'<div class="workload-summary-value" id="{detail_id_html}SummaryValue">--</div>'
            f'<div class="workload-summary-sub" id="{detail_id_html}SummarySub"></div>'
            f'</div>'
            f'<div class="metric-sub" id="{detail_id_html}MoreHint">{waiting_text}</div>'
            f'<ul class="docker-list" id="{detail_id_html}PrimaryList"></ul>'
            f'<details><summary class="monitor-note">{show_all_text}</summary>'
            f'<ul class="docker-list" id="{detail_id_html}AllList"></ul></details></div>'
        )
        sections.append(
            f'<section class="mgroup {span_class}">'
            f'<h3><span class="gicon" aria-hidden="true"><span class="mdi {icon_class}"></span></span>{title}</h3>'
            f'<div class="mgroup-grid">{body}</div></section>'
        )
    return "".join(sections)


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


def _platform_mode_label(value: Any) -> str:
    return platform_label(value)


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
        f'<div class="status-box"><div class="k">Bridge</div><div class="v {html.escape(_dashboard_status_class(agent_text))}" data-live-status="agent">{html.escape(agent_text)}</div></div>'
        f'<div class="status-box"><div class="k">Serial</div><div class="v {html.escape(_dashboard_status_class(serial_text))}" data-live-status="serial">{html.escape(serial_text)}</div></div>'
        f'<div class="status-box"><div class="k">ESP Wi-Fi</div><div class="v {html.escape(_dashboard_status_class(wifi_text))}" data-live-status="wifi">{html.escape(wifi_text)}</div></div>'
        f'<div class="status-box"><div class="k">Telemetry</div><div class="v {html.escape(_dashboard_status_class(telemetry_text))}" data-live-status="telemetry">{html.escape(telemetry_text)}</div></div>'
        f'<div class="status-box"><div class="k">Wi-Fi Signal</div><div class="v v-sm {html.escape(wifi_signal_class)}" data-live-status="wifi-signal">{html.escape(wifi_signal_text)}</div></div>'
        f'<div class="status-box"><div class="k">Mode</div><div class="v v-sm ok" data-live-status="platform-mode">{html.escape(mode_text)}</div></div>'
        f'<div class="status-box"><div class="k">Display</div><div class="v {html.escape(_dashboard_status_class(display_text))}" data-live-status="display">{html.escape(display_text)}</div></div>'
        '</div>'
        '</section>'
    )


def page_html(title: str, body: str) -> Any:
    mode_toggle_html = _render_mode_toggle_html()
    theme_toggle_html = _render_theme_toggle_html()
    bridge_mark_html = _render_bridge_mark_html()
    if current_host().is_homeassistant:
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
        from flask import Flask, Response, jsonify, redirect, request, session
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
    app.extensions["host_bridge_runner"] = pub   # for tests
    firmware_store = FirmwareStore(Path(cfg_path).resolve().parent / "firmware")
    firmware_recovery = Recovery()
    if cfg_migrated and cfg_migrated_from is not None and hasattr(pub, "log_event"):
        pub.log_event(f"[config migrated] {cfg_migrated_from} -> {cfg_path}")
    initial_cfg_raw = load_cfg(cfg_path)
    initial_cfg = _apply_platform_power_settings(initial_cfg_raw)
    initial_cfg, secret_updated = ensure_webui_session_secret(initial_cfg)
    if secret_updated or initial_cfg != initial_cfg_raw:
        atomic_write_json(cfg_path, initial_cfg)
    app.secret_key = str(initial_cfg.get("webui_session_secret") or secrets.token_hex(32))
    # A sign-in lasts 30 days in that browser; the cookie is not sent with requests that other sites start.
    app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                      PERMANENT_SESSION_LIFETIME=timedelta(days=30))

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

    # The page asks for a password on every visit but Home Assistant's own panel (Ingress, which signs people in
    # itself): with none set yet, the first visit sets one (owner's choice, 5 Dec 2026: a headless mini PC is reached
    # from another computer, so listening on the machine only would not do).
    def _password_hash() -> str:
        return _clean_str(load_cfg(cfg_path).get("webui_password_hash"), "")

    def _from_ingress() -> bool:
        # Only the Supervisor's Ingress proxy may skip it: the header alone could be sent by anyone.
        return (bool(request.headers.get("X-Ingress-Path")) and current_host().is_homeassistant
                and request.remote_addr == HA_INGRESS_PROXY)

    def _signed_in(password_hash: str) -> bool:
        # The session holds the end of the password's hash, so changing the password signs every browser out.
        return session.get("webui_authenticated") is True and session.get("webui_pw") == password_hash[-16:]

    def _sign_in(password_hash: str) -> None:
        session.permanent = True
        session["webui_authenticated"] = True
        session["webui_pw"] = password_hash[-16:]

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
    def refuse_cross_site_writes() -> Any:
        # A page on another site can make the visitor's browser post a form here (shutdown commands, Wi-Fi, firmware):
        # a request that changes anything must come from this page itself. The browser says where a request comes
        # from (Origin, else Referer); tools that send neither (curl) are not browsers and are let through, and so is
        # Home Assistant's Ingress, which serves the page from its own address.
        if request.method in ("GET", "HEAD", "OPTIONS") or _from_ingress():
            return None
        source = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if not source:
            return None
        source_host = urlparse(source).netloc.lower()   # "null" (a sandboxed page) has none and is refused
        allowed = {request.host.lower(), str(request.headers.get("X-Forwarded-Host") or "").lower()}
        if source_host and source_host in allowed:
            return None
        return jsonify({"ok": False, "message": "Refused: the request came from another site"}), 403

    @app.before_request
    def require_webui_login() -> Any:
        path = request.path or "/"
        if _from_ingress():
            return None
        if path in {"/login", "/logout", "/set-password", "/api/status", "/favicon.ico"}:
            return None
        if path.startswith("/static/host/"):
            return None
        password_hash = _password_hash()
        if not password_hash:
            if path.startswith("/api/"):
                return jsonify({"ok": False, "message": "Set a password for this page first"}), 401
            next_target = _safe_next_target(request.full_path if request.query_string else request.path)
            return redirect(f"{url_for('set_password')}?next={quote_plus(next_target)}")
        if _signed_in(password_hash):
            return None
        if path.startswith("/api/"):
            return jsonify({"ok": False, "message": "Authentication required"}), 401
        return _login_redirect()

    def _auth_page(title: str, intro: str, error: str, action: str, next_target: str, fields: str, button: str) -> str:
        ha = current_host().is_homeassistant
        err_html = f'<div class="err">{html.escape(error)}</div>' if error else ""
        if ha:
            css_tag = f"<style>{load_host_ui_css()}</style>"
        else:
            css_url = url_for("host_static_asset", asset_name="host_ui.css", v=_asset_version_token("host_ui.css"))
            css_tag = f'<link rel="stylesheet" href="{html.escape(css_url)}">'
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>ESP Host Bridge: {html.escape(title)}</title>
  <link rel="icon" href="/favicon.ico">
  {css_tag}
</head>
<body>
  <div class="shell" style="max-width:520px;">
    <div class="card">
      <h1 style="margin-top:0;">ESP Host Bridge</h1>
      <p class="hint">{intro}</p>
      {err_html}
      <form method="post" action="{html.escape(action)}">
        <input type="hidden" name="next" value="{html.escape(next_target)}">
        {fields}
        <div class="actions"><button type="submit">{html.escape(button)}</button></div>
      </form>
    </div>
  </div>
</body>
</html>"""

    @app.route("/set-password", methods=["GET", "POST"])
    def set_password() -> Any:
        # Only while none is set; afterwards it is changed in Setup, signed in.
        if _password_hash():
            return redirect(url_for("login"))
        next_target = _safe_next_target(request.values.get("next", "/"))
        error = ""
        if request.method == "POST":
            first = str(request.form.get("password") or "")
            again = str(request.form.get("password_again") or "")
            if len(first) < WEBUI_PASSWORD_MIN:
                error = f"Use at least {WEBUI_PASSWORD_MIN} characters."
            elif first != again:
                error = "The two passwords are not the same."
            else:
                cfg = load_cfg(cfg_path)
                cfg["webui_password_hash"] = generate_password_hash(first)
                cfg["webui_auth_enabled"] = True
                cfg, _ = ensure_webui_session_secret(cfg)
                atomic_write_json(cfg_path, cfg)
                if hasattr(pub, "log_event"):
                    pub.log_event("[web page password set]")
                _sign_in(cfg["webui_password_hash"])
                return redirect(next_target)
        fields = (
            '<div class="row"><label>Password</label><div><input name="password" type="password" '
            'autocomplete="new-password" autofocus></div></div>'
            '<div class="row"><label>Again</label><div><input name="password_again" type="password" '
            'autocomplete="new-password"></div></div>')
        return _auth_page("Set a password", "Set a password for this page. It is asked for on every new browser "
                          f"from now on (at least {WEBUI_PASSWORD_MIN} characters).", error, url_for("set_password"),
                          next_target, fields, "Set password")

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Any:
        password_hash = _password_hash()
        next_target = _safe_next_target(request.values.get("next", "/"))
        if not password_hash:
            return redirect(f"{url_for('set_password')}?next={quote_plus(next_target)}")
        error = ""
        if request.method == "POST":
            submitted_password = str(request.form.get("password") or "")
            if submitted_password and check_password_hash(password_hash, submitted_password):
                _sign_in(password_hash)
                return redirect(next_target)
            error = "Incorrect password."
        fields = ('<div class="row"><label>Password</label><div><input name="password" type="password" '
                  'autocomplete="current-password" autofocus></div></div>')
        return _auth_page("Sign in", "Enter your password to continue.", error, url_for("login"), next_target,
                          fields, "Sign In")

    @app.post("/logout")
    def logout() -> Any:
        session.pop("webui_authenticated", None)
        session.pop("webui_pw", None)
        return redirect(url_for("login"))

    @app.get("/")
    def index() -> str:
        cfg = load_cfg(cfg_path)
        host = current_host()
        ha = host.is_homeassistant
        st = build_browser_status_payload(
            pub.status(),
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
        if ha:
            host_ui_js_tag = f"<script>{load_host_ui_js()}</script>"
        else:
            host_ui_js_url = url_for("host_static_asset", asset_name="host_ui.js", v=_asset_version_token("host_ui.js"))
            host_ui_js_tag = f'<script src="{html.escape(host_ui_js_url)}"></script>'
        monitor_dashboard = st.get("monitor_dashboard") or []
        monitor_details = st.get("monitor_details") or []
        if ha:
            power_commands_body = f"""
      <div class=\"row\"><label>Power Control Path</label><div><input type=\"text\" value=\"Home Assistant Supervisor host API\" readonly></div></div>
      <div class=\"row\"><label>Allow Host Commands</label><div><input name=\"allow_host_cmds\" type=\"checkbox\" {'checked' if cfg.get('allow_host_cmds') else ''}><div class=\"hint\">Allow shutdown and restart requests from the ESP.</div></div></div>
            """
        else:
            power_readonly_attr = ''
            host_power_detect_hint = "Detect fills in commands for this host."
            shutdown_command_hint = "Example: <code>systemctl poweroff</code>"
            restart_command_hint = "Example: <code>systemctl reboot</code>"
            host_cmd_use_sudo_hint = "Requires passwordless sudo for these commands."
            if current_host().is_unraid:
                power_readonly_attr = ' readonly'
                host_power_detect_hint = "Detect fills in commands for this host."
                shutdown_command_hint = "Unraid shutdown uses <code>/usr/local/sbin/powerdown</code> when available."
                restart_command_hint = "Unraid restart uses <code>/sbin/reboot</code> when available."
                host_cmd_use_sudo_hint = "Not used because the plugin runs as root."
            power_commands_body = f"""
      <div class=\"row\"><label>Host Power Commands</label><div><div class=\"actions\" style=\"margin-top:0;\"><button id=\"detectHostPowerBtn\" class=\"secondary\" type=\"button\">Detect Commands</button><button id=\"checkHostPowerBtn\" class=\"secondary\" type=\"button\">Check Permissions</button></div><div class=\"hint\">{host_power_detect_hint}</div><div id=\"hostPowerDetectResult\" class=\"hint\" style=\"margin-top:6px;\"></div><div id=\"hostPowerCheckResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
      <div class=\"row\"><label>Shutdown Command</label><div><input id=\"shutdownCmdInput\" name=\"shutdown_cmd\" type=\"text\" value=\"{html.escape(str(cfg.get('shutdown_cmd', '')))}\"{power_readonly_attr}><div class=\"hint\">{shutdown_command_hint}</div></div></div>
      <div class=\"row\"><label>Restart Command</label><div><input id=\"restartCmdInput\" name=\"restart_cmd\" type=\"text\" value=\"{html.escape(str(cfg.get('restart_cmd', '')))}\"{power_readonly_attr}><div class=\"hint\">{restart_command_hint}</div></div></div>
      <div class=\"row\"><label>Allow Host Commands</label><div><input name=\"allow_host_cmds\" type=\"checkbox\" {'checked' if cfg.get('allow_host_cmds') else ''}><div class=\"hint\">Allow shutdown and restart requests from the ESP.</div></div></div>
      <div class=\"row\"><label>Use sudo</label><div><input name=\"host_cmd_use_sudo\" type=\"checkbox\" {'checked' if cfg.get('host_cmd_use_sudo') else ''}{' disabled' if current_host().is_unraid else ''}><div class=\"hint\">{host_cmd_use_sudo_hint}</div></div></div>
            """
        saved_webui_password_placeholder = secret_placeholder_text(
            bool(_clean_str(cfg.get("webui_password_hash"), "")),
            REDACTED_SECRET_TEXT,
        )
        webui_password_hint = "Leave blank to keep the current password. Asked for on every browser."
        connection_rows = f"""
      <div class=\"row\"><label>Serial Port</label><div><div style=\"display:flex; align-items:center; gap:8px; flex-wrap:wrap;\"><input id=\"serialPortInput\" name=\"serial_port\" type=\"text\" value=\"{html.escape(str(cfg.get('serial_port', '')))}\"><span id=\"serialPortChip\" class=\"sensor-chip auto\">Auto</span></div><div class=\"hint\">Blank for auto-detect. Use <code>NONE</code> to disable serial.</div></div></div>
      <div class=\"row\"><label>Detected Ports</label><div><div class=\"actions\" style=\"margin-top:0;\"><select id=\"serialPortsSelect\" style=\"min-width:280px; flex:1;\"><option value=\"\">(click Refresh Ports)</option></select><button id=\"refreshPortsBtn\" class=\"secondary\" type=\"button\">Refresh Ports</button><button id=\"useSelectedPortBtn\" class=\"secondary\" type=\"button\">Use Port</button></div><div id=\"portsResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
      <div class=\"row\"><label>Baud Rate</label><div><input id=\"baudInput\" name=\"baud\" type=\"number\" value=\"{html.escape(str(cfg.get('baud', 115200)))}\"></div></div>
      <div class=\"row\"><label>Port Test</label><div><button id=\"testSerialBtn\" class=\"secondary\" type=\"button\">Test Port</button><div id=\"testSerialResult\" class=\"hint\" style=\"margin-top:6px;\"></div></div></div>
        """
        telemetry_rows = f"""
      <div class=\"row\"><label>Update Interval (s)</label><div><input name=\"interval\" type=\"number\" step=\"0.1\" value=\"{html.escape(str(cfg.get('interval', 1.0)))}\"></div></div>
      <div class=\"row\"><label>Connection Timeout (s)</label><div><input name=\"timeout\" type=\"number\" step=\"0.1\" value=\"{html.escape(str(cfg.get('timeout', 2.0)))}\"></div></div>
        """
        connection_html = (
            _render_setup_panel(
                "bridge_connection",
                "Serial Connection",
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
        firmware_html = _render_firmware_html()
        host_setup_html = _render_integration_setup_panel(cfg, "host", host)
        sources_html = "".join(part for part in (host_setup_html,) if part)
        workloads_html = _render_setup_subpane_group(
            "workloads",
            [
                ("vms", "Virtual Machines" if not ha else "Integrations", "mdi-monitor-multiple", _render_integration_setup_panel(cfg, "vms", host)),
                ("docker", "Docker" if not ha else "Add-ons", "mdi-docker", _render_integration_setup_panel(cfg, "docker", host)),
            ],
            default_key="vms",
        )
        service_panels = []
        if current_host().is_unraid and not ha:
            service_panels.append(("unraid", "Unraid API", "mdi-server-network", _render_integration_setup_panel(cfg, "unraid", host)))
        services_html = _render_setup_subpane_group(
            "services",
            service_panels,
            default_key=service_panels[0][0] if service_panels else "",
        ) if service_panels else ""
        power_html = _render_setup_panel(
            "power_commands",
            "Power Commands",
            "mdi-power",
            power_commands_body,
            description="",
        )
        security_html = _render_setup_panel(
            "direct_webui_security",
            "Authentication",
            "mdi-lock-outline",
            f"""
      <div class=\"row\"><label>Change Password</label><div><div class=\"secret-input-wrap\"><input name=\"webui_password\" type=\"password\" autocomplete=\"new-password\" placeholder=\"{html.escape(saved_webui_password_placeholder)}\"><button class=\"secret-toggle-btn\" type=\"button\" data-secret-toggle=\"webui_password\" aria-label=\"Show password\" title=\"Show password\"><span class=\"mdi mdi-eye-off-outline\" aria-hidden=\"true\"></span></button></div><div class=\"hint\">{webui_password_hint}</div></div></div>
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
            services_html=services_html,
            power_html=power_html,
            security_html=security_html,
            advanced_html=advanced_html,
        )
        firmware_view_html = ""
        if firmware_html.strip():
            firmware_view_html = f"""
<div id="firmwareView">
  <div class="firmware-shell">
    <div class="dashboard-head">
      <div class="dashboard-title">Firmware</div>
    </div>
    {firmware_html}
  </div>
</div>
"""
        body = f"""
<div id=\"setupView\" class=\"grid\">
  <div class=\"card\">
    {msg_html}
    {err_html}
    <form method=\"post\" action=\"{html.escape(save_action)}\">
      {setup_shell_html}
      <div id=\"hostConfigActions\" class=\"actions form-actions-sticky\">
        <button type=\"submit\">Save + Restart</button>
        <button class=\"secondary\" type=\"submit\" formaction=\"{html.escape(save_action)}?restart=0\">Save Only</button>
      </div>
    </form>
  </div>
</div>
{firmware_view_html}
<div id="monitorView" class="card">
  <div class="monitor-shell">
    <div class="dashboard-head">
      <div class="dashboard-title">Dashboard</div>
    </div>
    {_render_dashboard_status_row(st)}
    <div class="dashboard-grid">
      <div class="dashboard-main">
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
              <span class="card-title">Workloads</span>
            </span>
          </summary>
          <div class="dashboard-section-body">
            <div id="monitorDetailSectionsWorkloads">{_render_monitor_detail_sections(monitor_details)}</div>
          </div>
        </details>
      </div>
    </div>
  </div>
</div>
<div id="pagesView" class="card">
  <div class="dashboard-head">
    <div class="dashboard-title">Pages</div>
  </div>
  <div id="pagesEditor" class="pages-editor"
       data-layout="{html.escape(url_for('api_layout'))}"
       data-layout-send="{html.escape(url_for('api_layout_send'))}"
       data-feed="{html.escape(url_for('api_display_feed'))}"
       data-js="{html.escape(url_for('display_panel_asset', name='hk_panel.js'))}"
       data-wasm="{html.escape(url_for('display_panel_asset', name='hk_panel.wasm'))}"></div>
</div>
<div id="logsView" class="card">
  <div class="logs-shell">
    <section class="bridge-control-strip" aria-label="Bridge status and controls">
      <div class="bridge-control-copy">
        <div class="card-title">Bridge Status</div>
        <strong class="bridge-control-value {html.escape(_dashboard_status_class('Running' if st.get('running') else 'Stopped'))}" data-live-status="agent">{html.escape('Running' if st.get('running') else 'Stopped')}</strong>
      </div>
      <div class="actions logs-toolbar-main bridge-control-actions">
        <form method="post" action="{html.escape(start_action)}" style="display:inline;"><button class="secondary" type="submit">Start Bridge</button></form>
        <form method="post" action="{html.escape(restart_action)}" style="display:inline;"><button type="submit">Restart Bridge</button></form>
        <form method="post" action="{html.escape(stop_action)}" style="display:inline;"><button class="danger" type="submit">Stop Bridge</button></form>
      </div>
    </section>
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
            <pre id="commLogs">{html.escape(comm_logs) if comm_logs else 'No bridge events.'}</pre>
          </div>
        </section>
        <section class="dashboard-section logs-section">
          <div class="card-head">
            <div>
              <div class="card-title">Bridge Log</div>
            </div>
          </div>
          <div class="dashboard-section-body">
            <div class="logs-toolbar">
              <div class="actions logs-toolbar-main">
                <button id="clearLogsBtn" class="secondary" type="button">Clear</button>
                <button id="downloadLogsBtn" class="secondary" type="button">Download</button>
              </div>
              <div class="logs-filter-pills" role="group" aria-label="Bridge log filters">
                <button id="logsFilterAllBtn" class="secondary logs-filter-pill" type="button" aria-pressed="true">All</button>
                <button id="logsFilterIssuesBtn" class="secondary logs-filter-pill" type="button" aria-pressed="false">Warnings / Errors</button>
                <button id="toggleHideMetricLogsBtn" class="secondary logs-filter-pill" type="button" aria-pressed="false">Hide Frames</button>
                <button id="toggleLogsFollowBtn" class="secondary logs-filter-pill" type="button" aria-pressed="true">Follow</button>
              </div>
            </div>
            <pre id="logs">{html.escape(logs) if logs else 'No bridge log entries.'}</pre>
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
      "firmware": url_for("api_firmware"),
      "host_power_defaults": url_for("api_host_power_defaults") if not ha else "",
      "host_power_check": url_for("api_host_power_check") if not ha else "",
      "config_secret_base": url_for("api_config_secret", field_name="__FIELD__"),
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
<script src="{html.escape(url_for('display_panel_asset', name='display_panel.js'))}"></script>
<link rel="stylesheet" href="{html.escape(url_for('pages_editor_asset', name='pages_editor.css'))}">
<style>@font-face {{ font-family: "HostKeyPageIcons"; src: url("{html.escape(url_for('pages_editor_asset', name='pages_icons.ttf'))}") format("truetype"); }}</style>
<script src="{html.escape(url_for('pages_editor_asset', name='pages_model.js'))}"></script>
{host_ui_js_tag}
<script src="{html.escape(url_for('pages_editor_asset', name='pages_editor.js'))}"></script>
"""
        return page_html("ESP Host Bridge", body)

    @app.post("/save")
    def save() -> Any:
        cfg = cfg_from_form(request.form)
        existing_cfg = load_cfg(cfg_path)
        cfg = preserve_secret_fields(cfg, existing_cfg)
        cfg = _apply_platform_power_settings(cfg)
        cfg["webui_session_secret"] = _clean_str(existing_cfg.get("webui_session_secret"), "")
        cfg["webui_password_hash"] = _clean_str(existing_cfg.get("webui_password_hash"), "")
        # The password is always required (set at the first visit); here it can only be changed, never removed.
        cfg["webui_auth_enabled"] = True
        submitted_password = _clean_str(request.form.get("webui_password"), "")
        if submitted_password:
            if len(submitted_password) < WEBUI_PASSWORD_MIN:
                return _redir(f"the password needs at least {WEBUI_PASSWORD_MIN} characters", key="err")
            cfg["webui_password_hash"] = generate_password_hash(submitted_password)
        cfg, secret_updated = ensure_webui_session_secret(cfg)
        ok, message = validate_cfg(cfg)
        if not ok:
            return _redir(message, key="err")
        atomic_write_json(cfg_path, cfg)
        if secret_updated:
            app.secret_key = str(cfg.get("webui_session_secret") or app.secret_key)
        if submitted_password:
            _sign_in(cfg["webui_password_hash"])   # this browser stays signed in; every other one signs in again
        restart = int(request.args.get("restart", "1"))
        if restart:
            ok_run, message_run = pub.restart(cfg)
            if not ok_run:
                return _redir(message_run, key="err")
            return redirect(f"{url_for('index')}?msg=Saved+and+restarted")
        return redirect(f"{url_for('index')}?msg=Saved")

    @app.post("/start")
    def start_proc() -> Any:
        cfg = _apply_platform_power_settings(load_cfg(cfg_path))
        ok, message = pub.start(cfg)
        return _redir(message, key="msg" if ok else "err")

    @app.post("/restart")
    def restart_proc() -> Any:
        cfg = _apply_platform_power_settings(load_cfg(cfg_path))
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
            redact_mask=REDACTED_SECRET_TEXT,
        )
        if not current_host().is_unraid:
            status["integration_dashboard"] = [
                row for row in list(status.get("integration_dashboard", []) or [])
                if str((row or {}).get("integration_id") or "").strip().lower() != "unraid"
            ]
            health = status.get("integration_health")
            if isinstance(health, dict):
                health.pop("unraid", None)
        return jsonify(status)

    # ---- The display panel (display_feed.py, display_panel/) ----

    display_panel_dir = Path(__file__).resolve().parent / "display_panel"
    display_panel_files = {
        "display_panel.js": "application/javascript",
        "hk_panel.js": "application/javascript",
        "hk_panel.wasm": "application/wasm",
    }

    @app.get("/display-panel/<name>")
    def display_panel_asset(name: str) -> Any:
        mimetype = display_panel_files.get(name)
        path = display_panel_dir / name
        if mimetype is None or not path.is_file():
            return Response("Not Found", status=404, mimetype="text/plain")
        resp = Response(path.read_bytes(), status=200, mimetype=mimetype)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/api/display/feed")
    def api_display_feed() -> Any:
        try:
            since_id = max(0, int(request.args.get("since", "0")))
        except ValueError:
            since_id = 0
        feed = pub.display_feed.since(since_id)
        # The layout the display draws, for the panel to start from: the text Host Bridge sent when the display
        # reports that number, "" for the built-in default (0), null when it holds one this Host Bridge did not send.
        reported = pub.display_feed.layout_status().get("layout")
        sent = layout_store.load().get("sent") or {}
        text = None
        if reported == 0:
            text = ""
        elif reported is not None and sent.get("number") == reported:
            text = str(sent.get("text") or "")
        feed["layout"] = {"number": reported, "text": text}
        return jsonify(feed)

    @app.post("/api/display/shot")
    def api_display_shot_request() -> Any:
        ok, message = pub.request_screenshot()
        return jsonify({"ok": ok, "message": message}), (200 if ok else 409)

    @app.get("/api/display/shot")
    def api_display_shot() -> Any:
        shot = pub.display_feed.shot()
        if shot is None:
            return jsonify({"ok": False, "message": "No screenshot yet"}), 404
        resp = jsonify({"ok": True, "shot": shot})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/display/shot.png")
    def api_display_shot_png() -> Any:
        from .hb1_shot import png_of

        shot = pub.display_feed.shot()
        if shot is None:
            return Response("No screenshot yet", status=404, mimetype="text/plain")
        pixels = base64.b64decode(shot["rgb565"])
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(float(shot.get("at") or time.time())))
        return Response(png_of(pixels, int(shot["w"]), int(shot["h"])), mimetype="image/png",
                        headers={"Content-Disposition": f'inline; filename="host-key-{ts}.png"',
                                 "Cache-Control": "no-store"})

    # ---- The Pages editor (layout.py, layout_store.py, pages_editor/) ----

    from . import layout as layout_mod
    from .layout_store import LayoutStore, store_path_for

    layout_store = LayoutStore(store_path_for(cfg_path))
    pub.layout_file = layout_store.path
    pages_editor_dir = Path(__file__).resolve().parent / "pages_editor"
    pages_editor_files = {
        "pages_model.js": "application/javascript",
        "pages_editor.js": "application/javascript",
        "pages_editor.css": "text/css",
        "pages_icons.ttf": "font/ttf",
    }

    @app.get("/pages-editor/<name>")
    def pages_editor_asset(name: str) -> Any:
        mimetype = pages_editor_files.get(name)
        path = pages_editor_dir / name
        if mimetype is None or not path.is_file():
            return Response("Not Found", status=404, mimetype="text/plain")
        resp = Response(path.read_bytes(), status=200, mimetype=mimetype)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    NO_NEW_PAGES = {"ok": False, "code": "PAGES", "message": "New pages are not available in this release"}

    def _layout_payload() -> Dict[str, Any]:
        data = layout_store.load()
        display = pub.display_feed.layout_status()
        sent = data.get("sent") or None
        answer = data.get("answer")
        # The display's answer to the layout sent last is kept with it, so it survives a restart of the web UI.
        live = display.get("answer")
        if sent and live and live.get("number") == sent.get("number") and live != answer:
            layout_store.record_answer(live)
            answer = live
        draft_text = ""
        draft_error = None
        try:
            draft_text = layout_mod.format_layout(layout_mod.from_dict(data["draft"]))
        except layout_mod.LayoutError as e:
            draft_error = {"code": e.code, "message": str(e)}
        return {
            "draft": data["draft"],
            "draft_text": draft_text,
            "draft_error": draft_error,
            "default": layout_mod.default_layout().to_dict(),
            "sent": sent,
            "answer": answer,
            "display": {key: display[key] for key in ("connected", "fw", "caps", "layout", "note")},
            "names": display["names"],
            "lists": {
                "icons": list(layout_mod.ICONS),
                "metrics": list(layout_mod.METRICS),
                "pages": dict(layout_mod.PAGE_TITLES),
                "info_pages": list(layout_mod.INFO_PAGES),
            },
            "agent_running": pub.agent_running(),
        }

    @app.get("/api/layout")
    def api_layout() -> Any:
        resp = jsonify(_layout_payload())
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.put("/api/layout")
    def api_layout_put() -> Any:
        body = request.get_json(silent=True) or {}
        try:
            checked = layout_mod.from_dict(body.get("layout") if isinstance(body, dict) else None)
        except layout_mod.LayoutError as e:
            return jsonify({"ok": False, "code": e.code, "message": str(e)}), 400
        if checked.pages:
            return jsonify(NO_NEW_PAGES), 400
        layout_store.save_draft(checked.to_dict())
        return jsonify({"ok": True, "text": layout_mod.format_layout(checked)})

    @app.post("/api/layout/default")
    def api_layout_default() -> Any:
        layout_store.save_draft(layout_mod.default_layout().to_dict())
        return jsonify({"ok": True, **_layout_payload()})

    @app.post("/api/layout/send")
    def api_layout_send() -> Any:
        try:
            checked = layout_mod.from_dict(layout_store.load()["draft"])
        except layout_mod.LayoutError as e:
            return jsonify({"ok": False, "code": e.code, "message": str(e)}), 400
        if checked.pages:
            return jsonify(NO_NEW_PAGES), 400
        caps = pub.display_feed.layout_status()["caps"]
        if caps and "layout" not in caps:
            return jsonify({"ok": False, "code": "FIRMWARE",
                            "message": "The display's firmware does not take layouts yet"}), 409
        if caps and len(checked.homes) > 1 and "homes" not in caps:
            return jsonify({"ok": False, "code": "FIRMWARE",
                            "message": "The display's firmware takes one HOME page; update it first"}), 409
        text = layout_mod.format_layout(checked)
        number = layout_store.next_number()
        ok, message = pub.send_layout(number, text)
        if not ok:
            return jsonify({"ok": False, "code": "AGENT", "message": message}), 409
        layout_store.record_sent(text, number)
        return jsonify({"ok": True, "number": number, "message": message})

    @app.get("/api/config")
    def api_config() -> Any:
        cfg = _apply_platform_power_settings(load_cfg(cfg_path))
        return jsonify(redact_cfg(cfg, REDACTED_SECRET_TEXT))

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

    register_firmware_routes(app, pub, firmware_store, firmware_recovery,
                             lambda: _apply_platform_power_settings(load_cfg(cfg_path)))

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

    if not current_host().is_homeassistant:
        @app.get("/api/host-power-defaults")
        def api_host_power_defaults() -> Any:
            return jsonify(build_host_power_command_defaults())

        @app.post("/api/host-power-check")
        def api_host_power_check() -> Any:
            payload = request.get_json(silent=True) or {}
            if not isinstance(payload, dict):
                payload = {}
            result = check_host_power_command_permissions(
                use_sudo=_clean_bool(payload.get("host_cmd_use_sudo"), False),
                shutdown_cmd=_clean_str(payload.get("shutdown_cmd"), ""),
                restart_cmd=_clean_str(payload.get("restart_cmd"), ""),
            )
            return jsonify(result), (200 if result.get("ok") else 400)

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
        body = pub.logs_all_text() or "No bridge log entries.\n"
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
        body = pub.comm_logs_all_text() or "No bridge events.\n"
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
        cfg = _apply_platform_power_settings(load_cfg(cfg_path))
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
    # Not a line per request: the page asks several times a second, and over months that log fills the disk (on Unraid,
    # the USB flash drive). Problems still show.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    app.run(host=host, port=port, debug=False)
    return 0

def webui_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="esp-host-bridge webui")
    ap.add_argument("--host", default=None, help="Bind host (default from WEBUI_HOST or 0.0.0.0)")
    ap.add_argument("--port", type=int, default=None, help="Bind port (default from WEBUI_PORT or 8654)")
    return ap
