"""Readings taken on the host itself: /proc and /sys on Linux (Unraid and Home Assistant too), psutil elsewhere.

Every reader takes its root (proc_root, sys_root) so the tests run it against a fake tree. Every source returns None
for "could not read" and never 0.
"""

from __future__ import annotations

import glob
import os
import shutil
import socket
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from .core import RateTracker, Source, monotonic, run_command
from .disks import parse_nvme_smart_log, parse_smartctl, plausible_temp, whole_disk_name
from .model import Detection

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - psutil is a dependency, but the agent runs without it
    psutil = None  # type: ignore


def _first_line(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.readline().strip()


# ---- /proc parsers -----------------------------------------------------------------------------------------------


def read_cpu_times(proc_root: str = "/proc") -> Optional[tuple[int, int]]:
    """(total, idle incl. iowait) jiffies from the first line of /proc/stat."""
    try:
        parts = _first_line(os.path.join(proc_root, "stat")).split()
    except OSError:
        return None
    if len(parts) < 6 or parts[0] != "cpu":
        return None
    try:
        nums = [int(x) for x in parts[1:9]]
    except ValueError:
        return None
    return sum(nums), nums[3] + nums[4]


def read_mem_percent(proc_root: str = "/proc") -> Optional[float]:
    values: Dict[str, int] = {}
    try:
        with open(os.path.join(proc_root, "meminfo"), "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        values[parts[0].rstrip(":")] = int(parts[1])
                    except ValueError:
                        continue
    except OSError:
        return None
    total = values.get("MemTotal", 0)
    if total <= 0:
        return None
    avail = values.get("MemAvailable")
    if avail is None:
        avail = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
    return max(0.0, min(100.0, (total - avail) * 100.0 / total))


def read_uptime(proc_root: str = "/proc") -> Optional[float]:
    try:
        return float(_first_line(os.path.join(proc_root, "uptime")).split()[0])
    except (OSError, IndexError, ValueError):
        return None


def read_net_dev(proc_root: str = "/proc") -> Dict[str, tuple[float, float]]:
    """{interface: (rx bytes, tx bytes)}."""
    out: Dict[str, tuple[float, float]] = {}
    try:
        with open(os.path.join(proc_root, "net", "dev"), "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[2:]
    except OSError:
        return out
    for line in lines:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        cols = rest.split()
        if len(cols) < 16:
            continue
        try:
            out[name.strip()] = (float(cols[0]), float(cols[8]))
        except ValueError:
            continue
    return out


_SKIP_DISK_PREFIXES = ("loop", "ram", "dm-", "sr", "zram", "md", "nbd", "fd")


def is_whole_disk(name: str) -> bool:
    if name.startswith(_SKIP_DISK_PREFIXES) or "boot" in name or "rpmb" in name:
        return False
    return whole_disk_name(name) == name


def read_diskstats(proc_root: str = "/proc") -> Dict[str, tuple[float, float]]:
    """{whole disk: (bytes read, bytes written)}; partitions, loops, RAM and md devices left out."""
    out: Dict[str, tuple[float, float]] = {}
    try:
        with open(os.path.join(proc_root, "diskstats"), "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines:
        cols = line.split()
        if len(cols) < 14 or not is_whole_disk(cols[2]):
            continue
        try:
            out[cols[2]] = (float(cols[5]) * 512.0, float(cols[9]) * 512.0)
        except ValueError:
            continue
    return out


def psutil_net_dev() -> Dict[str, tuple[float, float]]:
    if psutil is None:
        return {}
    try:
        stats = psutil.net_io_counters(pernic=True)
    except Exception:
        return {}
    return {name: (float(row.bytes_recv), float(row.bytes_sent)) for name, row in stats.items()}


def psutil_diskstats() -> Dict[str, tuple[float, float]]:
    if psutil is None:
        return {}
    try:
        rows = psutil.disk_io_counters(perdisk=True) or {}
    except Exception:
        return {}
    return {
        name: (float(row.read_bytes), float(row.write_bytes)) for name, row in rows.items() if is_whole_disk(name)
    }


# ---- CPU, memory, uptime -----------------------------------------------------------------------------------------


class ProcCpuSource(Source):
    key = "cpu_pct"

    def __init__(self, proc_root: str = "/proc") -> None:
        self.proc_root = proc_root
        self.source_id = f"procfs:{proc_root}/stat"
        self._tracker = RateTracker()

    def detect(self) -> Detection:
        found = read_cpu_times(self.proc_root) is not None
        return Detection(self.key, self.source_id, found, "" if found else f"{self.proc_root}/stat not readable")

    def sample(self) -> Optional[float]:
        times = read_cpu_times(self.proc_root)
        if times is None:
            raise RuntimeError(f"{self.proc_root}/stat not readable")
        deltas = self._tracker.deltas("cpu", times)
        if deltas is None:
            return None
        total, idle = deltas
        if total <= 0:
            return None
        return max(0.0, min(100.0, (1.0 - idle / total) * 100.0))


class PsutilCpuSource(Source):
    key = "cpu_pct"
    source_id = "psutil:cpu_percent"

    def __init__(self) -> None:
        self._primed = False

    def detect(self) -> Detection:
        return Detection(self.key, self.source_id, psutil is not None, "" if psutil else "psutil missing")

    def sample(self) -> Optional[float]:
        value = float(psutil.cpu_percent(interval=None))
        # The first call measures nothing (it only starts the count).
        if not self._primed:
            self._primed = True
            return None
        return value


class ProcMemSource(Source):
    key = "mem_pct"

    def __init__(self, proc_root: str = "/proc") -> None:
        self.proc_root = proc_root
        self.source_id = f"procfs:{proc_root}/meminfo"

    def detect(self) -> Detection:
        found = read_mem_percent(self.proc_root) is not None
        return Detection(self.key, self.source_id, found, "" if found else f"{self.proc_root}/meminfo not readable")

    def sample(self) -> Optional[float]:
        value = read_mem_percent(self.proc_root)
        if value is None:
            raise RuntimeError(f"{self.proc_root}/meminfo not readable")
        return value


class PsutilMemSource(Source):
    key = "mem_pct"
    source_id = "psutil:virtual_memory"
    interval = 2.0

    def detect(self) -> Detection:
        return Detection(self.key, self.source_id, psutil is not None, "" if psutil else "psutil missing")

    def sample(self) -> float:
        return float(psutil.virtual_memory().percent)


class ProcUptimeSource(Source):
    key = "uptime_s"
    interval = 5.0

    def __init__(self, proc_root: str = "/proc") -> None:
        self.proc_root = proc_root
        self.source_id = f"procfs:{proc_root}/uptime"

    def detect(self) -> Detection:
        found = read_uptime(self.proc_root) is not None
        return Detection(self.key, self.source_id, found, "" if found else f"{self.proc_root}/uptime not readable")

    def sample(self) -> float:
        value = read_uptime(self.proc_root)
        if value is None:
            raise RuntimeError(f"{self.proc_root}/uptime not readable")
        return value


class PsutilUptimeSource(Source):
    key = "uptime_s"
    source_id = "psutil:boot_time"
    interval = 5.0

    def detect(self) -> Detection:
        return Detection(self.key, self.source_id, psutil is not None, "" if psutil else "psutil missing")

    def sample(self) -> float:
        import time

        return max(0.0, time.time() - float(psutil.boot_time()))


# ---- network -----------------------------------------------------------------------------------------------------

_IFACE_EXCLUDE_EXACT = {"lo", "loopback", "lo0", "gif0", "stf0", "bridge0", "awdl0", "llw0", "ap1"}
_IFACE_EXCLUDE_PREFIXES = ("utun", "gif", "stf", "anpi", "bridge", "awdl", "llw", "ap", "veth", "docker", "br-", "virbr")
_IFACE_PREFER_PREFIXES = ("en", "eth", "wl", "wlan", "bond", "br0")


def iface_is_up(name: str) -> Optional[bool]:
    if psutil is None or not hasattr(psutil, "net_if_stats"):
        return None
    try:
        row = psutil.net_if_stats().get(name)
    except Exception:
        return None
    return None if row is None else bool(getattr(row, "isup", False))


def iface_is_routable(name: str) -> bool:
    if psutil is None or not hasattr(psutil, "net_if_addrs"):
        return False
    try:
        addrs = psutil.net_if_addrs().get(name, [])
    except Exception:
        return False
    for addr in addrs:
        value = str(getattr(addr, "address", "") or "").strip().lower()
        family = getattr(addr, "family", None)
        if family == socket.AF_INET and value and not value.startswith(("127.", "169.254.")):
            return True
        if family == getattr(socket, "AF_INET6", None) and value and value != "::1" and not value.startswith("fe80:"):
            return True
    return False


def pick_interface(
    stats: Dict[str, tuple[float, float]],
    is_up: Callable[[str], Optional[bool]] = iface_is_up,
    routable: Callable[[str], bool] = iface_is_routable,
) -> Optional[str]:
    """The interface most likely to be the host's own link: up, with an address, named like a NIC, with traffic."""

    def score(name: str) -> tuple[int, float, str]:
        lname = name.lower()
        rx, tx = stats[name]
        value = 0
        if lname in _IFACE_EXCLUDE_EXACT or lname.startswith(_IFACE_EXCLUDE_PREFIXES):
            value -= 1000
        if lname.startswith(_IFACE_PREFER_PREFIXES):
            value += 250
        if routable(name):
            value += 200
        up = is_up(name)
        if up:
            value += 100
        elif up is False:
            value -= 500
        if rx + tx > 0:
            value += 50
        return value, rx + tx, lname

    ranked = sorted(stats, key=score, reverse=True)
    for name in ranked:
        if score(name)[0] > -500:
            return name
    return None


class NetSource(Source):
    """RX/TX in kbit/s of the chosen interface, or of the best one when none is chosen or the chosen one is not there
    (picked again if it goes down). The value names the interface used, and "note" says when it is not the chosen one."""

    key = "net"

    def __init__(
        self,
        reader: Callable[[], Dict[str, tuple[float, float]]],
        source_id: str,
        iface_hint: Optional[str] = None,
        is_up: Callable[[str], Optional[bool]] = iface_is_up,
        routable: Callable[[str], bool] = iface_is_routable,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.reader = reader
        self.source_id = source_id
        self.iface_hint = str(iface_hint or "").strip() or None
        self.is_up = is_up
        self.routable = routable
        self.clock = clock
        self.current: Optional[str] = None
        self._tracker = RateTracker()

    def detect(self) -> Detection:
        stats = self.reader()
        if not stats:
            return Detection(self.key, self.source_id, False, "no interface counters")
        if self.iface_hint:
            if self.iface_hint in stats:
                return Detection(self.key, self.source_id, True, f"chosen {self.iface_hint}")
            auto = pick_interface(stats, self.is_up, self.routable)
            return Detection(self.key, self.source_id, auto is not None, f"chosen {self.iface_hint} is not present; using {auto}")
        return Detection(self.key, self.source_id, True, f"auto, now {pick_interface(stats, self.is_up, self.routable)}")

    def sample(self) -> Optional[Dict[str, Any]]:
        stats = self.reader()
        if not stats:
            raise RuntimeError("no interface counters")
        note = None
        if self.iface_hint and self.iface_hint in stats:
            iface = self.iface_hint
        else:
            if self.iface_hint:
                note = f"chosen {self.iface_hint} is not present"
            iface = self.current
            if iface not in stats or self.is_up(iface) is False:
                iface = pick_interface(stats, self.is_up, self.routable)
            if iface is None:
                raise RuntimeError("no usable interface")
        self.current = iface
        rates = self._tracker.update(iface, stats[iface], self.clock())
        value: Dict[str, Any] = {"iface": iface, "rx_kbps": None, "tx_kbps": None}
        if rates is not None:
            value.update(rx_kbps=rates[0] * 8.0 / 1000.0, tx_kbps=rates[1] * 8.0 / 1000.0)
        if note:
            value["note"] = note
        return value


# ---- disks -------------------------------------------------------------------------------------------------------

_DISK_PREFIXES = ("nvme", "sd", "vd", "xvd", "hd", "mmcblk", "disk")


class DiskIoSource(Source):
    """Read/write kB/s of the chosen disk, or of the busiest disk at start when none is chosen or the chosen one has
    no counters (a macOS APFS container such as disk3 has none); kept while it exists.

    The busiest rather than the first by name: on Unraid the first is usually the USB flash drive.
    """

    key = "disk_io"

    def __init__(
        self,
        reader: Callable[[], Dict[str, tuple[float, float]]],
        source_id: str,
        disk_hint: Optional[str] = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.reader = reader
        self.source_id = source_id
        self.disk_hint = whole_disk_name(disk_hint)
        self.clock = clock
        self.current: Optional[str] = None
        self._tracker = RateTracker()

    def _choose(self, stats: Dict[str, tuple[float, float]]) -> Optional[str]:
        if self.disk_hint and self.disk_hint in stats:
            return self.disk_hint
        if self.current in stats:
            return self.current
        candidates = [name for name in stats if name.startswith(_DISK_PREFIXES)] or list(stats)
        if not candidates:
            return None
        return max(candidates, key=lambda name: (sum(stats[name]), name))

    def detect(self) -> Detection:
        stats = self.reader()
        if not stats:
            return Detection(self.key, self.source_id, False, "no disk counters")
        chosen = self._choose(stats)
        if self.disk_hint and chosen == self.disk_hint:
            return Detection(self.key, self.source_id, True, f"chosen {self.disk_hint}")
        if self.disk_hint:
            return Detection(self.key, self.source_id, chosen is not None, f"chosen {self.disk_hint} has no counters; using {chosen}")
        return Detection(self.key, self.source_id, chosen is not None, f"auto, busiest disk {chosen}")

    def sample(self) -> Optional[Dict[str, Any]]:
        stats = self.reader()
        disk = self._choose(stats)
        if disk is None:
            raise RuntimeError("no disk counters")
        self.current = disk
        rates = self._tracker.update(disk, stats[disk], self.clock())
        value: Dict[str, Any] = {"disk": disk, "read_kbs": None, "write_kbs": None}
        if rates is not None:
            value.update(read_kbs=rates[0] / 1024.0, write_kbs=rates[1] / 1024.0)
        if self.disk_hint and disk != self.disk_hint:
            value["note"] = f"chosen {self.disk_hint} has no counters"
        return value


def _used_bytes(mount: str) -> float:
    try:
        return float(psutil.disk_usage(mount).used) if psutil is not None else 0.0
    except Exception:
        return 0.0


def default_usage_mounts(platform_kind: str) -> tuple[str, ...]:
    if platform_kind == "unraid":
        return ("/mnt/user", "/mnt/cache", "/")
    if platform_kind == "macos":
        # "/" is the sealed system volume; the owner's files live on the Data volume.
        return ("/System/Volumes/Data", "/")
    return ("/",)


class DiskUsageSource(Source):
    """Percent used of the chosen disk's file system, else of the platform's main mount. Never follows the disk the
    I/O reading picked: that one can change, and usage must not jump to another disk."""

    key = "disk_usage"
    interval = 10.0

    def __init__(self, disk_hint: Optional[str], mounts: Sequence[str]) -> None:
        self.disk_hint = whole_disk_name(disk_hint)
        self.mounts = tuple(mounts)
        self.source_id = "psutil:disk_usage" if psutil else "statvfs"

    def _mount(self) -> Optional[str]:
        partitions = []
        if psutil is not None:
            try:
                partitions = list(psutil.disk_partitions(all=False))
            except Exception:
                partitions = []
        if self.disk_hint:
            # The chosen disk's fullest file system: its root rather than /boot, and on a Mac the Data volume rather
            # than the sealed system volume that "/" is.
            mounts = [
                str(part.mountpoint)
                for part in partitions
                if str(getattr(part, "device", "") or "").startswith("/dev/")
                and whole_disk_name(part.device) == self.disk_hint
            ]
            return max(mounts, key=_used_bytes) if mounts else None
        mounted = {str(getattr(p, "mountpoint", "") or "") for p in partitions}
        for mount in self.mounts:
            if (not mounted and os.path.isdir(mount)) or mount in mounted:
                return mount
        return self.mounts[-1] if self.mounts and os.path.isdir(self.mounts[-1]) else None

    def detect(self) -> Detection:
        mount = self._mount()
        if mount is None:
            what = f"disk {self.disk_hint} has no mounted file system" if self.disk_hint else "no mount found"
            return Detection(self.key, self.source_id, False, what)
        return Detection(self.key, self.source_id, True, f"{mount}" + (f" on {self.disk_hint}" if self.disk_hint else ""))

    def sample(self) -> Optional[Dict[str, Any]]:
        mount = self._mount()
        if mount is None:
            raise RuntimeError(f"disk {self.disk_hint} has no mounted file system" if self.disk_hint else "no mount")
        if psutil is not None:
            pct = float(psutil.disk_usage(mount).percent)
        else:
            st = os.statvfs(mount)
            total = float(st.f_blocks) * st.f_frsize
            if total <= 0:
                return None
            pct = (total - float(st.f_bavail) * st.f_frsize) * 100.0 / total
        return {"pct": pct, "mount": mount}


# ---- temperatures ------------------------------------------------------------------------------------------------

_CPU_GROUP_WORDS = ("coretemp", "k10temp", "zenpower", "cpu", "pkg", "soc")
_CPU_LABEL_RANK = (("package", 0), ("tctl", 1), ("tdie", 1), ("cpu", 2), ("core", 3))
_CPU_ZONE_WORDS = ("x86_pkg_temp", "cpu", "pkg", "package", "soc")


def psutil_temp_sensors() -> list[tuple[str, str, Optional[float]]]:
    """(group, label, °C) for every psutil sensor; labels and groups lower case, as saved sensor ids use them."""
    if psutil is None or not hasattr(psutil, "sensors_temperatures"):
        return []
    try:
        temps = psutil.sensors_temperatures(fahrenheit=False) or {}
    except Exception:
        return []
    out = []
    for group, entries in temps.items():
        for entry in entries:
            out.append((str(group).lower(), str(getattr(entry, "label", "") or "").lower(), plausible_temp(entry.current)))
    return out


def thermal_zones(sys_root: str = "/sys") -> list[tuple[str, str, Optional[float]]]:
    """(zone path as saved, type, °C) for /sys/class/thermal/thermal_zone*."""
    base = os.path.join(sys_root, "class", "thermal")
    out = []
    for path in sorted(glob.glob(os.path.join(base, "thermal_zone*"))):
        try:
            ztype = _first_line(os.path.join(path, "type")).lower()
        except OSError:
            ztype = ""
        try:
            raw = float(_first_line(os.path.join(path, "temp")))
            temp = plausible_temp(raw / 1000.0 if abs(raw) > 1000.0 else raw)
        except (OSError, ValueError):
            temp = None
        saved = "/sys/class/thermal/" + os.path.basename(path)
        out.append((saved, ztype, temp))
    return out


def _psutil_ids(group: str, label: str, index: int) -> set[str]:
    ids = {f"psutil:{group}:{label}", f"{group}:{label}"}
    if label:
        ids.add(label)
    else:
        ids.update({f"psutil:{group}", f"psutil:auto:{index}"})
    return ids


class CpuTempSource(Source):
    """The CPU temperature. A chosen sensor is the only one read (unknown when it is missing, never another); with
    none chosen, the best CPU-looking sensor. Nothing that is not plainly a CPU sensor is reported as one."""

    key = "cpu_temp"
    interval = 2.0

    def __init__(
        self,
        hint: Optional[str] = None,
        *,
        psutil_sensors: Callable[[], list[tuple[str, str, Optional[float]]]] = psutil_temp_sensors,
        zones: Callable[[], list[tuple[str, str, Optional[float]]]] = thermal_zones,
        macmon: Optional[Callable[[], Optional[float]]] = None,
    ) -> None:
        self.hint = str(hint or "").strip().lower()
        self.psutil_sensors = psutil_sensors
        self.zones = zones
        self.macmon = macmon
        self.source_id = self.hint or "auto"

    def _candidates(self) -> list[tuple[int, str, Optional[float]]]:
        """(rank, sensor id, °C) for every CPU-looking sensor, best first."""
        out: list[tuple[int, str, Optional[float]]] = []
        if self.macmon is not None:
            out.append((0, "macmon:cpu_temp", self.macmon()))
        for index, (group, label, temp) in enumerate(self.psutil_sensors()):
            rank = next((r for word, r in _CPU_LABEL_RANK if word in label), None)
            if rank is None and any(word in group for word in _CPU_GROUP_WORDS):
                rank = 4
            if rank is not None:
                sid = f"psutil:{group}:{label}" if label else f"psutil:{group}"
                out.append((10 + rank, sid, temp))
        for path, ztype, temp in self.zones():
            if any(word in ztype for word in _CPU_ZONE_WORDS):
                out.append((20, path, temp))
        out.sort(key=lambda row: row[0])
        return out

    def _chosen(self) -> tuple[Optional[str], Optional[float]]:
        """The chosen sensor's id and reading, matched in any of the forms saved over the years."""
        if self.hint.startswith("macmon:"):
            return ("macmon:cpu_temp", self.macmon() if self.macmon else None) if self.macmon else (None, None)
        if self.hint.startswith("/sys/class/thermal/"):
            want = self.hint.rstrip("/")
            for path, _ztype, temp in self.zones():
                if path == want:
                    return path, temp
            return None, None
        for index, (group, label, temp) in enumerate(self.psutil_sensors()):
            if self.hint in _psutil_ids(group, label, index):
                return (f"psutil:{group}:{label}" if label else f"psutil:{group}"), temp
        return None, None

    def detect(self) -> Detection:
        if self.hint:
            sid, _temp = self._chosen()
            return Detection(self.key, self.hint, sid is not None, "chosen" if sid else "chosen sensor not found")
        candidates = self._candidates()
        if not candidates:
            return Detection(self.key, "auto", False, "no CPU temperature sensor")
        return Detection(self.key, "auto", True, f"auto, now {candidates[0][1]}")

    def sample(self) -> Optional[Dict[str, Any]]:
        if self.hint:
            sid, temp = self._chosen()
            if sid is None:
                raise RuntimeError(f"sensor {self.hint} not found")
            return None if temp is None else {"c": temp, "sensor": sid}
        for _rank, sid, temp in self._candidates():
            if temp is not None:
                return {"c": temp, "sensor": sid}
        return None


def sysfs_disk_temp(disk: str, sys_root: str = "/sys") -> Optional[float]:
    """The kernel's own reading for a disk (drivetemp for SATA, the nvme driver's hwmon), if it has one."""
    base = os.path.join(sys_root, "block", disk, "device")
    for pattern in ("hwmon/hwmon*/temp1_input", "hwmon*/temp1_input"):
        for path in sorted(glob.glob(os.path.join(base, pattern))):
            try:
                return plausible_temp(float(_first_line(path)) / 1000.0)
            except (OSError, ValueError):
                continue
    return None


class DiskTempSource(Source):
    """One disk's temperature: the chosen disk, else the disk the I/O reading uses. The kernel's hwmon first (no
    subprocess); then smartctl with -n standby (a sleeping disk stays asleep and reads unknown); nvme-cli for NVMe
    when there is no smartctl. Never another disk's reading."""

    key = "disk_temp"
    interval = 15.0
    timeout = 5.0

    def __init__(
        self,
        device_hint: Optional[str],
        default_disk: Callable[[], Optional[str]],
        *,
        sys_root: str = "/sys",
        which: Callable[[str], Optional[str]] = shutil.which,
        runner: Callable[[Sequence[str], float], Any] = run_command,
        timeout: float = 5.0,
    ) -> None:
        self.device_hint = whole_disk_name(device_hint)
        self.default_disk = default_disk
        self.sys_root = sys_root
        self.runner = runner
        self.timeout = timeout
        self.smartctl = which("smartctl")
        self.nvme = which("nvme")
        self.source_id = "sysfs+" + ("smartctl" if self.smartctl else "nvme" if self.nvme else "none")
        self._tool_error: Optional[str] = None

    def _disk(self) -> Optional[str]:
        return self.device_hint or self.default_disk()

    def detect(self) -> Detection:
        disk = self._disk()
        tools = ", ".join(t for t, p in (("smartctl", self.smartctl), ("nvme", self.nvme)) if p) or "no smartctl"
        if disk and sysfs_disk_temp(disk, self.sys_root) is not None:
            return Detection(self.key, f"sysfs:{disk}", True, f"kernel hwmon for {disk}")
        if not (self.smartctl or self.nvme):
            return Detection(self.key, "none", False, "no kernel hwmon for the disk and smartctl is not installed")
        return Detection(self.key, self.source_id, True, f"{disk or 'the I/O disk'} via {tools}")

    def sample(self) -> Optional[Dict[str, Any]]:
        disk = self._disk()
        if not disk:
            return None
        temp = sysfs_disk_temp(disk, self.sys_root)
        if temp is not None:
            return {"c": temp, "device": disk}
        device = f"/dev/{disk}"
        if self.smartctl:
            result = self.runner([self.smartctl, "-n", "standby", "-A", "-j", device], self.timeout)
            reading = parse_smartctl(result.returncode, result.stdout, result.stderr)
            if reading.asleep:
                return {"c": None, "device": disk, "asleep": True}
            if reading.temp_c is not None:
                return {"c": reading.temp_c, "device": disk}
            if not disk.startswith("nvme") or not self.nvme:
                raise RuntimeError(f"{disk}: {reading.error}")
        if self.nvme and disk.startswith("nvme"):
            result = self.runner([self.nvme, "smart-log", device], self.timeout)
            reading = parse_nvme_smart_log(result.stdout + "\n" + result.stderr)
            if reading.temp_c is not None:
                return {"c": reading.temp_c, "device": disk}
            raise RuntimeError(f"{disk}: {reading.error}")
        return None


__all__ = [
    "CpuTempSource",
    "DiskIoSource",
    "DiskTempSource",
    "DiskUsageSource",
    "NetSource",
    "ProcCpuSource",
    "ProcMemSource",
    "ProcUptimeSource",
    "PsutilCpuSource",
    "PsutilMemSource",
    "PsutilUptimeSource",
    "default_usage_mounts",
    "is_whole_disk",
    "pick_interface",
    "psutil_diskstats",
    "psutil_net_dev",
    "psutil_temp_sensors",
    "read_cpu_times",
    "read_diskstats",
    "read_mem_percent",
    "read_net_dev",
    "read_uptime",
    "sysfs_disk_temp",
    "thermal_zones",
]
