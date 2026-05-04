from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional

from .base import (
    CleanerSet,
    ConfigFieldSpec,
    DashboardCardSpec,
    DashboardDetailSpec,
    DashboardGroupSpec,
    DISPLAY_SLEEP_POLL_MULTIPLIER,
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

PLEX_WARN_INTERVAL_SECONDS = 30.0
PLEX_POLL_TIMEOUT_CAP_SECONDS = 0.75
PLEX_ACTIVE_POLL_INTERVAL_SECONDS = 3.0

PLEX_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "plex_polling_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable Plex Polling",
        hint="Poll Plex Media Server for the current now-playing session.",
        section_key="plex",
    ),
    ConfigFieldSpec(
        "plex_url",
        "str",
        "",
        cli_flag="--plex-url",
        label="Plex URL",
        hint="Base Plex Media Server URL, for example <code>http://192.168.1.50:32400</code>.",
        section_key="plex",
    ),
    ConfigFieldSpec(
        "plex_token",
        "str",
        "",
        secret=True,
        cli_flag="--plex-token",
        label="Plex Token",
        hint="Plex API token used for <code>/status/sessions</code> and artwork requests.",
        section_key="plex",
    ),
    ConfigFieldSpec(
        "plex_interval",
        "float",
        10.0,
        cli_flag="--plex-interval",
        label="Plex Poll Interval (s)",
        hint="How often the active Plex sessions are refreshed.",
        section_key="plex",
        input_step="0.1",
    ),
)

PLEX_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="plex_summary",
        title="Plex",
        icon_class="mdi-play-box-outline",
        cards=(
            DashboardCardSpec(
                card_id="PlexState",
                label="Playback State",
                render_kind="text_metric",
                metric_key="PLEXSTATE",
                subtext="Current session state",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="PlexProgress",
                label="Progress",
                render_kind="integer_percent",
                metric_key="PLEXPROG",
                subtext="Current playback position",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="PlexSessions",
                label="Active Sessions",
                render_kind="integer",
                metric_key="PLEXCOUNT",
                subtext="Current Plex session count",
                severity_kind="always_ok",
            ),
        ),
    ),
)

PLEX_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="plex_now_playing",
        title="Now Playing",
        render_kind="media_session",
        waiting_text="Waiting for Plex session data...",
        show_all_text="Show current session details",
        span_class="span6",
    ),
)

PLEX_PREVIEW_CARDS = (
    PreviewCardSpec(
        card_id="PLEX",
        label="Plex",
        icon_class="mdi-play-box-outline",
        render_kind="text_metric",
        metric_key="PLEXSTATE",
        subtext="Now playing",
    ),
)

PLEX_PREVIEW_PAGES = (
    PreviewPageSpec(
        page_id="plex",
        dom_id="espPagePlex",
        preview_order=1,
        render_kind="plex_now_playing",
        title="PLEX",
        footer="Plex",
        render_data={
            "art_id": "espPlexArt",
            "title_id": "espPlexTitle",
            "subtitle_id": "espPlexSubtitle",
            "status_id": "espPlexStatus",
            "time_id": "espPlexTime",
            "progress_label_id": "espPlexProgressLabel",
            "progress_fill_id": "espPlexProgressFill",
            "empty_id": "espPlexEmpty",
        },
        tab_label="Plex",
        tab_icon_class="mdi-play-box-outline",
        indicator_count=1,
        indicator_index=1,
        nav_down="home_2",
        home_button_parent_page="home_2",
        home_button_position="tr",
        home_button_title="Plex",
        home_button_icon_class="mdi-plex",
        empty_title="Nothing Playing",
        empty_subtitle="No active Plex sessions",
        token_missing_title="Token Missing",
        token_missing_subtitle="Configure a Plex token to load sessions",
        api_error_title="Plex API Error",
        api_error_subtitle="Check Plex URL/token and app logs",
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


def _safe_pct(value: Any) -> int:
    try:
        return max(0, min(100, int(round(float(value)))))
    except Exception:
        return 0


def _normalize_base_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    parsed = urllib.parse.urlsplit(text)
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc or parsed.path
    path = parsed.path if parsed.netloc else ""
    path = path.rstrip("/")
    for suffix in ("/web/index.html", "/web/index.htm", "/web"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urllib.parse.urlunsplit((scheme, netloc, path.rstrip("/"), "", "")).rstrip("/")


def _cache(state: Any) -> Dict[str, Any]:
    integration_cache = getattr(state, "integration_cache", None)
    if not isinstance(integration_cache, dict):
        integration_cache = {}
        setattr(state, "integration_cache", integration_cache)
    cached = integration_cache.get("plex")
    if not isinstance(cached, dict):
        cached = {
            "session_count": 0,
            "state_text": "Idle",
            "title": "",
            "subtitle": "",
            "time_text": "",
            "progress_pct": 0,
            "art_path": "",
            "art_version": "",
            "last_refresh_ts": 0.0,
            "last_success_ts": 0.0,
            "last_warn_ts": 0.0,
            "last_error": "",
            "last_error_ts": 0.0,
            "available": None,
        }
        integration_cache["plex"] = cached
    return cached


def _poll_timeout(ctx: PollContext) -> float:
    try:
        raw = float(getattr(ctx.args, "timeout", 2.0) or 2.0)
    except Exception:
        raw = 2.0
    return max(0.25, min(raw, PLEX_POLL_TIMEOUT_CAP_SECONDS))


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("plex_polling_enabled"), False)
    interval = clean.clean_float(cfg.get("plex_interval"), 10.0)
    if interval < 0.0:
        errors.append("plex_interval must be >= 0")
    url = _normalize_base_url(cfg.get("plex_url"))
    if enabled and interval > 0.0 and not url:
        errors.append("plex_url is required when Plex polling is enabled")
    if enabled and interval > 0.0 and not clean.clean_str(cfg.get("plex_token"), ""):
        errors.append("plex_token is required when Plex polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    profile = normalize_poll_profile(cfg.get("poll_profile"))
    argv = [
        "--plex-url",
        _normalize_base_url(clean.clean_str(cfg.get("plex_url"), "")),
        "--plex-token",
        clean.clean_str(cfg.get("plex_token"), ""),
        "--plex-interval",
        str(
            resolve_profile_interval(
                clean.clean_float(cfg.get("plex_interval"), 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
        ),
    ]
    if not clean.clean_bool(cfg.get("plex_polling_enabled"), False):
        argv.append("--disable-plex-polling")
    return argv


def _request_xml(base_url: str, token: str, path: str, timeout: float) -> ET.Element:
    clean_base = _normalize_base_url(base_url)
    clean_path = "/" + str(path or "").lstrip("/")
    url = urllib.parse.urljoin(f"{clean_base}/", clean_path.lstrip("/"))
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/xml, text/xml;q=0.9, */*;q=0.8",
            "X-Plex-Token": token,
            "X-Plex-Product": "Host Bridge",
            "X-Plex-Client-Identifier": "esp-host-bridge",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            body = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise RuntimeError(f"Plex HTTP {exc.code}: {body[:120].decode('utf-8', errors='ignore')}") from exc
    except Exception as exc:
        raise RuntimeError(f"Plex request failed: {exc}") from exc
    try:
        return ET.fromstring(body)
    except Exception as exc:
        text = body[:160].decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"Plex returned invalid XML: {text or 'empty response'}") from exc


def _fmt_ms(ms: Any) -> str:
    total = max(0, int(round(_safe_float(ms, 0.0) / 1000.0)))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:d}:{seconds:02d}"


def _session_state(entry: ET.Element) -> str:
    player = entry.find("Player")
    state = str((player.get("state") if player is not None else "") or "").strip().lower()
    if state == "playing":
        return "Playing"
    if state == "paused":
        return "Paused"
    if state == "buffering":
        return "Buffering"
    if state == "stopped":
        return "Stopped"
    return state.title() or "Idle"


def _session_score(entry: ET.Element) -> tuple[int, int]:
    state = _session_state(entry).lower()
    if state == "playing":
        order = 0
    elif state == "paused":
        order = 1
    else:
        order = 2
    try:
        updated = int(float(entry.get("updatedAt") or 0))
    except Exception:
        updated = 0
    return (order, -updated)


def _build_title(entry: ET.Element) -> tuple[str, str]:
    media_type = str(entry.get("type") or entry.tag or "video").strip().lower()
    title = str(entry.get("title") or "").strip()
    grandparent = str(entry.get("grandparentTitle") or "").strip()
    parent_title = str(entry.get("parentTitle") or "").strip()
    year = str(entry.get("year") or "").strip()
    user = str((entry.find("User").get("title") if entry.find("User") is not None else "") or "").strip()
    player = str((entry.find("Player").get("title") if entry.find("Player") is not None else "") or "").strip()
    parent_index = _safe_int(entry.get("parentIndex"), 0)
    index = _safe_int(entry.get("index"), 0)

    subtitle_bits: list[str] = []
    if media_type == "episode":
        main = grandparent or title or "Episode"
        if parent_index > 0 and index > 0:
            subtitle_bits.append(f"S{parent_index:02d}E{index:02d}")
        if title and title != main:
            subtitle_bits.append(title)
    elif media_type == "track":
        main = title or grandparent or parent_title or "Track"
        if grandparent and grandparent != main:
            subtitle_bits.append(grandparent)
        if parent_title and parent_title not in {main, grandparent}:
            subtitle_bits.append(parent_title)
    else:
        main = title or grandparent or parent_title or "Now Playing"
        if year:
            subtitle_bits.append(year)

    meta_bits: list[str] = []
    if player:
        meta_bits.append(player)
    if user:
        meta_bits.append(user)
    subtitle = " • ".join([bit for bit in subtitle_bits if bit])
    if meta_bits:
        subtitle = " • ".join([bit for bit in [subtitle, " • ".join(meta_bits)] if bit])
    return main, subtitle


def _pick_art_path(entry: ET.Element) -> str:
    for key in ("thumb", "art", "grandparentThumb", "parentThumb"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value
    return ""


def _normalize_sessions(root: ET.Element) -> dict[str, Any]:
    items = [child for child in list(root) if isinstance(child.tag, str)]
    session_count = len(items)
    if not items:
        return {
            "session_count": 0,
            "state_text": "Idle",
            "title": "Nothing Playing",
            "subtitle": "",
            "time_text": "",
            "progress_pct": 0,
            "art_path": "",
            "art_version": "idle",
        }

    current = sorted(items, key=_session_score)[0]
    title, subtitle = _build_title(current)
    state_text = _session_state(current)
    duration_ms = _safe_float(current.get("duration"), 0.0)
    offset_ms = _safe_float(current.get("viewOffset"), 0.0)
    progress_pct = 0
    if duration_ms > 0.0:
        progress_pct = _safe_pct((offset_ms / duration_ms) * 100.0)
    time_text = ""
    if duration_ms > 0.0:
        time_text = f"{_fmt_ms(offset_ms)} / {_fmt_ms(duration_ms)}"
    art_path = _pick_art_path(current)
    art_version = str(current.get("ratingKey") or current.get("key") or art_path or "idle").strip() or "idle"
    return {
        "session_count": session_count,
        "state_text": state_text,
        "title": title,
        "subtitle": subtitle,
        "time_text": time_text,
        "progress_pct": progress_pct,
        "art_path": art_path,
        "art_version": art_version,
    }


def detail_payloads(last_metrics: Dict[str, Any], homeassistant_mode: bool) -> Dict[str, Dict[str, Any]]:
    del homeassistant_mode
    enabled = _safe_int(last_metrics.get("PLEXEN"), 0)
    count = _safe_int(last_metrics.get("PLEXCOUNT"), 0)
    title = str(last_metrics.get("PLEXTITLE") or "").strip()
    subtitle = str(last_metrics.get("PLEXSUB") or "").strip()
    state_text = str(last_metrics.get("PLEXSTATE") or "Idle").strip() or "Idle"
    time_text = str(last_metrics.get("PLEXTIME") or "").strip()
    progress_pct = _safe_pct(last_metrics.get("PLEXPROG"))
    art_version = str(last_metrics.get("PLEXARTVER") or "").strip()
    if enabled == 0:
        hint = "Plex polling is disabled."
    elif count <= 0:
        hint = "No active Plex sessions."
    else:
        hint = f"{count} active Plex session{'s' if count != 1 else ''}."
    return {
        "plex_now_playing": {
            "kind": "media_session",
            "hint": hint,
            "art_source": "plex",
            "enabled": bool(enabled),
            "session_count": count,
            "title": title or "Nothing Playing",
            "subtitle": subtitle,
            "state_text": state_text,
            "time_text": time_text,
            "progress_pct": progress_pct,
            "has_art": bool(str(last_metrics.get("PLEXART") or "").strip()),
            "art_version": art_version or "idle",
        }
    }


def poll(ctx: PollContext) -> Dict[str, Any]:
    cache = _cache(ctx.state)
    enabled = not bool(getattr(ctx.args, "disable_plex_polling", False))
    profile = normalize_poll_profile(getattr(ctx.args, "poll_profile", "standard"))
    interval = max(
        0.0,
        float(
            resolve_profile_interval(
                getattr(ctx.args, "plex_interval", 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
            or 0.0
        ),
    )
    active_interval = profile_scaled_interval(
        PLEX_ACTIVE_POLL_INTERVAL_SECONDS,
        profile=profile,
        bucket=POLL_BUCKET_FAST,
        floor=0.5,
    )
    base_url = _normalize_base_url(getattr(ctx.args, "plex_url", ""))
    token = str(getattr(ctx.args, "plex_token", "") or "").strip()
    integration_enabled = enabled and bool(base_url) and bool(token) and interval > 0.0
    if integration_enabled and poll_due_for_view(
        cache,
        ctx,
        base_interval=interval,
        active_pages=("PLEX",),
        active_interval=active_interval,
        sleep_throttle_multiplier=DISPLAY_SLEEP_POLL_MULTIPLIER,
    ):
        try:
            root = _request_xml(base_url, token, "/status/sessions", _poll_timeout(ctx))
            snapshot = _normalize_sessions(root)
            cache.update(snapshot)
            cache["available"] = True
            record_poll_success(cache, ctx.now)
        except Exception as exc:
            cache["session_count"] = 0
            cache["state_text"] = "Unavailable"
            cache["title"] = "Plex Unavailable"
            cache["subtitle"] = ""
            cache["time_text"] = ""
            cache["progress_pct"] = 0
            cache["art_path"] = ""
            cache["art_version"] = "error"
            cache["available"] = False
            record_poll_failure(cache, ctx.now, exc)
            last_warn_ts = float(cache.get("last_warn_ts") or 0.0)
            if (ctx.now - last_warn_ts) >= PLEX_WARN_INTERVAL_SECONDS:
                logging.warning("Plex API unavailable; continuing without session data (%s)", exc)
                cache["last_warn_ts"] = ctx.now
        cache["last_refresh_ts"] = ctx.now

    if not integration_enabled:
        cache["available"] = None

    last_refresh_ts = float(cache.get("last_refresh_ts") or 0.0)
    last_success_ts = float(cache.get("last_success_ts") or 0.0)
    last_error_ts = float(cache.get("last_error_ts") or 0.0)
    last_error = str(cache.get("last_error") or "").strip()
    return {
        "enabled": integration_enabled,
        "session_count": _safe_int(cache.get("session_count"), 0) if integration_enabled else 0,
        "state_text": str(cache.get("state_text") or "Idle").strip() or "Idle",
        "title": str(cache.get("title") or "").strip(),
        "subtitle": str(cache.get("subtitle") or "").strip(),
        "time_text": str(cache.get("time_text") or "").strip(),
        "progress_pct": _safe_pct(cache.get("progress_pct")),
        "art_path": str(cache.get("art_path") or "").strip(),
        "art_version": str(cache.get("art_version") or "idle").strip() or "idle",
        "health": {
            "integration_id": "plex",
            "enabled": integration_enabled,
            "available": cache.get("available"),
            "source": "plex_sessions_api",
            "last_refresh_ts": last_refresh_ts or None,
            "last_success_ts": last_success_ts or None,
            "last_error": last_error or None,
            "last_error_ts": last_error_ts or None,
            "commands": [],
        },
    }


def fetch_art(base_url: str, token: str, art_path: str, timeout: float = 5.0) -> tuple[bytes, str]:
    clean_base = _normalize_base_url(base_url)
    clean_path = str(art_path or "").strip()
    if not clean_base or not token or not clean_path:
        raise RuntimeError("Plex art is not configured")
    if clean_path.startswith("http://") or clean_path.startswith("https://"):
        url = clean_path
    else:
        url = urllib.parse.urljoin(f"{clean_base}/", clean_path.lstrip("/"))
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "image/*",
            "X-Plex-Token": token,
            "X-Plex-Product": "Host Bridge",
            "X-Plex-Client-Identifier": "esp-host-bridge",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            body = resp.read()
            content_type = str(resp.headers.get_content_type() or "image/jpeg")
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise RuntimeError(f"Plex art HTTP {exc.code}: {body[:120].decode('utf-8', errors='ignore')}") from exc
    except Exception as exc:
        raise RuntimeError(f"Plex art request failed: {exc}") from exc
    if not body:
        raise RuntimeError("Plex art response was empty")
    return body, content_type


PLEX_INTEGRATION = IntegrationSpec(
    integration_id="plex",
    title="Plex",
    section_key="plex",
    icon_class="mdi-play-box-outline",
    sort_order=4,
    action_group_title="Plex",
    config_fields=PLEX_CONFIG_FIELDS,
    dashboard_groups=PLEX_DASHBOARD_GROUPS,
    dashboard_details=PLEX_DASHBOARD_DETAILS,
    preview_cards=PLEX_PREVIEW_CARDS,
    preview_pages=PLEX_PREVIEW_PAGES,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    detail_payloads=detail_payloads,
)
