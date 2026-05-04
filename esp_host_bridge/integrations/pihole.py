from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from .base import (
    CleanerSet,
    CommandContext,
    CommandSpec,
    ConfigFieldSpec,
    DISPLAY_SLEEP_POLL_MULTIPLIER,
    DashboardCardSpec,
    DashboardDetailSpec,
    DashboardGroupSpec,
    IntegrationSpec,
    PollContext,
    PreviewCardSpec,
    PreviewPageSpec,
    poll_due_for_view,
    record_poll_failure,
    record_poll_success,
)
from ..poll_profiles import (
    POLL_BUCKET_FAST,
    POLL_BUCKET_SLOW,
    normalize_poll_profile,
    profile_scaled_interval,
    resolve_profile_interval,
)

PIHOLE_WARN_INTERVAL_SECONDS = 30.0
PIHOLE_POLL_TIMEOUT_CAP_SECONDS = 0.75
PIHOLE_ACTIVE_POLL_INTERVAL_SECONDS = 10.0

PIHOLE_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "pihole_polling_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable Pi-hole Polling",
        hint="Poll Pi-hole v6 summary data and enable basic DNS controls.",
        section_key="pihole",
    ),
    ConfigFieldSpec(
        "pihole_url",
        "str",
        "",
        cli_flag="--pihole-url",
        label="Pi-hole URL",
        hint="Base Pi-hole URL, for example <code>http://192.168.1.2</code> or <code>http://pi.hole/admin</code>.",
        section_key="pihole",
    ),
    ConfigFieldSpec(
        "pihole_app_password",
        "str",
        "",
        secret=True,
        cli_flag="--pihole-app-password",
        label="Pi-hole App Password",
        hint="Pi-hole v6 application password used for API auth and blocking controls.",
        section_key="pihole",
    ),
    ConfigFieldSpec(
        "pihole_interval",
        "float",
        30.0,
        cli_flag="--pihole-interval",
        label="Pi-hole Poll Interval (s)",
        hint="How often Pi-hole summary data is refreshed.",
        section_key="pihole",
        input_step="0.1",
    ),
)

PIHOLE_COMMANDS = (
    CommandSpec(
        command_id="pihole_block_on",
        owner_id="pihole",
        patterns=("pihole_block_on",),
        match_kind="exact",
        label="Enable Pi-hole Blocking",
    ),
    CommandSpec(
        command_id="pihole_block_off",
        owner_id="pihole",
        patterns=("pihole_block_off",),
        match_kind="exact",
        label="Disable Pi-hole Blocking",
        destructive=True,
        confirmation_text="Disable Pi-hole blocking?",
    ),
    CommandSpec(
        command_id="pihole_restart_dns",
        owner_id="pihole",
        patterns=("pihole_restart_dns",),
        match_kind="exact",
        label="Restart Pi-hole DNS",
    ),
)

PIHOLE_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="pihole_summary",
        title="Pi-hole",
        icon_class="mdi-shield-outline",
        cards=(
            DashboardCardSpec(
                card_id="PiholeBlocking",
                label="Blocking",
                render_kind="text_metric",
                metric_key="PIHOLEBLOCK",
                subtext="Current blocking state",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="PiholeBlockedPct",
                label="Blocked %",
                render_kind="integer_percent",
                metric_key="PIHOLEPCT",
                subtext="Blocked queries today",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="PiholeQueries",
                label="Queries / Blocked",
                render_kind="pair_round",
                metric_key="PIHOLEQUERIES",
                secondary_metric_key="PIHOLEBLOCKED",
                subtext="Queries / Blocked today",
                severity_kind="always_ok",
            ),
        ),
    ),
)

PIHOLE_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="pihole_status",
        title="Pi-hole Status",
        render_kind="status_list",
        waiting_text="Waiting for Pi-hole summary data...",
        show_all_text="Show Pi-hole details",
        span_class="span6",
    ),
)

PIHOLE_PREVIEW_CARDS = (
    PreviewCardSpec(
        card_id="PIHOLE",
        label="Pi-hole",
        icon_class="mdi-shield-outline",
        render_kind="text_metric",
        metric_key="PIHOLEBLOCK",
        subtext="DNS blocking",
    ),
)

PIHOLE_PREVIEW_PAGES = (
    PreviewPageSpec(
        page_id="pihole",
        dom_id="espPagePihole",
        preview_order=2,
        render_kind="pihole",
        title="PI-HOLE",
        footer="Pi-hole",
        render_data={
            "status_id": "espPiholeStatusVal",
            "queries_id": "espPiholeQueriesVal",
            "blocked_id": "espPiholeBlockedVal",
            "pct_id": "espPiholePctVal",
            "clients_id": "espPiholeClientsVal",
            "domains_id": "espPiholeDomainsLine",
            "detail_id": "espPiholeDetailLine",
        },
        tab_label="Pi-hole",
        tab_icon_class="mdi-shield-outline",
        indicator_count=3,
        indicator_index=1,
        nav_down="home_2",
        nav_left="pihole_ctrl_1",
        nav_right="pihole_ctrl_2",
        home_button_parent_page="home_2",
        home_button_position="br",
        home_button_title="Pi-hole",
        home_button_icon_class="mdi-pi-hole",
        empty_title="Waiting for Pi-hole data",
        empty_subtitle="Waiting for Host Bridge",
        token_missing_title="Pi-hole polling disabled",
        token_missing_subtitle="Enable Pi-hole in Host Bridge",
        api_error_title="Pi-hole API unavailable",
        api_error_subtitle="Check Pi-hole URL or app password",
    ),
    PreviewPageSpec(
        page_id="pihole_ctrl_1",
        dom_id="espPagePiholeCtrl1",
        preview_order=2,
        render_kind="pihole_ctrl_1",
        title="PI-HOLE CTRL",
        footer="Pi-hole Ctrl 1",
        render_data={
            "badge_id": "espPiholeCtrlStatusBadge",
            "state_id": "espPiholeCtrlStateLine",
            "detail_id": "espPiholeCtrlDetailLine",
        },
        indicator_count=3,
        indicator_index=2,
        nav_down="home_2",
        nav_left="pihole_ctrl_2",
        nav_right="pihole",
        empty_title="Waiting for Pi-hole data",
        empty_subtitle="Waiting for Host Bridge",
        token_missing_title="Pi-hole polling disabled",
        token_missing_subtitle="Enable Pi-hole in Host Bridge",
        api_error_title="Pi-hole API unavailable",
        api_error_subtitle="Check Pi-hole URL or app password",
    ),
    PreviewPageSpec(
        page_id="pihole_ctrl_2",
        dom_id="espPagePiholeCtrl2",
        preview_order=2,
        render_kind="pihole_ctrl_2",
        title="PI-HOLE CTRL",
        footer="Pi-hole Ctrl 2",
        render_data={
            "badge_id": "espPiholeCtrl2StatusBadge",
            "state_id": "espPiholeCtrl2StateLine",
            "detail_id": "espPiholeCtrl2DetailLine",
        },
        indicator_count=3,
        indicator_index=3,
        nav_down="home_2",
        nav_left="pihole",
        nav_right="pihole_ctrl_1",
        empty_title="Waiting for Pi-hole data",
        empty_subtitle="Waiting for Host Bridge",
        token_missing_title="Pi-hole polling disabled",
        token_missing_subtitle="Enable Pi-hole in Host Bridge",
        api_error_title="Pi-hole API unavailable",
        api_error_subtitle="Check Pi-hole URL or app password",
    ),
)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except Exception:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _clean_text(value: Any, fallback: str = "") -> str:
    text = str(value or fallback).strip()
    if not text:
        text = fallback
    return text.replace("\r", " ").replace("\n", " ").strip()


def _normalize_base_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if not re.match(r"^https?://", raw, flags=re.I):
        raw = f"http://{raw}"
    parsed = urllib.parse.urlsplit(raw)
    path = (parsed.path or "").rstrip("/")
    for suffix in ("/admin/api", "/api", "/admin"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path.rstrip("/"), "", "")).rstrip("/")


def _pihole_api_url(base_url: str, path: str) -> str:
    base = _normalize_base_url(base_url)
    suffix = str(path or "").strip()
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    if not suffix.startswith("/api/"):
        suffix = "/api" + suffix if suffix != "/api" else "/api/"
    return base + suffix


def _request_json(
    base_url: str,
    path: str,
    timeout: float,
    *,
    method: str = "GET",
    payload: Any = None,
    sid: Optional[str] = None,
    csrf: Optional[str] = None,
) -> Any:
    url = _pihole_api_url(base_url, path)
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method.upper())
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "esp-host-bridge/pihole")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if sid:
        req.add_header("X-FTL-SID", sid)
    if csrf:
        req.add_header("X-FTL-CSRF", csrf)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        detail = raw.decode("utf-8", errors="ignore").strip()
        try:
            payload_obj = json.loads(detail) if detail else {}
        except Exception:
            payload_obj = {}
        msg = ""
        if isinstance(payload_obj, dict):
            msg = str(payload_obj.get("error") or payload_obj.get("message") or payload_obj.get("hint") or "").strip()
        if exc.code in {401, 403}:
            raise RuntimeError(msg or "Pi-hole authentication failed") from exc
        raise RuntimeError(msg or f"Pi-hole API HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Pi-hole API request failed ({exc.reason})") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", errors="ignore"))
    except Exception as exc:
        raise RuntimeError("Pi-hole API returned invalid JSON") from exc


def _pick_nested(obj: Any, *paths: Any) -> Any:
    for raw_path in paths:
        if raw_path is None:
            continue
        path = raw_path if isinstance(raw_path, tuple) else (raw_path,)
        cur = obj
        ok = True
        for key in path:
            if not isinstance(cur, dict) or key not in cur:
                ok = False
                break
            cur = cur.get(key)
        if ok and cur is not None:
            return cur
    return None


def _extract_version(payload: Any) -> str:
    for path in (
        ("version", "core", "local", "version"),
        ("version", "core", "version"),
        ("core", "local", "version"),
        ("core", "version"),
        ("version",),
    ):
        value = _pick_nested(payload, path)
        if value is not None:
            text = str(value).strip()
            if text:
                return text
    if isinstance(payload, dict):
        for value in payload.values():
            text = _extract_version(value)
            if text:
                return text
    return ""


def _parse_blocking(payload: Any) -> Optional[bool]:
    value = _pick_nested(payload, "blocking", "enabled", "status")
    if value is None and isinstance(payload, bool):
        return bool(payload)
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"enabled", "enable", "on", "true", "1"}:
        return True
    if text in {"disabled", "disable", "off", "false", "0"}:
        return False
    return None


def _parse_timer(payload: Any) -> Optional[int]:
    value = _pick_nested(payload, "timer")
    if value is None:
        return None
    timer = _safe_int(value, -1)
    if timer < 0:
        return None
    return int(timer)


def parse_summary(payload: Any) -> Dict[str, Any]:
    queries_today = _safe_int(_pick_nested(payload, ("queries", "total"), "dns_queries_today", "queries_today"), 0)
    blocked_today = _safe_int(_pick_nested(payload, ("queries", "blocked"), "ads_blocked_today", "blocked_today"), 0)
    percent_blocked = _safe_float(_pick_nested(payload, ("queries", "percent_blocked"), "ads_percentage_today", "percent_blocked"), 0.0)
    unique_domains = _safe_int(_pick_nested(payload, ("queries", "unique_domains"), "unique_domains"), 0)
    forwarded = _safe_int(_pick_nested(payload, ("queries", "forwarded"), "queries_forwarded"), 0)
    cached = _safe_int(_pick_nested(payload, ("queries", "cached"), "queries_cached"), 0)
    unique_clients = _safe_int(_pick_nested(payload, ("clients", "active"), ("clients", "total"), "unique_clients", "clients_ever_seen"), 0)
    domains_being_blocked = _safe_int(_pick_nested(payload, ("gravity", "domains_being_blocked"), "domains_being_blocked"), 0)
    return {
        "queries_today": max(0, queries_today),
        "blocked_today": max(0, blocked_today),
        "percent_blocked": max(0.0, percent_blocked),
        "unique_domains": max(0, unique_domains),
        "forwarded": max(0, forwarded),
        "cached": max(0, cached),
        "unique_clients": max(0, unique_clients),
        "domains_being_blocked": max(0, domains_being_blocked),
    }


def authenticate(base_url: str, app_password: str, timeout: float) -> Dict[str, Any]:
    password = str(app_password or "").strip()
    if not password:
        raise RuntimeError("Pi-hole application password is required")
    payload = _request_json(base_url, "/auth", timeout, method="POST", payload={"password": password})
    session = payload.get("session") if isinstance(payload, dict) else None
    if not isinstance(session, dict):
        raise RuntimeError("Pi-hole auth response is missing session data")
    if not bool(session.get("valid")):
        raise RuntimeError("Pi-hole application password was not accepted")
    sid = str(session.get("sid") or "").strip()
    csrf = str(session.get("csrf") or "").strip()
    validity = max(0, _safe_int(session.get("validity"), 0))
    if not sid:
        raise RuntimeError("Pi-hole auth response did not include a session id")
    return {"sid": sid, "csrf": csrf, "validity": validity}


def get_summary_bundle(base_url: str, timeout: float, *, sid: Optional[str] = None, csrf: Optional[str] = None) -> Dict[str, Any]:
    summary_payload = _request_json(base_url, "/stats/summary", timeout, sid=sid, csrf=csrf)
    blocking_payload = _request_json(base_url, "/dns/blocking", timeout, sid=sid, csrf=csrf)
    version_payload = _request_json(base_url, "/info/version", timeout, sid=sid, csrf=csrf)
    summary = parse_summary(summary_payload)
    summary.update(
        {
            "blocking_enabled": _parse_blocking(blocking_payload),
            "blocking_timer": _parse_timer(blocking_payload),
            "version": _extract_version(version_payload),
        }
    )
    return summary


def set_blocking(
    base_url: str,
    timeout: float,
    *,
    enabled: bool,
    sid: Optional[str] = None,
    csrf: Optional[str] = None,
    timer: Optional[int] = None,
) -> Dict[str, Any]:
    response = _request_json(
        base_url,
        "/dns/blocking",
        timeout,
        method="POST",
        payload={"blocking": bool(enabled), "timer": timer},
        sid=sid,
        csrf=csrf,
    )
    return {"blocking_enabled": _parse_blocking(response), "blocking_timer": _parse_timer(response)}


def restart_dns(base_url: str, timeout: float, *, sid: Optional[str] = None, csrf: Optional[str] = None) -> Dict[str, Any]:
    payload = _request_json(base_url, "/action/restartdns", timeout, method="POST", payload={}, sid=sid, csrf=csrf)
    return payload if isinstance(payload, dict) else {}


def _cache(state: Any) -> Dict[str, Any]:
    integration_cache = getattr(state, "integration_cache", None)
    if not isinstance(integration_cache, dict):
        integration_cache = {}
        setattr(state, "integration_cache", integration_cache)
    cached = integration_cache.get("pihole")
    if not isinstance(cached, dict):
        cached = {
            "sid": "",
            "csrf": "",
            "session_valid_until_ts": 0.0,
            "blocking_enabled": None,
            "blocking_timer": None,
            "queries_today": 0,
            "blocked_today": 0,
            "percent_blocked": 0.0,
            "unique_clients": 0,
            "unique_domains": 0,
            "domains_being_blocked": 0,
            "cached": 0,
            "forwarded": 0,
            "version": "",
            "last_refresh_ts": 0.0,
            "last_success_ts": 0.0,
            "last_warn_ts": 0.0,
            "last_error": "",
            "last_error_ts": 0.0,
            "available": None,
        }
        integration_cache["pihole"] = cached
    return cached


def _clear_auth(cache: Dict[str, Any]) -> None:
    cache["sid"] = ""
    cache["csrf"] = ""
    cache["session_valid_until_ts"] = 0.0


def _poll_timeout(ctx: PollContext) -> float:
    try:
        raw = float(getattr(ctx.args, "timeout", 2.0) or 2.0)
    except Exception:
        raw = 2.0
    return max(0.25, min(raw, PIHOLE_POLL_TIMEOUT_CAP_SECONDS))


def _ensure_auth(cache: Dict[str, Any], base_url: str, app_password: str, timeout: float, now_ts: float) -> tuple[str, str]:
    sid = str(cache.get("sid") or "").strip()
    csrf = str(cache.get("csrf") or "").strip()
    valid_until = float(cache.get("session_valid_until_ts") or 0.0)
    if sid and now_ts < max(0.0, valid_until - 60.0):
        return sid, csrf
    auth = authenticate(base_url, app_password, timeout)
    sid = str(auth.get("sid") or "").strip()
    csrf = str(auth.get("csrf") or "").strip()
    validity = max(60.0, float(_safe_int(auth.get("validity"), 0) or 0.0))
    cache["sid"] = sid
    cache["csrf"] = csrf
    cache["session_valid_until_ts"] = now_ts + validity
    return sid, csrf


def _blocking_text(value: Optional[bool]) -> str:
    if value is True:
        return "Enabled"
    if value is False:
        return "Disabled"
    return "Unknown"


def _blocking_state_class(value: Optional[bool]) -> str:
    if value is True:
        return "up"
    if value is False:
        return "down"
    return "other"


def detail_payloads(last_metrics: Dict[str, Any], homeassistant_mode: bool) -> Dict[str, Dict[str, Any]]:
    del homeassistant_mode
    enabled = _safe_int(last_metrics.get("PIHOLEEN"), 0)
    api_ok = _safe_int(last_metrics.get("PIHOLEAPI"), -1)
    block_bool = _safe_int(last_metrics.get("PIHOLEBLOCKBOOL"), -1)
    block_value: Optional[bool]
    if block_bool == 1:
        block_value = True
    elif block_bool == 0:
        block_value = False
    else:
        block_value = None
    if enabled == 0:
        return {
            "pihole_status": {
                "kind": "status_list",
                "items": [],
                "hint": "Pi-hole polling is disabled.",
            }
        }
    if api_ok == 0:
        hint = "Pi-hole API unavailable. Check URL, app password, and logs."
    else:
        version = _clean_text(last_metrics.get("PIHOLEVER"), "")
        block_text = _clean_text(last_metrics.get("PIHOLEBLOCK"), _blocking_text(block_value))
        hint = f"{version} • blocking {block_text.lower()}" if version else f"Blocking {block_text.lower()}"
    items = [
        {"name": "Blocking", "state_class": _blocking_state_class(block_value), "state_text": _clean_text(last_metrics.get("PIHOLEBLOCK"), _blocking_text(block_value))},
        {"name": "Blocked %", "state_class": "other", "state_text": f"{_safe_float(last_metrics.get('PIHOLEPCT'), 0.0):.1f}%"},
        {"name": "Queries Today", "state_class": "other", "state_text": str(max(0, _safe_int(last_metrics.get("PIHOLEQUERIES"), 0)))},
        {"name": "Blocked Today", "state_class": "other", "state_text": str(max(0, _safe_int(last_metrics.get("PIHOLEBLOCKED"), 0)))},
        {"name": "Active Clients", "state_class": "other", "state_text": str(max(0, _safe_int(last_metrics.get("PIHOLECLIENTS"), 0)))},
        {"name": "Domains on Gravity", "state_class": "other", "state_text": str(max(0, _safe_int(last_metrics.get("PIHOLEDOMAINS"), 0)))},
        {"name": "Cached / Forwarded", "state_class": "other", "state_text": f"{max(0, _safe_int(last_metrics.get('PIHOLECACHED'), 0))} / {max(0, _safe_int(last_metrics.get('PIHOLEFWD'), 0))}"},
    ]
    version = _clean_text(last_metrics.get("PIHOLEVER"), "")
    if version:
        items.append({"name": "Version", "state_class": "other", "state_text": version})
    return {
        "pihole_status": {
            "kind": "status_list",
            "items": items,
            "hint": hint,
        }
    }


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("pihole_polling_enabled"), False)
    interval = clean.clean_float(cfg.get("pihole_interval"), 30.0)
    if interval < 0.0:
        errors.append("pihole_interval must be >= 0")
    url = _normalize_base_url(cfg.get("pihole_url"))
    if enabled and interval > 0.0 and not url:
        errors.append("pihole_url is required when Pi-hole polling is enabled")
    if enabled and interval > 0.0 and not clean.clean_str(cfg.get("pihole_app_password"), ""):
        errors.append("pihole_app_password is required when Pi-hole polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    profile = normalize_poll_profile(cfg.get("poll_profile"))
    argv = [
        "--pihole-url",
        _normalize_base_url(clean.clean_str(cfg.get("pihole_url"), "")),
        "--pihole-app-password",
        clean.clean_str(cfg.get("pihole_app_password"), ""),
        "--pihole-interval",
        str(
            resolve_profile_interval(
                clean.clean_float(cfg.get("pihole_interval"), 30.0),
                default_interval=30.0,
                profile=profile,
                bucket=POLL_BUCKET_SLOW,
                floor=5.0,
            )
        ),
    ]
    if not clean.clean_bool(cfg.get("pihole_polling_enabled"), False):
        argv.append("--disable-pihole-polling")
    return argv


def poll(ctx: PollContext) -> Dict[str, Any]:
    cache = _cache(ctx.state)
    enabled = not bool(getattr(ctx.args, "disable_pihole_polling", False))
    profile = normalize_poll_profile(getattr(ctx.args, "poll_profile", "standard"))
    interval = max(
        0.0,
        float(
            resolve_profile_interval(
                getattr(ctx.args, "pihole_interval", 30.0),
                default_interval=30.0,
                profile=profile,
                bucket=POLL_BUCKET_SLOW,
                floor=5.0,
            )
            or 0.0
        ),
    )
    active_interval = profile_scaled_interval(
        PIHOLE_ACTIVE_POLL_INTERVAL_SECONDS,
        profile=profile,
        bucket=POLL_BUCKET_FAST,
        floor=0.5,
    )
    base_url = _normalize_base_url(getattr(ctx.args, "pihole_url", ""))
    app_password = str(getattr(ctx.args, "pihole_app_password", "") or "").strip()
    integration_enabled = enabled and bool(base_url) and bool(app_password) and interval > 0.0

    if integration_enabled and poll_due_for_view(
        cache,
        ctx,
        base_interval=interval,
        active_pages=("PIHOLE", "PIHOLE_CTRL_1", "PIHOLE_CTRL_2"),
        active_interval=active_interval,
        sleep_throttle_multiplier=DISPLAY_SLEEP_POLL_MULTIPLIER,
    ):
        try:
            timeout = _poll_timeout(ctx)
            sid, csrf = _ensure_auth(cache, base_url, app_password, timeout, ctx.now)
            try:
                summary = get_summary_bundle(base_url, timeout, sid=sid, csrf=csrf)
            except Exception:
                _clear_auth(cache)
                sid, csrf = _ensure_auth(cache, base_url, app_password, timeout, ctx.now)
                summary = get_summary_bundle(base_url, timeout, sid=sid, csrf=csrf)
            cache["blocking_enabled"] = summary.get("blocking_enabled")
            cache["blocking_timer"] = summary.get("blocking_timer")
            cache["queries_today"] = max(0, _safe_int(summary.get("queries_today"), 0))
            cache["blocked_today"] = max(0, _safe_int(summary.get("blocked_today"), 0))
            cache["percent_blocked"] = max(0.0, _safe_float(summary.get("percent_blocked"), 0.0))
            cache["unique_clients"] = max(0, _safe_int(summary.get("unique_clients"), 0))
            cache["unique_domains"] = max(0, _safe_int(summary.get("unique_domains"), 0))
            cache["domains_being_blocked"] = max(0, _safe_int(summary.get("domains_being_blocked"), 0))
            cache["cached"] = max(0, _safe_int(summary.get("cached"), 0))
            cache["forwarded"] = max(0, _safe_int(summary.get("forwarded"), 0))
            cache["version"] = _clean_text(summary.get("version"), "")
            cache["available"] = True
            record_poll_success(cache, ctx.now)
        except Exception as exc:
            cache["available"] = False
            record_poll_failure(cache, ctx.now, _clean_text(str(exc), "Pi-hole API error"))
            last_warn_ts = float(cache.get("last_warn_ts") or 0.0)
            if (ctx.now - last_warn_ts) >= PIHOLE_WARN_INTERVAL_SECONDS:
                logging.warning("Pi-hole API unavailable; continuing without DNS summary (%s)", exc)
                cache["last_warn_ts"] = ctx.now
        cache["last_refresh_ts"] = ctx.now

    if not integration_enabled:
        cache["available"] = None

    last_refresh_ts = float(cache.get("last_refresh_ts") or 0.0)
    last_success_ts = float(cache.get("last_success_ts") or 0.0)
    last_error_ts = float(cache.get("last_error_ts") or 0.0)
    last_error = _clean_text(cache.get("last_error"), "")
    blocking_enabled = cache.get("blocking_enabled")
    return {
        "enabled": integration_enabled,
        "blocking_enabled": blocking_enabled,
        "blocking_text": _blocking_text(blocking_enabled),
        "blocking_timer": cache.get("blocking_timer"),
        "control_ok": cache.get("control_ok"),
        "control_action": _clean_text(cache.get("control_action"), ""),
        "control_text": _clean_text(cache.get("control_text"), ""),
        "control_last_ts": float(cache.get("control_last_ts") or 0.0) or None,
        "queries_today": max(0, _safe_int(cache.get("queries_today"), 0)),
        "blocked_today": max(0, _safe_int(cache.get("blocked_today"), 0)),
        "percent_blocked": max(0.0, _safe_float(cache.get("percent_blocked"), 0.0)),
        "unique_clients": max(0, _safe_int(cache.get("unique_clients"), 0)),
        "unique_domains": max(0, _safe_int(cache.get("unique_domains"), 0)),
        "domains_being_blocked": max(0, _safe_int(cache.get("domains_being_blocked"), 0)),
        "cached": max(0, _safe_int(cache.get("cached"), 0)),
        "forwarded": max(0, _safe_int(cache.get("forwarded"), 0)),
        "version": _clean_text(cache.get("version"), ""),
        "health": {
            "integration_id": "pihole",
            "enabled": integration_enabled,
            "available": cache.get("available"),
            "source": "pihole_api",
            "last_refresh_ts": last_refresh_ts or None,
            "last_success_ts": last_success_ts or None,
            "last_error": last_error or None,
            "last_error_ts": last_error_ts or None,
            "commands": [spec.command_id for spec in PIHOLE_COMMANDS],
        },
    }


def handle_command(cmd: str, ctx: CommandContext) -> bool:
    cmd_s = str(cmd or "").strip()
    cmd_l = cmd_s.lower()
    if not cmd_l.startswith("pihole_"):
        return False
    base_url = _normalize_base_url(getattr(ctx.args, "pihole_url", ""))
    app_password = str(getattr(ctx.args, "pihole_app_password", "") or "").strip()
    if not base_url or not app_password:
        logging.warning("ignoring Pi-hole command because pihole_url or pihole_app_password is not configured")
        return True
    cache = _cache(ctx.state)
    try:
        now_ts = time.time()
        timeout = max(0.25, min(float(ctx.timeout or 2.0), PIHOLE_POLL_TIMEOUT_CAP_SECONDS))
        sid, csrf = _ensure_auth(cache, base_url, app_password, timeout, now_ts)
        action_label = ""
        control_text = ""
        if cmd_l == "pihole_block_on":
            result = set_blocking(base_url, timeout, enabled=True, sid=sid, csrf=csrf)
            cache["blocking_enabled"] = result.get("blocking_enabled")
            cache["blocking_timer"] = result.get("blocking_timer")
            logging.info("Pi-hole blocking enable requested")
            action_label = "block_on"
            control_text = "Blocking enabled"
        elif cmd_l == "pihole_block_off":
            result = set_blocking(base_url, timeout, enabled=False, sid=sid, csrf=csrf)
            cache["blocking_enabled"] = result.get("blocking_enabled")
            cache["blocking_timer"] = result.get("blocking_timer")
            logging.info("Pi-hole blocking disable requested")
            action_label = "block_off"
            control_text = "Blocking disabled"
        elif cmd_l == "pihole_restart_dns":
            restart_dns(base_url, timeout, sid=sid, csrf=csrf)
            logging.info("Pi-hole DNS restart requested")
            action_label = "restart_dns"
            control_text = "DNS restart requested"
        else:
            return False
        cache["available"] = True
        cache["last_success_ts"] = now_ts
        cache["last_error"] = ""
        cache["last_error_ts"] = 0.0
        cache["control_ok"] = True
        cache["control_action"] = action_label
        cache["control_text"] = control_text
        cache["control_last_ts"] = now_ts
    except Exception as exc:
        cache["available"] = False
        cache["last_error"] = _clean_text(str(exc), "Pi-hole command failed")[:200]
        cache["last_error_ts"] = time.time()
        cache["control_ok"] = False
        cache["control_action"] = cmd_l.removeprefix("pihole_")
        cache["control_text"] = _clean_text(str(exc), "Pi-hole command failed")[:200]
        cache["control_last_ts"] = cache["last_error_ts"]
        logging.warning("Pi-hole command failed for %s (%s)", cmd_s, exc)
    return True


PIHOLE_INTEGRATION = IntegrationSpec(
    integration_id="pihole",
    title="Pi-hole",
    section_key="pihole",
    icon_class="mdi-shield-outline",
    sort_order=5,
    action_group_title="Pi-hole Controls",
    config_fields=PIHOLE_CONFIG_FIELDS,
    commands=PIHOLE_COMMANDS,
    dashboard_groups=PIHOLE_DASHBOARD_GROUPS,
    dashboard_details=PIHOLE_DASHBOARD_DETAILS,
    preview_cards=PIHOLE_PREVIEW_CARDS,
    preview_pages=PIHOLE_PREVIEW_PAGES,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    handle_command=handle_command,
    detail_payloads=detail_payloads,
)
