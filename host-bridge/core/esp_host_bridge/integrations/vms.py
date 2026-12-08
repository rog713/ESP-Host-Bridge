from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ..telemetry.hostinfo import HostDescription
from ..metrics import _run_command_capture, _virsh_uri_candidates
from ..telemetry import telemetry_of
from ..telemetry.model import vm_state, vm_v1_state
from ..telemetry.workloads import resolve_binary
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

VMS_DEFAULT_COUNTS = {"running": 0, "stopped": 0, "paused": 0, "other": 0}

VMS_CONFIG_FIELDS = (
    ConfigFieldSpec(
        "vm_polling_enabled",
        "bool",
        True,
        checkbox=True,
        label="VM Polling",
        hint="",
        section_key="virtual_machines",
        homeassistant_label="Integration Polling",
        homeassistant_hint="",
    ),
    ConfigFieldSpec(
        "virsh_binary",
        "str",
        "virsh",
        cli_flag="--virsh-binary",
        label="Virsh Binary",
        hint="Use an absolute path if <code>virsh</code> is not in the service PATH.",
        section_key="virtual_machines",
        input_id="virshBinaryInput",
        homeassistant_label="Integration Source",
        homeassistant_hint="",
        homeassistant_value="Home Assistant Core WebSocket API",
        readonly_when_homeassistant=True,
    ),
    ConfigFieldSpec(
        "virsh_uri",
        "str",
        "",
        cli_flag="--virsh-uri",
        label="Virsh URI",
        hint="Example: <code>qemu:///system</code>",
        section_key="virtual_machines",
        input_id="virshUriInput",
        homeassistant_label="Integration Query",
        homeassistant_hint="",
        homeassistant_value="config/entity_registry/list_for_display",
        readonly_when_homeassistant=True,
    ),
    ConfigFieldSpec(
        "vm_interval",
        "float",
        10.0,
        cli_flag="--vm-interval",
        label="Poll Interval (s)",
        hint="<code>0</code> disables polling.",
        section_key="virtual_machines",
        input_step="0.1",
        homeassistant_label="Poll Interval (s)",
        homeassistant_hint="<code>0</code> disables polling.",
    ),
)

VMS_SETUP_CHOICES = (
    SetupChoiceSpec(
        label="Detected Virsh Binaries",
        section_key="virtual_machines",
        select_id="virshBinarySelect",
        placeholder="(click Refresh Virsh Binaries)",
        refresh_button_id="refreshVirshBinaryBtn",
        refresh_button_label="Refresh Virsh Binaries",
        result_id="virshBinaryResult",
        buttons=(SetupActionSpec("useVirshBinaryBtn", "Use Binary"),),
        hint="",
        homeassistant_hidden=True,
    ),
    SetupChoiceSpec(
        label="Detected Virsh URIs",
        section_key="virtual_machines",
        select_id="virshUriSelect",
        placeholder="(click Refresh Virsh URIs)",
        refresh_button_id="refreshVirshUriBtn",
        refresh_button_label="Refresh Virsh URIs",
        result_id="virshUriResult",
        buttons=(SetupActionSpec("useVirshUriBtn", "Use URI"),),
        hint="",
        homeassistant_hidden=True,
    ),
)

VMS_COMMANDS = (
    CommandSpec(
        command_id="vm_start",
        owner_id="vms",
        patterns=("vm_start:",),
        match_kind="prefix",
        label="Start Virtual Machine",
        homeassistant_enabled=False,
        optimistic_patch={"stateKey": "running", "stateLabel": "Running"},
    ),
    CommandSpec(
        command_id="vm_stop",
        owner_id="vms",
        patterns=("vm_stop:",),
        match_kind="prefix",
        label="Stop Virtual Machine",
        destructive=True,
        confirmation_text="Shut down the selected virtual machine",
        homeassistant_enabled=False,
        optimistic_patch={"stateKey": "stopped", "stateLabel": "Stopped"},
    ),
    CommandSpec(
        command_id="vm_force_stop",
        owner_id="vms",
        patterns=("vm_force_stop:",),
        match_kind="prefix",
        label="Force Stop Virtual Machine",
        destructive=True,
        confirmation_text="Force stop the selected virtual machine",
        homeassistant_enabled=False,
    ),
    CommandSpec(
        command_id="vm_restart",
        owner_id="vms",
        patterns=("vm_restart:",),
        match_kind="prefix",
        label="Restart Virtual Machine",
        destructive=True,
        confirmation_text="Restart the selected virtual machine",
        homeassistant_enabled=False,
        optimistic_patch={"stateKey": "running", "stateLabel": "Running"},
    ),
)

VMS_DASHBOARD_DETAILS = (
    DashboardDetailSpec(
        detail_id="vm_list",
        title="Virtual Machines",
        icon_class="mdi-monitor-multiple",
        homeassistant_title="Integrations",
        homeassistant_icon_class="mdi-devices",
        render_kind="status_list",
        waiting_text="Waiting for VM data...",
        homeassistant_waiting_text="Waiting for integration data...",
        show_all_text="Show all virtual machines",
        homeassistant_show_all_text="Show all integrations",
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


def classify_vm_state(state_raw: Any) -> tuple[str, str]:
    """The version 1 state key and label (running, paused, stopped, other) of any state text."""
    return vm_v1_state(vm_state(state_raw))


def compact_virtual_machines(vm_data: list[dict[str, Any]], max_items: int = 10) -> str:
    out: list[str] = []
    for vm in vm_data[:max_items]:
        if not isinstance(vm, dict):
            continue
        name = _clean_token(vm.get("name"), "vm")
        if len(name) > 24:
            name = name[:24]
        state_key, state_label = classify_vm_state(vm.get("state"))
        vcpus = max(0, _safe_int(vm.get("vcpus"), 0))
        mem_mib = max(0, _safe_int(vm.get("max_mem_mib"), 0))
        out.append(
            f"{name}|{_clean_token(state_key, 'stopped')}|"
            f"{vcpus}|{mem_mib}|{_clean_token(state_label, 'Stopped')}"
        )
    return ";".join(out) if out else "-"


def parse_compact_virtual_machines(value: Any) -> list[dict[str, str]]:
    raw = str(value or "").strip()
    if not raw or raw == "-":
        return []
    rows: list[dict[str, str]] = []
    rank = {"running": 0, "paused": 1, "stopped": 2, "other": 3}
    for item in raw.split(";"):
        token = str(item or "").strip()
        if not token:
            continue
        parts = token.split("|")
        name = str(parts[0] or "").strip()
        state_key = str(parts[1] if len(parts) > 1 else "other").strip().lower() or "other"
        state_label = str(parts[4] if len(parts) > 4 else parts[1] if len(parts) > 1 else "Unknown").strip() or "Unknown"
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "state_text": state_label,
                "state_class": state_key,
            }
        )
    rows.sort(key=lambda row: (rank.get(row["state_class"], 4), row["name"].lower()))
    return rows


def detail_payloads(last_metrics: Dict[str, Any], host: HostDescription) -> Dict[str, Dict[str, Any]]:
    ha = host.is_homeassistant
    items = parse_compact_virtual_machines(last_metrics.get("VMS"))
    token = int(float(last_metrics.get("HATOKEN") or 0)) if ha else 1
    api = int(float(last_metrics.get("HAVMSAPI") or -1)) if ha else 1
    if not items and ha and token == 0:
        hint = "Supervisor token missing in app container"
    elif not items and ha and api == 0:
        hint = "Integration registry unavailable; check logs"
    elif not items:
        hint = "No integrations in the latest payload" if ha else "No virtual machines in the latest payload"
    else:
        extra = max(0, len(items) - 5)
        if extra:
            hint = (
                f"{len(items)} integrations detected, showing 5"
                if ha
                else f"{len(items)} virtual machines detected, showing 5"
            )
        elif len(items) == 1:
            hint = "1 integration detected" if ha else "1 virtual machine detected"
        else:
            hint = f"{len(items)} integrations detected" if ha else f"{len(items)} virtual machines detected"
    return {
        "vm_list": {
            "kind": "status_list",
            "items": items,
            "hint": hint,
        }
    }


def validate_cfg(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    errors: list[str] = []
    if clean.clean_float(cfg.get("vm_interval"), 0.0) < 0.0:
        errors.append("vm_interval must be >= 0")
    return errors


def cfg_to_agent_args(cfg: Dict[str, Any], clean: CleanerSet) -> list[str]:
    argv = [
        "--vm-interval",
        str(max(0.0, clean.clean_float(cfg.get("vm_interval"), 10.0))),
    ]
    argv += [
        "--virsh-binary",
        clean.clean_str(cfg.get("virsh_binary"), "virsh"),
    ]
    virsh_uri = clean.clean_str(cfg.get("virsh_uri"), "")
    if virsh_uri:
        argv += ["--virsh-uri", virsh_uri]
    if not clean.clean_bool(cfg.get("vm_polling_enabled"), True):
        argv.append("--disable-vm-polling")
    return argv


def poll(ctx: PollContext) -> Dict[str, Any]:
    """VMs from the telemetry store (Unraid's API while it answers, else virsh, or Home Assistant's integrations);
    does no I/O itself."""
    enabled = not bool(getattr(ctx.args, "disable_vm_polling", False))
    status = workload_status(
        telemetry_of(ctx.state),
        key="vms",
        unraid_key="vms",
        enabled=enabled,
        host=ctx.host,
        counts_of="vms",
    )
    status["compact"] = compact_virtual_machines(status["items"])
    status["health"].update(
        {
            "integration_id": "vms",
            "commands": [] if ctx.host.is_homeassistant else [spec.command_id for spec in VMS_COMMANDS],
        }
    )
    return status


def _virsh_cmd(binary: str, uri: Optional[str], *parts: str) -> list[str]:
    argv = [binary]
    if uri:
        argv += ["-c", uri]
    argv += list(parts)
    return argv


# What the display is told after each virsh action succeeds (virsh shutdown and reboot only ask the guest).
VM_DONE_WORDS = {"start": "Started", "shutdown": "Shutting down", "destroy": "Force stopped", "reboot": "Restarting"}
# The longest answer text sent to the display; it shows a few words.
COMMAND_MESSAGE_MAX_CHARS = 80
# virsh start can take several seconds; the polling timeout (--timeout, 2 s) would report a start that goes ahead as
# failed. Commands run on their own thread, so the wait holds nothing up.
VM_ACTION_TIMEOUT_SECONDS = 10.0


def _vm_action(cmd: str) -> Optional[tuple[str, str]]:
    """Splits a vm_* command into (virsh verb, name); None for anything else. vm_force_stop is tested before vm_stop."""
    cmd_s = (cmd or "").strip()
    cmd_l = cmd_s.lower()
    for prefix, action in (
        ("vm_start:", "start"),
        ("vm_force_stop:", "destroy"),
        ("vm_stop:", "shutdown"),
        ("vm_restart:", "reboot"),
    ):
        if cmd_l.startswith(prefix):
            return action, cmd_s.split(":", 1)[1].strip()
    return None


def _failure_outcome(target: str, errors: list[str]) -> CommandOutcome:
    text = "; ".join([err for err in errors if err][:3]) or "unknown error"
    if "failed to get domain" in text.lower() or "domain not found" in text.lower():
        return CommandOutcome(False, f"No VM named {target}")
    first = text.splitlines()[0].removeprefix("error: ").strip()
    return CommandOutcome(False, " ".join(f"virsh: {first}".split())[:COMMAND_MESSAGE_MAX_CHARS])


def _run_virsh_action(action: str, target: str, ctx: CommandContext) -> CommandOutcome:
    errors: list[str] = []
    virsh_binary = str(getattr(ctx.args, "virsh_binary", "virsh") or "virsh")
    virsh_uri = getattr(ctx.args, "virsh_uri", None)
    use_sudo = bool(getattr(ctx.args, "host_cmd_use_sudo", False))
    for candidate_uri in _virsh_uri_candidates(virsh_uri):
        argv = _virsh_cmd(virsh_binary, candidate_uri, action, target)
        if use_sudo:
            argv = ["sudo", "-n"] + argv
        try:
            proc = _run_command_capture(argv, max(float(ctx.timeout), VM_ACTION_TIMEOUT_SECONDS))
            if proc.returncode == 0:
                logging.info("vm %s requested for %s", action, target)
                return CommandOutcome(True, f"{VM_DONE_WORDS[action]} {target}")
            errors.append((proc.stderr or proc.stdout or "").strip()[:200])
        except Exception as exc:
            errors.append(str(exc))
    logging.warning(
        "vm %s failed for %s (%s)",
        action,
        target,
        "; ".join([err for err in errors if err][:3]) or "unknown error",
    )
    return _failure_outcome(target, errors)


def handle_command(cmd: str, ctx: CommandContext) -> bool:
    cmd_s = (cmd or "").strip()
    parsed = _vm_action(cmd_s)
    if parsed is None:
        return False
    action, target = parsed

    if ctx.host.is_homeassistant:
        logging.info("ignoring Home Assistant integration command over vms transport (CMD=%s)", cmd_s)
        ctx.report(False, "Not available in Home Assistant")
        return True

    if not target:
        logging.warning("ignoring VM command with empty target (CMD=%s)", cmd_s)
        ctx.report(False, "No name given")
        return True

    virsh_binary = str(getattr(ctx.args, "virsh_binary", "virsh") or "virsh")
    if resolve_binary(virsh_binary) is None:
        logging.info("ignoring VM command because %s is not installed (CMD=%s)", virsh_binary, cmd_s)
        ctx.report(False, "virsh is not installed")
        return True

    outcome = _run_virsh_action(action, target, ctx)
    ctx.report(outcome.ok, outcome.message)
    return True


VMS_INTEGRATION = IntegrationSpec(
    integration_id="vms",
    title="Virtual Machines",
    homeassistant_title="Integrations",
    section_key="virtual_machines",
    icon_class="mdi-monitor-multiple",
    sort_order=2,
    action_group_title="VM Controls",
    homeassistant_action_group_title="Integration Controls",
    config_fields=VMS_CONFIG_FIELDS,
    setup_choices=VMS_SETUP_CHOICES,
    commands=VMS_COMMANDS,
    dashboard_details=VMS_DASHBOARD_DETAILS,
    validate_cfg=validate_cfg,
    cfg_to_agent_args=cfg_to_agent_args,
    poll=poll,
    handle_command=handle_command,
    detail_payloads=detail_payloads,
)
