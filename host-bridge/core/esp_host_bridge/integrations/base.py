from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional

from ..telemetry.hostinfo import HostDescription, current_host

POLL_FAILURE_BACKOFF_MAX_MULTIPLIER = 6.0
DISPLAY_SLEEP_POLL_MULTIPLIER = 3.0


@dataclass(frozen=True)
class CleanerSet:
    clean_str: Callable[[Any, str], str]
    clean_int: Callable[[Any, int], int]
    clean_float: Callable[[Any, float], float]
    clean_bool: Callable[[Any, bool], bool]


@dataclass(frozen=True)
class ConfigFieldSpec:
    name: str
    kind: str
    default: Any
    checkbox: bool = False
    secret: bool = False
    cli_flag: Optional[str] = None
    label: str = ""
    hint: str = ""
    section_key: str = ""
    input_step: Optional[str] = None
    homeassistant_label: Optional[str] = None
    homeassistant_hint: Optional[str] = None
    homeassistant_value: Optional[str] = None
    readonly_when_homeassistant: bool = False
    input_id: Optional[str] = None
    chip_id: Optional[str] = None


@dataclass(frozen=True)
class SetupActionSpec:
    button_id: str
    label: str


@dataclass(frozen=True)
class SetupChoiceSpec:
    label: str
    section_key: str
    select_id: str
    placeholder: str
    refresh_button_id: str
    refresh_button_label: str
    result_id: str
    buttons: tuple[SetupActionSpec, ...] = ()
    hint: str = ""
    homeassistant_hidden: bool = False


@dataclass
class PollContext:
    args: Any
    state: Any
    now: float
    host: HostDescription = field(default_factory=current_host)


@dataclass
class CommandOutcome:
    """What a display command did, in a few plain words; a version 2 display shows it (HB1 T=ACK)."""

    ok: bool
    message: str


@dataclass
class CommandContext:
    args: Any
    state: Any
    timeout: float
    host: HostDescription = field(default_factory=current_host)
    supervisor_request_json: Optional[Callable[..., Any]] = None
    # Set by the handler through report(); a handler that reports nothing leaves the caller to say "Done".
    outcome: Optional[CommandOutcome] = None

    def report(self, ok: bool, message: str) -> None:
        self.outcome = CommandOutcome(bool(ok), str(message or "").strip())


@dataclass(frozen=True)
class CommandSpec:
    command_id: str
    owner_id: str
    patterns: tuple[str, ...]
    match_kind: str = "exact"
    label: str = ""
    destructive: bool = False
    confirmation_text: str = ""
    homeassistant_enabled: bool = True
    optimistic_patch: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class DashboardCardSpec:
    card_id: str
    label: str
    render_kind: str
    metric_key: Optional[str] = None
    secondary_metric_key: Optional[str] = None
    tertiary_metric_key: Optional[str] = None
    subtext: str = ""
    homeassistant_label: Optional[str] = None
    homeassistant_subtext: Optional[str] = None
    severity_kind: str = ""
    spark_keys: tuple[str, ...] = ()
    spark_color: str = ""


@dataclass(frozen=True)
class DashboardGroupSpec:
    group_id: str
    title: str
    icon_class: str
    span_class: str = "span6"
    homeassistant_title: Optional[str] = None
    cards: tuple[DashboardCardSpec, ...] = ()


@dataclass(frozen=True)
class DashboardDetailSpec:
    detail_id: str
    title: str
    render_kind: str
    waiting_text: str
    show_all_text: str
    icon_class: str = ""
    homeassistant_title: Optional[str] = None
    homeassistant_icon_class: Optional[str] = None
    homeassistant_waiting_text: Optional[str] = None
    homeassistant_show_all_text: Optional[str] = None
    span_class: str = "span6"


@dataclass(frozen=True)
class IntegrationSpec:
    integration_id: str
    title: str = ""
    homeassistant_title: Optional[str] = None
    homeassistant_only: bool = False
    section_key: str = ""
    icon_class: str = ""
    sort_order: int = 100
    action_group_title: Optional[str] = None
    homeassistant_action_group_title: Optional[str] = None
    config_fields: tuple[ConfigFieldSpec, ...] = ()
    setup_choices: tuple[SetupChoiceSpec, ...] = ()
    commands: tuple[CommandSpec, ...] = ()
    dashboard_groups: tuple[DashboardGroupSpec, ...] = ()
    dashboard_details: tuple[DashboardDetailSpec, ...] = ()
    validate_cfg: Optional[Callable[[Dict[str, Any], CleanerSet], list[str]]] = None
    cfg_to_agent_args: Optional[Callable[[Dict[str, Any], CleanerSet], list[str]]] = None
    poll: Optional[Callable[[PollContext], Dict[str, Any]]] = None
    handle_command: Optional[Callable[[str, CommandContext], bool]] = None
    detail_payloads: Optional[Callable[[Dict[str, Any], bool], Dict[str, Dict[str, Any]]]] = None


def effective_poll_interval(
    cache: Dict[str, Any],
    *,
    base_interval: float,
    active: bool = False,
    active_interval: Optional[float] = None,
    sleeping: bool = False,
    sleep_throttle_multiplier: Optional[float] = None,
    failure_backoff: bool = True,
    max_backoff_multiplier: float = POLL_FAILURE_BACKOFF_MAX_MULTIPLIER,
) -> float:
    try:
        interval = max(0.0, float(base_interval or 0.0))
    except Exception:
        interval = 0.0
    if interval <= 0.0:
        return 0.0
    if active and active_interval is not None:
        try:
            fast_interval = max(0.0, float(active_interval or 0.0))
        except Exception:
            fast_interval = 0.0
        if fast_interval > 0.0:
            interval = min(interval, fast_interval)
    if sleeping and sleep_throttle_multiplier is not None:
        try:
            sleep_multiplier = max(1.0, float(sleep_throttle_multiplier or 1.0))
        except Exception:
            sleep_multiplier = 1.0
        interval *= sleep_multiplier
    if not failure_backoff:
        return interval
    try:
        failures = max(0, int(cache.get("consecutive_failures") or 0))
    except Exception:
        failures = 0
    if failures <= 0:
        return interval
    return min(interval * (2**failures), interval * max(1.0, float(max_backoff_multiplier or 1.0)))


def current_view_name(state: Any) -> str:
    return str(getattr(state, "hb1_active_page", "") or "").strip().upper()


def view_matches(state: Any, *pages: str) -> bool:
    active = current_view_name(state)
    if not active:
        return False
    for page in pages:
        if active == str(page or "").strip().upper():
            return True
    return False


def poll_due_for_view(
    cache: Dict[str, Any],
    ctx: PollContext,
    *,
    base_interval: float,
    active_pages: Iterable[str] = (),
    active_interval: Optional[float] = None,
    sleep_throttle_multiplier: Optional[float] = None,
    failure_backoff: bool = True,
    max_backoff_multiplier: float = POLL_FAILURE_BACKOFF_MAX_MULTIPLIER,
) -> bool:
    return poll_due(
        cache,
        ctx.now,
        base_interval=base_interval,
        active=view_matches(ctx.state, *tuple(active_pages)),
        active_interval=active_interval,
        sleeping=bool(getattr(ctx.state, "display_sleeping", False)),
        sleep_throttle_multiplier=sleep_throttle_multiplier,
        failure_backoff=failure_backoff,
        max_backoff_multiplier=max_backoff_multiplier,
    )


def poll_due(
    cache: Dict[str, Any],
    now: float,
    *,
    base_interval: float,
    active: bool = False,
    active_interval: Optional[float] = None,
    sleeping: bool = False,
    sleep_throttle_multiplier: Optional[float] = None,
    failure_backoff: bool = True,
    max_backoff_multiplier: float = POLL_FAILURE_BACKOFF_MAX_MULTIPLIER,
) -> bool:
    interval = effective_poll_interval(
        cache,
        base_interval=base_interval,
        active=active,
        active_interval=active_interval,
        sleeping=sleeping,
        sleep_throttle_multiplier=sleep_throttle_multiplier,
        failure_backoff=failure_backoff,
        max_backoff_multiplier=max_backoff_multiplier,
    )
    cache["effective_interval"] = interval
    if interval <= 0.0:
        return False
    try:
        last_refresh_ts = float(cache.get("last_refresh_ts") or 0.0)
    except Exception:
        last_refresh_ts = 0.0
    return last_refresh_ts <= 0.0 or (float(now) - last_refresh_ts) >= interval


def record_poll_success(cache: Dict[str, Any], now: float) -> None:
    cache["last_success_ts"] = float(now)
    cache["last_error"] = ""
    cache["last_error_ts"] = 0.0
    cache["consecutive_failures"] = 0


def record_poll_failure(cache: Dict[str, Any], now: float, error: Any) -> None:
    cache["last_error"] = str(error).strip()[:200]
    cache["last_error_ts"] = float(now)
    try:
        failures = max(0, int(cache.get("consecutive_failures") or 0))
    except Exception:
        failures = 0
    cache["consecutive_failures"] = failures + 1
