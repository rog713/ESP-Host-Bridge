from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict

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
    normalize_poll_profile,
    profile_scaled_interval,
    resolve_profile_interval,
)

SAB_WARN_INTERVAL_SECONDS = 30.0
SAB_ACTIVE_POLL_INTERVAL_SECONDS = 4.0
SAB_DEFAULT_COUNTS = {"queue": 0, "history": 0, "warnings": 0}
SAB_POLL_TIMEOUT_CAP_SECONDS = 0.75

SABNZBD_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "sab_polling_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable SABnzbd Polling",
        hint="Poll SABnzbd queue and history through its HTTP API.",
        section_key="sabnzbd",
    ),
    ConfigFieldSpec(
        "sab_url",
        "str",
        "",
        cli_flag="--sab-url",
        label="SABnzbd URL",
        hint="Base SABnzbd URL, for example <code>http://192.168.1.50:8080/sabnzbd</code>.",
        section_key="sabnzbd",
    ),
    ConfigFieldSpec(
        "sab_api_key",
        "str",
        "",
        secret=True,
        cli_flag="--sab-api-key",
        label="SABnzbd API Key",
        hint="Use the full API key from <code>Config → General</code>, not the NZB key.",
        section_key="sabnzbd",
    ),
    ConfigFieldSpec(
        "sab_interval",
        "float",
        10.0,
        cli_flag="--sab-interval",
        label="SABnzbd Poll Interval (s)",
        hint="How often SABnzbd queue and history data are refreshed.",
        section_key="sabnzbd",
        input_step="0.1",
    ),
    ConfigFieldSpec(
        "sab_history_limit",
        "int",
        5,
        cli_flag="--sab-history-limit",
        label="Recent History Rows",
        hint="How many recent history entries to retain for the dashboard and preview.",
        section_key="sabnzbd",
        input_step="1",
    ),
)

SABNZBD_COMMANDS = (
    CommandSpec(
        command_id="sab_pause_queue",
        owner_id="sabnzbd",
        patterns=("sab_pause",),
        match_kind="exact",
        label="Pause SABnzbd Queue",
    ),
    CommandSpec(
        command_id="sab_resume_queue",
        owner_id="sabnzbd",
        patterns=("sab_resume",),
        match_kind="exact",
        label="Resume SABnzbd Queue",
    ),
    CommandSpec(
        command_id="sab_pause_job",
        owner_id="sabnzbd",
        patterns=("sab_pause:",),
        match_kind="prefix",
        label="Pause SABnzbd Job",
    ),
    CommandSpec(
        command_id="sab_resume_job",
        owner_id="sabnzbd",
        patterns=("sab_resume:",),
        match_kind="prefix",
        label="Resume SABnzbd Job",
    ),
    CommandSpec(
        command_id="sab_delete_job",
        owner_id="sabnzbd",
        patterns=("sab_delete:",),
        match_kind="prefix",
        label="Delete SABnzbd Job",
        destructive=True,
        confirmation_text="Delete the selected SABnzbd job",
    ),
)

SABNZBD_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="sabnzbd_summary",
        title="SABnzbd",
        icon_class="mdi-download-network-outline",
        cards=(
            DashboardCardSpec(
                card_id="SabState",
                label="Queue State",
                render_kind="text_metric",
                metric_key="SABSTATUS",
                subtext="Current queue status",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="SabJobs",
                label="Queue / Recent",
                render_kind="pair_round",
                metric_key="SABQCOUNT",
                secondary_metric_key="SABHCOUNT",
                subtext="Queue / Recent history",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="SabWarnings",
                label="Warnings",
                render_kind="integer",
                metric_key="SABWARN",
                subtext="Active SAB warnings",
                severity_kind="always_ok",
            ),
        ),
    ),
)

SABNZBD_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="sab_overview",
        title="SABnzbd",
        render_kind="sab_combined",
        waiting_text="Waiting for SABnzbd queue and history...",
        show_all_text="Show all",
        span_class="span6",
    ),
)

SABNZBD_PREVIEW_CARDS = (
    PreviewCardSpec(
        card_id="SABNZBD",
        label="SABnzbd",
        icon_class="mdi-download-network-outline",
        render_kind="text_metric",
        metric_key="SABSTATUS",
        subtext="Queue status",
    ),
)

SABNZBD_PREVIEW_PAGES = (
    PreviewPageSpec(
        page_id="sabnzbd",
        dom_id="espPageSabnzbd",
        preview_order=1,
        render_kind="sabnzbd",
        title="SABNZBD",
        footer="SABnzbd",
        render_data={
            "status_id": "espSabStatusVal",
            "speed_id": "espSabSpeedVal",
            "queue_rows_id": "espSabQueueRows",
            "queue_empty_id": "espSabQueueEmpty",
            "history_rows_id": "espSabHistoryRows",
            "history_empty_id": "espSabHistoryEmpty",
        },
        tab_label="SABnzbd",
        tab_icon_class="mdi-download-network-outline",
        indicator_count=1,
        indicator_index=1,
        nav_down="home_2",
        home_button_parent_page="home_2",
        home_button_position="tl",
        home_button_title="SABnzbd",
        home_button_icon_class="mdi-download",
        empty_title="Queue Empty",
        empty_subtitle="No SABnzbd jobs in the latest payload",
    ),
)


def _clean_token(value: Any, fallback: str = "") -> str:
    text = str(value or fallback).strip()
    if not text:
        text = fallback
    return text.replace(",", "_").replace(";", "_").replace("|", "_")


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


def _normalize_base_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    text = text.rstrip("/")
    if text.endswith("/api"):
        text = text[:-4].rstrip("/")
    return text


def _queue_state(raw: Any, paused: bool = False) -> tuple[str, str]:
    text = str(raw or "").strip()
    low = text.lower()
    if paused or "paused" in low:
        return "paused", "Paused"
    if "download" in low or "fetch" in low:
        return "running", text or "Downloading"
    if "queue" in low:
        return "other", text or "Queued"
    if "idle" in low:
        return "other", "Idle"
    return "other", text or "Unknown"


def _history_state(raw: Any) -> tuple[str, str]:
    text = str(raw or "").strip()
    low = text.lower()
    if "complete" in low:
        return "up", text or "Completed"
    if any(token in low for token in ("fail", "repair", "error", "missing")):
        return "down", text or "Failed"
    return "other", text or "Unknown"


def compact_queue_items(rows: list[dict[str, Any]], max_items: int = 10) -> str:
    out: list[str] = []
    for item in rows[:max_items]:
        if not isinstance(item, dict):
            continue
        name = _clean_token(item.get("name"), "job")
        if len(name) > 32:
            name = name[:32]
        state_key = _clean_token(item.get("state_key"), "other")
        state_label = _clean_token(item.get("state_label"), "Unknown")
        out.append(f"{name}|{state_key}|{state_label}")
    return ";".join(out) if out else "-"


def compact_history_items(rows: list[dict[str, Any]], max_items: int = 10) -> str:
    out: list[str] = []
    for item in rows[:max_items]:
        if not isinstance(item, dict):
            continue
        name = _clean_token(item.get("name"), "history")
        if len(name) > 32:
            name = name[:32]
        state_key = _clean_token(item.get("state_key"), "other")
        state_label = _clean_token(item.get("state_label"), "Unknown")
        out.append(f"{name}|{state_key}|{state_label}")
    return ";".join(out) if out else "-"


def _parse_compact_items(value: Any) -> list[dict[str, str]]:
    raw = str(value or "").strip()
    if not raw or raw == "-":
        return []
    items: list[dict[str, str]] = []
    order = {"running": 0, "paused": 1, "up": 1, "other": 2, "down": 3}
    for token in raw.split(";"):
        text = str(token or "").strip()
        if not text:
            continue
        parts = text.split("|")
        name = str(parts[0] if len(parts) > 0 else "").strip()
        state_class = str(parts[1] if len(parts) > 1 else "other").strip().lower() or "other"
        state_text = str(parts[2] if len(parts) > 2 else "Unknown").strip() or "Unknown"
        if not name:
            continue
        items.append({"name": name, "state_class": state_class, "state_text": state_text})
    items.sort(key=lambda row: (order.get(row["state_class"], 9), row["name"].lower()))
    return items


def detail_payloads(last_metrics: Dict[str, Any], homeassistant_mode: bool) -> Dict[str, Dict[str, Any]]:
    del homeassistant_mode
    enabled = _safe_int(last_metrics.get("SABEN"), 0)
    queue_items = _parse_compact_items(last_metrics.get("SABQUEUE"))
    history_items = _parse_compact_items(last_metrics.get("SABHIST"))
    queue_hint = (
        "SABnzbd polling is disabled."
        if enabled == 0
        else ("No SABnzbd jobs in the latest payload" if not queue_items else f"{len(queue_items)} queue item{'s' if len(queue_items) != 1 else ''}")
    )
    history_hint = (
        "SABnzbd polling is disabled."
        if enabled == 0
        else ("No recent SABnzbd history" if not history_items else f"{len(history_items)} recent history item{'s' if len(history_items) != 1 else ''}")
    )
    return {
        "sab_overview": {
            "kind": "sab_combined",
            "queue_items": queue_items,
            "history_items": history_items,
            "queue_hint": queue_hint,
            "history_hint": history_hint,
        },
        "sab_queue": {
            "kind": "status_list",
            "items": queue_items,
            "hint": queue_hint,
        },
        "sab_history": {
            "kind": "status_list",
            "items": history_items,
            "hint": history_hint,
        },
    }


def _cache(state: Any) -> Dict[str, Any]:
    integration_cache = getattr(state, "integration_cache", None)
    if not isinstance(integration_cache, dict):
        integration_cache = {}
        setattr(state, "integration_cache", integration_cache)
    cached = integration_cache.get("sabnzbd")
    if not isinstance(cached, dict):
        cached = {
            "queue_items": [],
            "history_items": [],
            "counts": dict(SAB_DEFAULT_COUNTS),
            "status_text": "Idle",
            "speed_mb_s": 0.0,
            "paused": False,
            "timeleft": "0:00:00",
            "free_space": "",
            "last_refresh_ts": 0.0,
            "last_success_ts": 0.0,
            "last_warn_ts": 0.0,
            "last_error": "",
            "last_error_ts": 0.0,
            "available": None,
        }
        integration_cache["sabnzbd"] = cached
    return cached


def _poll_timeout(ctx: PollContext) -> float:
    try:
        raw = float(getattr(ctx.args, "timeout", 2.0) or 2.0)
    except Exception:
        raw = 2.0
    return max(0.25, min(raw, SAB_POLL_TIMEOUT_CAP_SECONDS))


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("sab_polling_enabled"), False)
    interval = clean.clean_float(cfg.get("sab_interval"), 10.0)
    if interval < 0.0:
        errors.append("sab_interval must be >= 0")
    if clean.clean_int(cfg.get("sab_history_limit"), 5) < 1:
        errors.append("sab_history_limit must be >= 1")
    url = _normalize_base_url(cfg.get("sab_url"))
    if enabled and interval > 0.0 and not url:
        errors.append("sab_url is required when SABnzbd polling is enabled")
    if enabled and interval > 0.0 and not clean.clean_str(cfg.get("sab_api_key"), ""):
        errors.append("sab_api_key is required when SABnzbd polling is enabled")
    if url and not urllib.parse.urlparse(url).scheme:
        errors.append("sab_url must include http:// or https://")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    profile = normalize_poll_profile(cfg.get("poll_profile"))
    argv = [
        "--sab-url",
        _normalize_base_url(clean.clean_str(cfg.get("sab_url"), "")),
        "--sab-api-key",
        clean.clean_str(cfg.get("sab_api_key"), ""),
        "--sab-interval",
        str(
            resolve_profile_interval(
                clean.clean_float(cfg.get("sab_interval"), 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
        ),
        "--sab-history-limit",
        str(clean.clean_int(cfg.get("sab_history_limit"), 5)),
    ]
    if not clean.clean_bool(cfg.get("sab_polling_enabled"), False):
        argv.append("--disable-sab-polling")
    return argv


def _request_json(base_url: str, api_key: str, mode: str, timeout: float, **params: Any) -> Dict[str, Any]:
    query = {"apikey": api_key, "output": "json", "mode": mode}
    for key, value in params.items():
        if value is None:
            continue
        query[key] = str(value)
    url = f"{_normalize_base_url(base_url)}/api?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "esp-host-bridge/sabnzbd",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            body = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise RuntimeError(f"SABnzbd HTTP {exc.code}: {body[:120].decode('utf-8', errors='ignore')}") from exc
    except Exception as exc:
        raise RuntimeError(f"SABnzbd request failed: {exc}") from exc
    try:
        decoded = json.loads(body.decode("utf-8", errors="ignore"))
    except Exception as exc:
        text = body[:160].decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"SABnzbd returned invalid JSON: {text or 'empty response'}") from exc
    if isinstance(decoded, dict) and decoded.get("status") is False and decoded.get("error"):
        raise RuntimeError(str(decoded.get("error")))
    return decoded if isinstance(decoded, dict) else {}


def _normalize_queue_slots(payload: Any) -> tuple[list[dict[str, Any]], dict[str, int], str, float, bool, str, str]:
    queue = payload.get("queue") if isinstance(payload, dict) else {}
    slots = queue.get("slots") if isinstance(queue, dict) else []
    rows: list[dict[str, Any]] = []
    for item in slots if isinstance(slots, list) else []:
        if not isinstance(item, dict):
            continue
        state_key, state_label = _queue_state(item.get("status"), paused=False)
        rows.append(
            {
                "name": str(item.get("filename") or item.get("nzb_name") or item.get("name") or "Queue Item").strip(),
                "nzo_id": str(item.get("nzo_id") or "").strip(),
                "state_key": state_key,
                "state_label": state_label,
            }
        )
    queue_state_key, queue_state_label = _queue_state(queue.get("status"), paused=bool(queue.get("paused")))
    del queue_state_key
    counts = {
        "queue": len(rows),
        "history": 0,
        "warnings": max(0, _safe_int(queue.get("have_warnings"), 0)),
    }
    speed_mb_s = max(0.0, _safe_float(queue.get("kbpersec"), 0.0)) / 1024.0
    paused = bool(queue.get("paused"))
    timeleft = str(queue.get("timeleft") or "0:00:00").strip() or "0:00:00"
    free_space = str(queue.get("diskspace1_norm") or "").strip()
    return rows, counts, queue_state_label, speed_mb_s, paused, timeleft, free_space


def _normalize_history_slots(payload: Any, counts: Dict[str, int]) -> list[dict[str, Any]]:
    history = payload.get("history") if isinstance(payload, dict) else {}
    slots = history.get("slots") if isinstance(history, dict) else []
    rows: list[dict[str, Any]] = []
    for item in slots if isinstance(slots, list) else []:
        if not isinstance(item, dict):
            continue
        state_key, state_label = _history_state(item.get("status"))
        rows.append(
            {
                "name": str(item.get("name") or item.get("nzb_name") or "History Item").strip(),
                "nzo_id": str(item.get("nzo_id") or "").strip(),
                "state_key": state_key,
                "state_label": state_label,
            }
        )
    counts["history"] = len(rows)
    return rows


def poll(ctx: PollContext) -> Dict[str, Any]:
    cache = _cache(ctx.state)
    enabled = not bool(getattr(ctx.args, "disable_sab_polling", False))
    profile = normalize_poll_profile(getattr(ctx.args, "poll_profile", "standard"))
    interval = max(
        0.0,
        float(
            resolve_profile_interval(
                getattr(ctx.args, "sab_interval", 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
            or 0.0
        ),
    )
    active_interval = profile_scaled_interval(
        SAB_ACTIVE_POLL_INTERVAL_SECONDS,
        profile=profile,
        bucket=POLL_BUCKET_FAST,
        floor=0.5,
    )
    base_url = _normalize_base_url(getattr(ctx.args, "sab_url", ""))
    api_key = str(getattr(ctx.args, "sab_api_key", "") or "").strip()
    history_limit = max(1, min(20, _safe_int(getattr(ctx.args, "sab_history_limit", 5), 5)))

    if enabled and base_url and api_key and poll_due_for_view(
        cache,
        ctx,
        base_interval=interval,
        active_pages=("SAB", "SABNZBD"),
        active_interval=active_interval,
        sleep_throttle_multiplier=DISPLAY_SLEEP_POLL_MULTIPLIER,
    ):
        try:
            poll_timeout = _poll_timeout(ctx)
            queue_payload = _request_json(base_url, api_key, "queue", poll_timeout)
            history_payload = _request_json(base_url, api_key, "history", poll_timeout, limit=history_limit)
            queue_items, counts, status_text, speed_mb_s, paused, timeleft, free_space = _normalize_queue_slots(queue_payload)
            history_items = _normalize_history_slots(history_payload, counts)
            cache["queue_items"] = queue_items
            cache["history_items"] = history_items
            cache["counts"] = counts
            cache["status_text"] = status_text
            cache["speed_mb_s"] = speed_mb_s
            cache["paused"] = paused
            cache["timeleft"] = timeleft
            cache["free_space"] = free_space
            cache["available"] = True
            record_poll_success(cache, ctx.now)
        except Exception as exc:
            cache["queue_items"] = []
            cache["history_items"] = []
            cache["counts"] = dict(SAB_DEFAULT_COUNTS)
            cache["status_text"] = "Unavailable"
            cache["speed_mb_s"] = 0.0
            cache["paused"] = False
            cache["timeleft"] = "0:00:00"
            cache["free_space"] = ""
            cache["available"] = False
            record_poll_failure(cache, ctx.now, exc)
            last_warn_ts = float(cache.get("last_warn_ts") or 0.0)
            if (ctx.now - last_warn_ts) >= SAB_WARN_INTERVAL_SECONDS:
                logging.warning("SABnzbd API unavailable; continuing without queue data (%s)", exc)
                cache["last_warn_ts"] = ctx.now
        cache["last_refresh_ts"] = ctx.now

    if not enabled:
        cache["available"] = None

    counts = dict(cache.get("counts") or SAB_DEFAULT_COUNTS) if enabled else dict(SAB_DEFAULT_COUNTS)
    queue_items = list(cache.get("queue_items") or []) if enabled else []
    history_items = list(cache.get("history_items") or []) if enabled else []
    last_refresh_ts = float(cache.get("last_refresh_ts") or 0.0)
    last_success_ts = float(cache.get("last_success_ts") or 0.0)
    last_error_ts = float(cache.get("last_error_ts") or 0.0)
    last_error = str(cache.get("last_error") or "").strip()
    status_text = str(cache.get("status_text") or "Idle").strip() or "Idle"
    speed_mb_s = float(cache.get("speed_mb_s") or 0.0)
    paused = bool(cache.get("paused"))
    timeleft = str(cache.get("timeleft") or "0:00:00").strip() or "0:00:00"
    free_space = str(cache.get("free_space") or "").strip()
    return {
        "enabled": enabled and bool(base_url) and bool(api_key) and interval > 0.0,
        "queue_items": queue_items,
        "history_items": history_items,
        "counts": counts,
        "status_text": status_text,
        "speed_mb_s": speed_mb_s,
        "paused": paused,
        "timeleft": timeleft,
        "free_space": free_space,
        "compact_queue": compact_queue_items(queue_items),
        "compact_history": compact_history_items(history_items),
        "health": {
            "integration_id": "sabnzbd",
            "enabled": enabled and bool(base_url) and bool(api_key) and interval > 0.0,
            "available": cache.get("available"),
            "source": "sabnzbd_api",
            "last_refresh_ts": last_refresh_ts or None,
            "last_success_ts": last_success_ts or None,
            "last_error": last_error or None,
            "last_error_ts": last_error_ts or None,
            "commands": [spec.command_id for spec in SABNZBD_COMMANDS],
        },
    }


def _find_queue_target(base_url: str, api_key: str, timeout: float, target: str) -> str:
    payload = _request_json(base_url, api_key, "queue", timeout)
    queue = payload.get("queue") if isinstance(payload, dict) else {}
    slots = queue.get("slots") if isinstance(queue, dict) else []
    target_l = str(target or "").strip().lower()
    if not target_l:
        return ""
    for item in slots if isinstance(slots, list) else []:
        if not isinstance(item, dict):
            continue
        nzo_id = str(item.get("nzo_id") or "").strip()
        name = str(item.get("filename") or item.get("nzb_name") or item.get("name") or "").strip()
        if nzo_id == target or name == target or name.lower() == target_l or name.lower().startswith(target_l):
            return nzo_id
    return ""


def handle_command(cmd: str, ctx: CommandContext) -> bool:
    cmd_s = str(cmd or "").strip()
    cmd_l = cmd_s.lower()
    base_url = _normalize_base_url(getattr(ctx.args, "sab_url", ""))
    api_key = str(getattr(ctx.args, "sab_api_key", "") or "").strip()
    if not base_url or not api_key:
        if cmd_l.startswith("sab_"):
            logging.warning("ignoring SABnzbd command because sab_url or sab_api_key is not configured")
            return True
        return False

    try:
        if cmd_l == "sab_pause":
            _request_json(base_url, api_key, "pause", ctx.timeout)
            logging.info("SABnzbd queue pause requested")
            return True
        if cmd_l == "sab_resume":
            _request_json(base_url, api_key, "resume", ctx.timeout)
            logging.info("SABnzbd queue resume requested")
            return True
        if cmd_l.startswith("sab_pause:"):
            target = cmd_s.split(":", 1)[1].strip()
            nzo_id = _find_queue_target(base_url, api_key, ctx.timeout, target)
            if not nzo_id:
                logging.warning("SABnzbd queue item not found for pause (%s)", target)
                return True
            _request_json(base_url, api_key, "queue", ctx.timeout, name="pause", value=nzo_id)
            logging.info("SABnzbd job pause requested for %s", target)
            return True
        if cmd_l.startswith("sab_resume:"):
            target = cmd_s.split(":", 1)[1].strip()
            nzo_id = _find_queue_target(base_url, api_key, ctx.timeout, target)
            if not nzo_id:
                logging.warning("SABnzbd queue item not found for resume (%s)", target)
                return True
            _request_json(base_url, api_key, "queue", ctx.timeout, name="resume", value=nzo_id)
            logging.info("SABnzbd job resume requested for %s", target)
            return True
        if cmd_l.startswith("sab_delete:"):
            target = cmd_s.split(":", 1)[1].strip()
            nzo_id = _find_queue_target(base_url, api_key, ctx.timeout, target)
            if not nzo_id:
                logging.warning("SABnzbd queue item not found for delete (%s)", target)
                return True
            _request_json(base_url, api_key, "queue", ctx.timeout, name="delete", value=nzo_id)
            logging.info("SABnzbd job delete requested for %s", target)
            return True
    except Exception as exc:
        logging.warning("SABnzbd command failed (%s)", exc)
        return True
    return False


SABNZBD_INTEGRATION = IntegrationSpec(
    integration_id="sabnzbd",
    title="SABnzbd",
    section_key="sabnzbd",
    icon_class="mdi-download-network-outline",
    sort_order=3,
    action_group_title="SABnzbd Controls",
    config_fields=SABNZBD_CONFIG_FIELDS,
    commands=SABNZBD_COMMANDS,
    dashboard_groups=SABNZBD_DASHBOARD_GROUPS,
    dashboard_details=SABNZBD_DASHBOARD_DETAILS,
    preview_cards=SABNZBD_PREVIEW_CARDS,
    preview_pages=SABNZBD_PREVIEW_PAGES,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    handle_command=handle_command,
    detail_payloads=detail_payloads,
)
