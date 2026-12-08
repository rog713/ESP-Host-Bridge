"""Chooses the sources for this host once, at start, from the host description and the agent's settings.

- linux: /proc and /sys, psutil sensors, smartctl -n standby, the Docker socket, virsh.
- macos: psutil, macmon for the CPU temperature, smartctl if installed, the Docker socket, virsh if installed.
- unraid: linux, with Unraid's GraphQL API first for containers, VMs and disk temperatures when it is turned on, and
  the local socket / virsh / smartctl standing in while the API does not answer.
- homeassistant: linux for the host readings; the Supervisor's add-ons and Home Assistant's integrations as the two
  lists.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from . import hostinfo
from .core import Source, Telemetry, ViewState
from .local import (
    CpuTempSource,
    DiskIoSource,
    DiskTempSource,
    DiskUsageSource,
    NetSource,
    ProcCpuSource,
    ProcMemSource,
    ProcUptimeSource,
    PsutilCpuSource,
    PsutilMemSource,
    PsutilUptimeSource,
    default_usage_mounts,
    psutil_diskstats,
    psutil_net_dev,
    read_diskstats,
    read_net_dev,
)
from .model import Detection
from .workloads import AddonsSource, DockerEngineSource, HaIntegrationsSource, UnraidSource, VirshSource


def _arg(args: Any, name: str, default: Any = None) -> Any:
    value = getattr(args, name, default)
    return default if value is None else value


def _pick(candidates: list[Source], rejected: list[Detection]) -> Source:
    """The first candidate whose detect() finds its data; the others are reported as turned down."""
    for index, source in enumerate(candidates):
        detection = source.detect()
        if detection.found or index == len(candidates) - 1:
            return source
        rejected.append(detection)
    raise AssertionError("no candidates")


def build_sources(
    args: Any,
    host: hostinfo.HostDescription,
    *,
    macmon: Optional[Callable[[], Optional[float]]] = None,
    unraid_client: Optional[Callable[..., Any]] = None,
    addons_client: Optional[Callable[[float], Any]] = None,
    ha_integrations_client: Optional[Callable[[float], Any]] = None,
    ha_label: Callable[[str], str] = lambda slug: slug,
    ha_self_slug: str = "",
) -> tuple[list[Source], list[Detection], Optional[Callable[[], bool]]]:
    """(sources, candidates turned down, "Unraid API answering" test or None)."""
    timeout = float(_arg(args, "timeout", 2.0))
    proc = host.proc_root
    linux_like = host.platform in (hostinfo.LINUX, hostinfo.UNRAID, hostinfo.HOMEASSISTANT)
    rejected: list[Detection] = []

    sources: list[Source] = []
    if linux_like:
        sources.append(_pick([ProcCpuSource(proc), PsutilCpuSource()], rejected))
        sources.append(_pick([ProcMemSource(proc), PsutilMemSource()], rejected))
        sources.append(_pick([ProcUptimeSource(proc), PsutilUptimeSource()], rejected))
        net_reader, net_id = (lambda: read_net_dev(proc)), f"procfs:{proc}/net/dev"
        disk_reader, disk_id = (lambda: read_diskstats(proc)), f"procfs:{proc}/diskstats"
    else:
        sources += [PsutilCpuSource(), PsutilMemSource(), PsutilUptimeSource()]
        net_reader, net_id = psutil_net_dev, "psutil:net_io_counters"
        disk_reader, disk_id = psutil_diskstats, "psutil:disk_io_counters"

    net = NetSource(net_reader, net_id, _arg(args, "iface"))
    disk_io = DiskIoSource(disk_reader, disk_id, _arg(args, "disk_device"))
    sources += [net, disk_io]
    sources.append(DiskUsageSource(_arg(args, "disk_device"), default_usage_mounts(host.platform)))
    sources.append(CpuTempSource(_arg(args, "cpu_temp_sensor"), macmon=macmon if host.is_macos else None))
    disk_temp = DiskTempSource(
        _arg(args, "disk_temp_device") or _arg(args, "disk_device"),
        lambda: disk_io.current,
        timeout=max(timeout, 5.0),
    )
    sources.append(disk_temp)

    docker_interval = float(_arg(args, "docker_interval", 5.0))
    docker_on = not bool(_arg(args, "disable_docker_polling", False))
    vm_interval = float(_arg(args, "vm_interval", 10.0))
    vms_on = not bool(_arg(args, "disable_vm_polling", False))

    unraid_ok: Optional[Callable[[], bool]] = None
    if host.is_homeassistant:
        sources.append(
            AddonsSource(
                docker_interval, timeout, client=addons_client or (lambda t: []), self_slug=ha_self_slug,
                token_present=host.supervisor_token, polling_enabled=docker_on,
            )
        )
        sources.append(
            HaIntegrationsSource(
                vm_interval, timeout, client=ha_integrations_client or (lambda t: {}), label=ha_label,
                token_present=host.supervisor_token, polling_enabled=vms_on,
            )
        )
        return sources, rejected, None

    docker = DockerEngineSource(str(_arg(args, "docker_socket", "/var/run/docker.sock")), docker_interval, timeout, polling_enabled=docker_on)
    vms = VirshSource(str(_arg(args, "virsh_binary", "virsh")), _arg(args, "virsh_uri"), vm_interval, timeout, polling_enabled=vms_on)
    if host.is_unraid and bool(_arg(args, "enable_unraid_api", False)) and unraid_client is not None:
        unraid = UnraidSource(
            str(_arg(args, "unraid_api_url", "")), str(_arg(args, "unraid_api_key", "")),
            float(_arg(args, "unraid_api_interval", 5.0)), timeout, client=unraid_client,
        )
        sources.insert(0, unraid)
        unraid_ok = unraid.answering
        for fallback in (docker, vms, disk_temp):
            fallback.fallback_while = lambda: not unraid.answering()
    sources += [docker, vms]
    return sources, rejected, unraid_ok


def build_telemetry(
    args: Any,
    host: Optional[hostinfo.HostDescription] = None,
    *,
    view: Callable[[], ViewState] = ViewState,
) -> Telemetry:
    """The telemetry for this process's host, with the real clients wired in (macmon, Unraid, Supervisor)."""
    host = host or hostinfo.current_host()
    macmon_latest: Optional[Callable[[], Optional[float]]] = None
    closers: list[Callable[[], None]] = []
    if host.is_macos:
        from ..mac import MacmonReader, macmon_binary

        binary = macmon_binary()
        if binary:
            reader = MacmonReader(binary)
            reader.start()
            closers.append(reader.stop)
            macmon_latest = reader.latest
    from .. import metrics
    from ..unraid_api import get_unraid_status_bundle

    sources, rejected, unraid_ok = build_sources(
        args,
        host,
        macmon=macmon_latest,
        unraid_client=get_unraid_status_bundle,
        addons_client=metrics.get_home_assistant_addon_rows,
        ha_integrations_client=metrics.get_home_assistant_integration_counts,
        ha_label=metrics.humanize_home_assistant_slug,
        ha_self_slug=metrics.home_assistant_self_slug(),
    )
    if host.is_macos and macmon_latest is None:
        rejected.append(Detection("cpu_temp", "macmon:cpu_temp", False, "macmon is not installed"))
    return Telemetry(
        sources, rejected=rejected, view=view, provider=host.platform, unraid_ok=unraid_ok, on_stop=closers
    )


__all__ = ["build_sources", "build_telemetry"]
