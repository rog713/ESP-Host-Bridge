from __future__ import annotations

import json
import logging
import re
import urllib.parse
from typing import Any, Dict, Optional

from ..telemetry.hostinfo import HostDescription
from ..metrics import _run_command_capture, get_home_assistant_addons
from ..telemetry import telemetry_of
from ..telemetry.model import item_running
from ..telemetry.workloads import UnixHTTPConnection
from .base import (
    CleanerSet,
    CommandContext,
    CommandOutcome,
    CommandSpec,
    ConfigFieldSpec,
    DashboardDetailSpec,
    IntegrationSpec,
    PollContext,
    SetupActionSpec,
    SetupChoiceSpec,
)
from .workload_status import workload_status

DOCKER_DEFAULT_COUNTS = {"running": 0, "stopped": 0, "unhealthy": 0}

DOCKER_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "docker_polling_enabled",
        "bool",
        True,
        checkbox=True,
        label="Docker Polling",
        hint="",
        section_key="docker",
        homeassistant_label="Add-on Polling",
        homeassistant_hint="",
    ),
    ConfigFieldSpec(
        "docker_socket",
        "str",
        "/var/run/docker.sock",
        cli_flag="--docker-socket",
        label="Docker Socket",
        hint="",
        section_key="docker",
        input_id="dockerSocketInput",
        homeassistant_label="Add-on Source",
        homeassistant_hint="",
        homeassistant_value="Home Assistant Supervisor API",
        readonly_when_homeassistant=True,
    ),
    ConfigFieldSpec(
        "docker_interval",
        "float",
        5.0,
        cli_flag="--docker-interval",
        label="Poll Interval (s)",
        hint="<code>0</code> disables polling.",
        section_key="docker",
        input_step="0.1",
        homeassistant_label="Poll Interval (s)",
        homeassistant_hint="<code>0</code> disables polling.",
    ),
)

DOCKER_SETUP_CHOICES = (
    SetupChoiceSpec(
        label="Detected Docker Sockets",
        section_key="docker",
        select_id="dockerSocketSelect",
        placeholder="(click Refresh Docker Sockets)",
        refresh_button_id="refreshDockerSocketBtn",
        refresh_button_label="Refresh Docker Sockets",
        result_id="dockerSocketResult",
        buttons=(SetupActionSpec("useDockerSocketBtn", "Use Socket"),),
        hint="",
        homeassistant_hidden=True,
    ),
)

DOCKER_COMMANDS = (
    CommandSpec(
        command_id="docker_start",
        owner_id="docker",
        patterns=("docker_start:",),
        match_kind="prefix",
        label="Start Docker Container",
        optimistic_patch={"state": "up"},
    ),
    CommandSpec(
        command_id="docker_stop",
        owner_id="docker",
        patterns=("docker_stop:",),
        match_kind="prefix",
        label="Stop Docker Container",
        destructive=True,
        confirmation_text="Stop the selected Docker container",
        optimistic_patch={"state": "down"},
    ),
)

DOCKER_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="docker_list",
        title="Containers",
        icon_class="mdi-docker",
        homeassistant_title="Add-ons",
        homeassistant_icon_class="mdi-puzzle-outline",
        render_kind="status_list",
        waiting_text="Waiting for Docker data...",
        homeassistant_waiting_text="Waiting for add-on data...",
        show_all_text="Show all containers",
        homeassistant_show_all_text="Show all add-ons",
    ),
)


def compact_containers(docker_data: list[dict[str, Any]], max_items: int = 10) -> str:
    out: list[str] = []
    for container in docker_data[:max_items]:
        if not isinstance(container, dict):
            continue
        raw_name = container.get("name") or container.get("Names") or "container"
        if isinstance(raw_name, list):
            name = str(raw_name[0] if raw_name else "container")
        else:
            name = str(raw_name)
        name = name.lstrip("/").replace(",", "_").replace(";", "_")
        if len(name) > 24:
            name = name[:24]
        state = "up" if item_running(container) else "down"
        out.append(f"{name}|{state}")
    return ";".join(out)


def parse_compact_containers(value: Any) -> list[dict[str, str]]:
    raw = str(value or "").strip()
    if not raw:
        return []
    items = (
        raw.split(";")
    )
    rows: list[dict[str, str]] = []
    for item in items:
        token = str(item or "").strip()
        if not token:
            continue
        parts = token.split("|")
        name = str(parts[0] or "").strip()
        state = str(parts[1] if len(parts) > 1 else "--").strip().lower() or "--"
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "state_text": state,
                "state_class": "up" if state == "up" else "down",
            }
        )
    rows.sort(key=lambda row: (0 if row["state_class"] == "up" else 1, row["name"].lower()))
    return rows


def detail_payloads(last_metrics: Dict[str, Any], host: HostDescription) -> Dict[str, Dict[str, Any]]:
    ha = host.is_homeassistant
    items = parse_compact_containers(last_metrics.get("DOCKER"))
    token = int(float(last_metrics.get("HATOKEN") or 0)) if ha else 1
    api = int(float(last_metrics.get("HADOCKAPI") or -1)) if ha else 1
    if not items and ha and token == 0:
        hint = "Supervisor token missing in app container"
    elif not items and ha and api == 0:
        hint = "Add-on API unavailable; check logs"
    elif not items:
        hint = "No add-ons in the latest payload" if ha else "No containers in the latest payload"
    else:
        extra = max(0, len(items) - 5)
        if extra:
            hint = (
                f"{len(items)} add-ons detected, showing 5"
                if ha
                else f"{len(items)} containers detected, showing 5"
            )
        elif len(items) == 1:
            hint = (
                "1 add-on detected"
                if ha
                else "1 container detected"
            )
        else:
            hint = (
                f"{len(items)} add-ons detected"
                if ha
                else f"{len(items)} containers detected"
            )
    return {
        "docker_list": {
            "kind": "status_list",
            "items": items,
            "hint": hint,
        }
    }


def _target_token(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", "", text)


def _docker_cli_names(timeout: float) -> list[str]:
    try:
        proc = _run_command_capture(["sudo", "-n", "docker", "ps", "-a", "--format", "{{.Names}}"], timeout)
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return [str(line or "").strip() for line in str(proc.stdout or "").splitlines() if str(line or "").strip()]


# Version 1 displays got names cut to this many characters (contracts/hb1/README.md, WORK).
V1_NAME_CUT = 24


def _resolve_actual_docker_name(target: str, timeout: float) -> str:
    text = str(target or "").strip()
    if not text:
        return ""
    names = _docker_cli_names(timeout)
    if not names:
        return text
    target_l = text.lower()
    target_token = _target_token(text)
    exact = [name for name in names if name.lower() == target_l]
    if len(exact) == 1:
        return exact[0]
    if target_token:
        normalized = [name for name in names if _target_token(name) == target_token]
        if len(normalized) == 1:
            return normalized[0]
    # A beginning only stands for a whole name when it may be a version 1 display's name, cut to 24 characters: a full
    # name that is gone must not act on another container that starts the same ("plex" on "plex-meta-manager").
    if len(text) < V1_NAME_CUT:
        return text
    prefix = [name for name in names if name.lower().startswith(target_l)]
    if len(prefix) == 1:
        return prefix[0]
    if target_token:
        normalized_prefix = [name for name in names if _target_token(name).startswith(target_token)]
        if len(normalized_prefix) == 1:
            return normalized_prefix[0]
    return text


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    interval = clean.clean_float(cfg.get("docker_interval"), 0.0)
    enabled = clean.clean_bool(cfg.get("docker_polling_enabled"), True)
    if interval < 0.0:
        errors.append("docker_interval must be >= 0")
    if enabled and interval > 0.0 and not clean.clean_str(cfg.get("docker_socket"), ""):
        errors.append("docker_socket is required when docker polling is enabled")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    argv = [
        "--docker-interval",
        str(max(0.0, clean.clean_float(cfg.get("docker_interval"), 5.0))),
    ]
    argv += [
        "--docker-socket",
        clean.clean_str(cfg.get("docker_socket"), "/var/run/docker.sock"),
    ]
    if not clean.clean_bool(cfg.get("docker_polling_enabled"), True):
        argv.append("--disable-docker-polling")
    return argv


def poll(ctx: PollContext) -> Dict[str, Any]:
    """Containers from the telemetry store (Unraid's API while it answers, else the Docker socket or the
    Supervisor's add-ons); does no I/O itself."""
    enabled = not bool(getattr(ctx.args, "disable_docker_polling", False))
    status = workload_status(
        telemetry_of(ctx.state),
        key="containers",
        unraid_key="containers",
        enabled=enabled,
        host=ctx.host,
        counts_of="containers",
    )
    items = status["items"]
    status["compact"] = compact_containers(items)
    status["health"].update(
        {
            "integration_id": "docker",
            "commands": [spec.command_id for spec in DOCKER_COMMANDS],
        }
    )
    return status


# docker stop asks the container to exit and waits up to this long before killing it (the "?t=" of the request).
DOCKER_STOP_GRACE_SECONDS = 10
# The longest answer text sent to the display; it shows a few words.
COMMAND_MESSAGE_MAX_CHARS = 80


def _docker_action(cmd: str) -> Optional[tuple[str, str]]:
    """Splits "docker_start:<name>" / "docker_stop:<name>" into ("start" or "stop", name); None for anything else."""
    cmd_s = (cmd or "").strip()
    cmd_l = cmd_s.lower()
    for prefix, action in (("docker_start:", "start"), ("docker_stop:", "stop")):
        if cmd_l.startswith(prefix):
            return action, cmd_s.split(":", 1)[1].strip()
    return None


def _short(text: Any) -> str:
    return " ".join(str(text or "").split())[:COMMAND_MESSAGE_MAX_CHARS]


def _done(action: str, target: str) -> CommandOutcome:
    return CommandOutcome(True, f"{'Started' if action == 'start' else 'Stopped'} {target}")


def _already(action: str, target: str) -> CommandOutcome:
    return CommandOutcome(True, f"{target} was already {'running' if action == 'start' else 'stopped'}")


def _docker_error_text(body: bytes) -> str:
    # The Engine answers errors as {"message": "..."}; anything else is shown as it came.
    try:
        decoded = json.loads(body.decode("utf-8", errors="ignore"))
        if isinstance(decoded, dict) and decoded.get("message"):
            return str(decoded["message"])
    except Exception:
        pass
    return body.decode("utf-8", errors="ignore")


def _engine_outcome(action: str, target: str, status: int, body: bytes) -> CommandOutcome:
    if status == 204:
        return _done(action, target)
    if status == 304:
        return _already(action, target)
    if status == 404:
        return CommandOutcome(False, f"No container named {target}")
    return CommandOutcome(False, _short(f"Docker: {_docker_error_text(body) or f'HTTP {status}'}"))


def _execute_docker_command(cmd: str, socket_path: str, timeout: float) -> Optional[CommandOutcome]:
    parsed = _docker_action(cmd)
    if parsed is None:
        return None
    action, target = parsed
    if not target:
        logging.warning("ignoring docker command with empty target (CMD=%s)", (cmd or "").strip())
        return CommandOutcome(False, "No name given")

    encoded = urllib.parse.quote(target, safe="")
    path = f"/containers/{encoded}/{action}" + (f"?t={DOCKER_STOP_GRACE_SECONDS}" if action == "stop" else "")
    # A stop answers only once the container has exited, so the socket waits out the grace period too.
    request_timeout = timeout + DOCKER_STOP_GRACE_SECONDS if action == "stop" else timeout
    try:
        conn = UnixHTTPConnection(socket_path, request_timeout)
        conn.request("POST", path)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
    except Exception as exc:
        logging.warning("docker %s failed for %s via %s (%s)", action, target, socket_path, exc)
        return CommandOutcome(False, _short(f"Docker: {exc}"))
    if resp.status in (204, 304):
        logging.info("docker %s requested for %s (HTTP %s)", action, target, resp.status)
    else:
        logging.warning(
            "docker %s failed for %s via %s (HTTP %s: %r)",
            action,
            target,
            socket_path,
            resp.status,
            body[:200],
        )
    return _engine_outcome(action, target, resp.status, body)


def _execute_docker_command_via_cli(cmd: str, timeout: float) -> Optional[CommandOutcome]:
    parsed = _docker_action(cmd)
    if parsed is None:
        return None
    action, target = parsed
    if not target:
        logging.warning("ignoring docker command with empty target (CMD=%s)", (cmd or "").strip())
        return CommandOutcome(False, "No name given")

    resolved_target = _resolve_actual_docker_name(target, timeout)
    argv = ["sudo", "-n", "docker", action, resolved_target]
    run_timeout = timeout + DOCKER_STOP_GRACE_SECONDS if action == "stop" else timeout
    try:
        proc = _run_command_capture(argv, run_timeout)
    except Exception as exc:
        logging.warning("docker %s failed for %s via sudo cli (%s)", action, resolved_target, exc)
        return CommandOutcome(False, _short(f"Docker: {exc}"))
    if proc.returncode == 0:
        logging.info("docker %s requested for %s via sudo cli", action, resolved_target)
        return _done(action, target)
    error = (proc.stderr or proc.stdout or "").strip()[:200] or f"rc={proc.returncode}"
    logging.warning("docker %s failed for %s via sudo cli (%s)", action, resolved_target, error)
    if "no such container" in error.lower():
        return CommandOutcome(False, f"No container named {target}")
    return CommandOutcome(False, _short(f"Docker: {error.splitlines()[0]}"))


def _find_addon(addons: list[dict[str, Any]], target: str) -> Optional[dict[str, Any]]:
    """The add-on a display names: by its exact name or slug; by a beginning only when that may be a version 1
    display's cut name and only one add-on starts that way."""
    exact = [row for row in addons if target in (str(row.get("name") or ""), str(row.get("slug") or ""))]
    if exact:
        return exact[0]
    if len(target) < V1_NAME_CUT:
        return None
    target_l = target.lower()
    prefix = [row for row in addons if str(row.get("name") or "").lower().startswith(target_l)
              or str(row.get("slug") or "").lower().startswith(target_l)]
    return prefix[0] if len(prefix) == 1 else None


def _execute_home_assistant_addon_command(cmd: str, ctx: CommandContext) -> Optional[CommandOutcome]:
    parsed = _docker_action(cmd)
    if parsed is None:
        return None
    action, target = parsed
    if not target:
        logging.warning("ignoring add-on command with empty target (CMD=%s)", (cmd or "").strip())
        return CommandOutcome(False, "No name given")
    match = _find_addon(get_home_assistant_addons(ctx.timeout), target)
    if not match:
        logging.warning("home assistant add-on command target not found (%s)", target)
        return CommandOutcome(False, f"No add-on named {target}")
    slug = str(match.get("slug") or "").strip()
    if not slug:
        logging.warning("home assistant add-on slug missing for %s", target)
        return CommandOutcome(False, f"No add-on named {target}")
    try:
        if ctx.supervisor_request_json is None:
            raise RuntimeError("Supervisor API helper unavailable")
        ctx.supervisor_request_json(
            f"/addons/{urllib.parse.quote(slug, safe='')}/{action}",
            timeout=ctx.timeout,
            method="POST",
            payload={},
        )
        logging.info("home assistant add-on %s requested for %s", action, target)
    except Exception as exc:
        logging.warning("home assistant add-on %s failed for %s (%s)", action, target, exc)
        return CommandOutcome(False, _short(f"Supervisor: {exc}"))
    return _done(action, target)


def handle_command(cmd: str, ctx: CommandContext) -> bool:
    cmd_s = str(cmd or "").strip()
    outcome: Optional[CommandOutcome] = None
    if ctx.host.is_homeassistant:
        outcome = _execute_home_assistant_addon_command(cmd_s, ctx)
    if outcome is None and bool(getattr(ctx.args, "host_cmd_use_sudo", False)):
        outcome = _execute_docker_command_via_cli(cmd_s, ctx.timeout)
    elif outcome is None:
        outcome = _execute_docker_command(cmd_s, str(getattr(ctx.args, "docker_socket", "/var/run/docker.sock")), ctx.timeout)
    if outcome is None:
        return False
    ctx.report(outcome.ok, outcome.message)
    return True


DOCKER_INTEGRATION = IntegrationSpec(
    integration_id="docker",
    title="Docker",
    homeassistant_title="Add-ons",
    section_key="docker",
    icon_class="mdi-docker",
    sort_order=1,
    action_group_title="Docker Controls",
    homeassistant_action_group_title="Add-on Controls",
    config_fields=DOCKER_CONFIG_FIELDS,
    setup_choices=DOCKER_SETUP_CHOICES,
    commands=DOCKER_COMMANDS,
    dashboard_details=DOCKER_DASHBOARD_DETAILS,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    handle_command=handle_command,
    detail_payloads=detail_payloads,
)
