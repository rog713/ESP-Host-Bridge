from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict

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

JELLYFIN_WARN_INTERVAL_SECONDS = 30.0
JELLYFIN_POLL_TIMEOUT_CAP_SECONDS = 0.75
JELLYFIN_ACTIVE_POLL_INTERVAL_SECONDS = 3.0
JELLYFIN_ICON_CLASS = "mdi-jellyfish-outline"

JELLYFIN_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "jellyfin_polling_enabled",
        "bool",
        False,
        checkbox=True,
        label="Enable Jellyfin Polling",
        hint="Poll Jellyfin for the current now-playing session.",
        section_key="jellyfin",
    ),
    ConfigFieldSpec(
        "jellyfin_url",
        "str",
        "",
        cli_flag="--jellyfin-url",
        label="Jellyfin URL",
        hint="Base Jellyfin URL, for example <code>http://192.168.1.50:8096</code>.",
        section_key="jellyfin",
    ),
    ConfigFieldSpec(
        "jellyfin_token",
        "str",
        "",
        secret=True,
        cli_flag="--jellyfin-token",
        label="Jellyfin Token",
        hint="Jellyfin API token used for <code>/Sessions</code> and artwork requests.",
        section_key="jellyfin",
    ),
    ConfigFieldSpec(
        "jellyfin_interval",
        "float",
        10.0,
        cli_flag="--jellyfin-interval",
        label="Jellyfin Poll Interval (s)",
        hint="How often the active Jellyfin sessions are refreshed.",
        section_key="jellyfin",
        input_step="0.1",
    ),
)

JELLYFIN_DASHBOARD_GROUPS = (
    DashboardGroupSpec(
        group_id="jellyfin_summary",
        title="Jellyfin",
        icon_class=JELLYFIN_ICON_CLASS,
        cards=(
            DashboardCardSpec(
                card_id="JellyfinState",
                label="Playback State",
                render_kind="text_metric",
                metric_key="JELLYSTATE",
                subtext="Current session state",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="JellyfinProgress",
                label="Progress",
                render_kind="integer_percent",
                metric_key="JELLYPROG",
                subtext="Current playback position",
                severity_kind="always_ok",
            ),
            DashboardCardSpec(
                card_id="JellyfinSessions",
                label="Active Sessions",
                render_kind="integer",
                metric_key="JELLYCOUNT",
                subtext="Current Jellyfin session count",
                severity_kind="always_ok",
            ),
        ),
    ),
)

JELLYFIN_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="jellyfin_now_playing",
        title="Now Playing",
        render_kind="media_session",
        waiting_text="Waiting for Jellyfin session data...",
        show_all_text="Show current session details",
        span_class="span6",
    ),
)

JELLYFIN_PREVIEW_CARDS = (
    PreviewCardSpec(
        card_id="JELLYFIN",
        label="Jellyfin",
        icon_class=JELLYFIN_ICON_CLASS,
        render_kind="text_metric",
        metric_key="JELLYSTATE",
        subtext="Now playing",
    ),
)

JELLYFIN_PREVIEW_PAGES = (
    PreviewPageSpec(
        page_id="jellyfin",
        dom_id="espPageJellyfin",
        preview_order=2,
        render_kind="jellyfin_now_playing",
        title="JELLYFIN",
        footer="Jellyfin",
        render_data={
            "art_id": "espJellyfinArt",
            "title_id": "espJellyfinTitle",
            "subtitle_id": "espJellyfinSubtitle",
            "status_id": "espJellyfinStatus",
            "time_id": "espJellyfinTime",
            "progress_label_id": "espJellyfinProgressLabel",
            "progress_fill_id": "espJellyfinProgressFill",
            "empty_id": "espJellyfinEmpty",
        },
        tab_label="Jellyfin",
        tab_icon_class=JELLYFIN_ICON_CLASS,
        indicator_count=1,
        indicator_index=1,
        nav_down="home_2",
        home_button_parent_page="home_2",
        home_button_position="bl",
        home_button_title="Jellyfin",
        home_button_icon_class=JELLYFIN_ICON_CLASS,
        empty_title="Nothing Playing",
        empty_subtitle="No active Jellyfin sessions",
        token_missing_title="Token Missing",
        token_missing_subtitle="Configure a Jellyfin token to load sessions",
        api_error_title="Jellyfin API Error",
        api_error_subtitle="Check Jellyfin URL/token and app logs",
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
    for suffix in ("/web/index.html", "/web/index.htm", "/web", "/web/"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urllib.parse.urlunsplit((scheme, netloc, path.rstrip("/"), "", "")).rstrip("/")


def _auth_headers(token: str, *, accept: str) -> Dict[str, str]:
    return {
        "Accept": accept,
        "Authorization": f'MediaBrowser Token="{token}"',
    }


def _cache(state: Any) -> Dict[str, Any]:
    integration_cache = getattr(state, "integration_cache", None)
    if not isinstance(integration_cache, dict):
        integration_cache = {}
        setattr(state, "integration_cache", integration_cache)
    cached = integration_cache.get("jellyfin")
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
        integration_cache["jellyfin"] = cached
    return cached


def _poll_timeout(ctx: PollContext) -> float:
    try:
        raw = float(getattr(ctx.args, "timeout", 2.0) or 2.0)
    except Exception:
        raw = 2.0
    return max(0.25, min(raw, JELLYFIN_POLL_TIMEOUT_CAP_SECONDS))


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    enabled = clean.clean_bool(cfg.get("jellyfin_polling_enabled"), False)
    interval = clean.clean_float(cfg.get("jellyfin_interval"), 10.0)
    if interval < 0.0:
        errors.append("jellyfin_interval must be >= 0")
    url = _normalize_base_url(cfg.get("jellyfin_url"))
    if enabled and interval > 0.0 and not url:
        errors.append("jellyfin_url is required when Jellyfin polling is enabled")
    if enabled and interval > 0.0 and not clean.clean_str(cfg.get("jellyfin_token"), ""):
        errors.append("jellyfin_token is required when Jellyfin polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    profile = normalize_poll_profile(cfg.get("poll_profile"))
    argv = [
        "--jellyfin-url",
        _normalize_base_url(clean.clean_str(cfg.get("jellyfin_url"), "")),
        "--jellyfin-token",
        clean.clean_str(cfg.get("jellyfin_token"), ""),
        "--jellyfin-interval",
        str(
            resolve_profile_interval(
                clean.clean_float(cfg.get("jellyfin_interval"), 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
        ),
    ]
    if not clean.clean_bool(cfg.get("jellyfin_polling_enabled"), False):
        argv.append("--disable-jellyfin-polling")
    return argv


def _request_json(base_url: str, token: str, path: str, timeout: float) -> Any:
    clean_base = _normalize_base_url(base_url)
    clean_path = "/" + str(path or "").lstrip("/")
    url = urllib.parse.urljoin(f"{clean_base}/", clean_path.lstrip("/"))
    req = urllib.request.Request(url, headers=_auth_headers(token, accept="application/json"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            body = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise RuntimeError(f"Jellyfin HTTP {exc.code}: {body[:120].decode('utf-8', errors='ignore')}") from exc
    except Exception as exc:
        raise RuntimeError(f"Jellyfin request failed: {exc}") from exc
    try:
        return json.loads(body.decode("utf-8", errors="ignore") or "null")
    except Exception as exc:
        text = body[:160].decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"Jellyfin returned invalid JSON: {text or 'empty response'}") from exc


def _fmt_ms(ms: Any) -> str:
    total = max(0, int(round(_safe_float(ms, 0.0) / 1000.0)))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:d}:{seconds:02d}"


def _session_state(entry: Dict[str, Any]) -> str:
    play_state = entry.get("PlayState") if isinstance(entry, dict) else {}
    state = str((play_state or {}).get("PlayState") or (play_state or {}).get("playState") or "").strip().lower()
    if state == "playing":
        return "Playing"
    if state == "paused":
        return "Paused"
    if state == "buffering":
        return "Buffering"
    if state == "stopped":
        return "Stopped"
    if bool((play_state or {}).get("IsPaused")):
        return "Paused"
    if isinstance(entry, dict) and isinstance(entry.get("NowPlayingItem"), dict):
        return "Playing"
    return state.title() or "Idle"


def _session_updated_key(entry: Dict[str, Any]) -> int:
    raw = str(entry.get("LastPlaybackCheckIn") or entry.get("LastActivityDate") or "")
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        return int(digits[:14] or 0)
    except Exception:
        return 0


def _session_score(entry: Dict[str, Any]) -> tuple[int, int]:
    state = _session_state(entry).lower()
    if state == "playing":
        order = 0
    elif state == "paused":
        order = 1
    else:
        order = 2
    return (order, -_session_updated_key(entry))


def _build_title(entry: Dict[str, Any]) -> tuple[str, str]:
    item = entry.get("NowPlayingItem") if isinstance(entry, dict) else {}
    media_type = str(item.get("Type") or "Video").strip().lower()
    title = str(item.get("Name") or "").strip()
    series = str(item.get("SeriesName") or "").strip()
    album = str(item.get("Album") or "").strip()
    album_artist = str(item.get("AlbumArtist") or "").strip()
    year = str(item.get("ProductionYear") or "").strip()
    user = str(entry.get("UserName") or "").strip()
    player = str(entry.get("DeviceName") or entry.get("Client") or "").strip()
    parent_index = _safe_int(item.get("ParentIndexNumber"), 0)
    index = _safe_int(item.get("IndexNumber"), 0)

    subtitle_bits: list[str] = []
    if media_type == "episode":
        main = series or title or "Episode"
        if parent_index > 0 and index > 0:
            subtitle_bits.append(f"S{parent_index:02d}E{index:02d}")
        if title and title != main:
            subtitle_bits.append(title)
    elif media_type == "audio":
        main = title or album or album_artist or "Track"
        if album_artist and album_artist != main:
            subtitle_bits.append(album_artist)
        if album and album not in {main, album_artist}:
            subtitle_bits.append(album)
    else:
        main = title or series or album or "Now Playing"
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


def _pick_art(item: Dict[str, Any]) -> tuple[str, str]:
    item_id = str(item.get("Id") or "").strip()
    if not item_id:
        return "", ""
    image_tags = item.get("ImageTags") if isinstance(item.get("ImageTags"), dict) else {}
    backdrop_tags = item.get("BackdropImageTags") if isinstance(item.get("BackdropImageTags"), list) else []
    if image_tags.get("Primary"):
        tag = str(image_tags.get("Primary") or item_id)
        return f"/Items/{item_id}/Images/Primary?tag={urllib.parse.quote(tag)}", tag
    if image_tags.get("Thumb"):
        tag = str(image_tags.get("Thumb") or item_id)
        return f"/Items/{item_id}/Images/Thumb?tag={urllib.parse.quote(tag)}", tag
    if backdrop_tags:
        tag = str(backdrop_tags[0] or item_id)
        return f"/Items/{item_id}/Images/Backdrop/0?tag={urllib.parse.quote(tag)}", tag
    return "", ""


def _normalize_sessions(root: Any) -> dict[str, Any]:
    items = [child for child in list(root) if isinstance(child, dict) and isinstance(child.get("NowPlayingItem"), dict)] if isinstance(root, list) else []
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
    item = current.get("NowPlayingItem") if isinstance(current, dict) else {}
    title, subtitle = _build_title(current)
    state_text = _session_state(current)
    play_state = current.get("PlayState") if isinstance(current, dict) else {}
    duration_ticks = _safe_float(item.get("RunTimeTicks"), 0.0)
    offset_ticks = _safe_float((play_state or {}).get("PositionTicks"), 0.0)
    duration_ms = duration_ticks / 10000.0
    offset_ms = offset_ticks / 10000.0
    progress_pct = 0
    if duration_ms > 0.0:
        progress_pct = _safe_pct((offset_ms / duration_ms) * 100.0)
    time_text = ""
    if duration_ms > 0.0:
        time_text = f"{_fmt_ms(offset_ms)} / {_fmt_ms(duration_ms)}"
    art_path, art_version = _pick_art(item if isinstance(item, dict) else {})
    return {
        "session_count": session_count,
        "state_text": state_text,
        "title": title,
        "subtitle": subtitle,
        "time_text": time_text,
        "progress_pct": progress_pct,
        "art_path": art_path,
        "art_version": art_version or "idle",
    }


def detail_payloads(last_metrics: Dict[str, Any], homeassistant_mode: bool) -> Dict[str, Dict[str, Any]]:
    del homeassistant_mode
    enabled = _safe_int(last_metrics.get("JELLYEN"), 0)
    count = _safe_int(last_metrics.get("JELLYCOUNT"), 0)
    title = str(last_metrics.get("JELLYTITLE") or "").strip()
    subtitle = str(last_metrics.get("JELLYSUB") or "").strip()
    state_text = str(last_metrics.get("JELLYSTATE") or "Idle").strip() or "Idle"
    time_text = str(last_metrics.get("JELLYTIME") or "").strip()
    progress_pct = _safe_pct(last_metrics.get("JELLYPROG"))
    art_version = str(last_metrics.get("JELLYARTVER") or "").strip()
    if enabled == 0:
        hint = "Jellyfin polling is disabled."
    elif count <= 0:
        hint = "No active Jellyfin sessions."
    else:
        hint = f"{count} active Jellyfin session{'s' if count != 1 else ''}."
    return {
        "jellyfin_now_playing": {
            "kind": "media_session",
            "hint": hint,
            "art_source": "jellyfin",
            "enabled": bool(enabled),
            "session_count": count,
            "title": title or "Nothing Playing",
            "subtitle": subtitle,
            "state_text": state_text,
            "time_text": time_text,
            "progress_pct": progress_pct,
            "has_art": bool(str(last_metrics.get("JELLYART") or "").strip()),
            "art_version": art_version or "idle",
        }
    }


def poll(ctx: PollContext) -> Dict[str, Any]:
    cache = _cache(ctx.state)
    enabled = not bool(getattr(ctx.args, "disable_jellyfin_polling", False))
    profile = normalize_poll_profile(getattr(ctx.args, "poll_profile", "standard"))
    interval = max(
        0.0,
        float(
            resolve_profile_interval(
                getattr(ctx.args, "jellyfin_interval", 10.0),
                default_interval=10.0,
                profile=profile,
                bucket=POLL_BUCKET_FAST,
            )
            or 0.0
        ),
    )
    active_interval = profile_scaled_interval(
        JELLYFIN_ACTIVE_POLL_INTERVAL_SECONDS,
        profile=profile,
        bucket=POLL_BUCKET_FAST,
        floor=0.5,
    )
    base_url = _normalize_base_url(getattr(ctx.args, "jellyfin_url", ""))
    token = str(getattr(ctx.args, "jellyfin_token", "") or "").strip()
    integration_enabled = enabled and bool(base_url) and bool(token) and interval > 0.0
    if integration_enabled and poll_due_for_view(
        cache,
        ctx,
        base_interval=interval,
        active_pages=("JELLY", "JELLYFIN"),
        active_interval=active_interval,
        sleep_throttle_multiplier=DISPLAY_SLEEP_POLL_MULTIPLIER,
    ):
        try:
            root = _request_json(base_url, token, "/Sessions", _poll_timeout(ctx))
            snapshot = _normalize_sessions(root)
            cache.update(snapshot)
            cache["available"] = True
            record_poll_success(cache, ctx.now)
        except Exception as exc:
            cache["session_count"] = 0
            cache["state_text"] = "Unavailable"
            cache["title"] = "Jellyfin Unavailable"
            cache["subtitle"] = ""
            cache["time_text"] = ""
            cache["progress_pct"] = 0
            cache["art_path"] = ""
            cache["art_version"] = "error"
            cache["available"] = False
            record_poll_failure(cache, ctx.now, exc)
            last_warn_ts = float(cache.get("last_warn_ts") or 0.0)
            if (ctx.now - last_warn_ts) >= JELLYFIN_WARN_INTERVAL_SECONDS:
                logging.warning("Jellyfin API unavailable; continuing without session data (%s)", exc)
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
            "integration_id": "jellyfin",
            "enabled": integration_enabled,
            "available": cache.get("available"),
            "source": "jellyfin_sessions_api",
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
        raise RuntimeError("Jellyfin art is not configured")
    if clean_path.startswith("http://") or clean_path.startswith("https://"):
        url = clean_path
    else:
        url = urllib.parse.urljoin(f"{clean_base}/", clean_path.lstrip("/"))
    req = urllib.request.Request(url, headers=_auth_headers(token, accept="image/*"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - user-configured host endpoint
            body = resp.read()
            content_type = str(resp.headers.get_content_type() or "image/jpeg")
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise RuntimeError(f"Jellyfin art HTTP {exc.code}: {body[:120].decode('utf-8', errors='ignore')}") from exc
    except Exception as exc:
        raise RuntimeError(f"Jellyfin art request failed: {exc}") from exc
    if not body:
        raise RuntimeError("Jellyfin art response was empty")
    return body, content_type


JELLYFIN_INTEGRATION = IntegrationSpec(
    integration_id="jellyfin",
    title="Jellyfin",
    section_key="jellyfin",
    icon_class=JELLYFIN_ICON_CLASS,
    sort_order=6,
    action_group_title="Jellyfin",
    config_fields=JELLYFIN_CONFIG_FIELDS,
    dashboard_groups=JELLYFIN_DASHBOARD_GROUPS,
    dashboard_details=JELLYFIN_DASHBOARD_DETAILS,
    preview_cards=JELLYFIN_PREVIEW_CARDS,
    preview_pages=JELLYFIN_PREVIEW_PAGES,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    detail_payloads=detail_payloads,
)
