"""Disk names and disk temperature: the parsing that is easy to get wrong, kept apart so it is tested on its own.

- Disk names: a partition maps to its whole disk (nvme0n1p2 -> nvme0n1, sda3 -> sda, disk3s1 -> disk3); a whole disk
  keeps its own digits (nvme0n1 stays nvme0n1).
- smartctl: JSON first (smartmontools 7+), the text tables otherwise. In the SATA attribute table only the raw value
  of attribute 194 or 190 is a temperature; the FLAG column ("0x0022") and the thresholds are not.
- smartctl always runs with "-n standby", so a sleeping disk stays asleep and reads as unknown.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional

TEMP_MIN_C = -20.0
TEMP_MAX_C = 150.0

_PARTITION_RULES = (
    re.compile(r"^(nvme\d+n\d+)p\d+$"),
    re.compile(r"^(mmcblk\d+)p\d+$"),
    re.compile(r"^(disk\d+)(?:s\d+)+$"),  # macOS: disk3s1, disk3s1s1
    re.compile(r"^((?:s|h|v|xv)d[a-z]+)\d+$"),  # sda3, vdb1, xvda2
)


def whole_disk_name(value: Any) -> Optional[str]:
    """The whole-disk name of a device path or name; None when empty."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("/dev/"):
        text = text[5:]
    for rule in _PARTITION_RULES:
        match = rule.match(text)
        if match:
            return match.group(1)
    return text


def plausible_temp(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if TEMP_MIN_C <= number <= TEMP_MAX_C else None


@dataclass(frozen=True)
class SmartReading:
    temp_c: Optional[float]
    asleep: bool = False  # the disk was in standby and was left alone
    error: str = ""


# smartctl's exit status is a bit mask; bit 1 is "device open failed" (also used for "in standby, not checked").
_SMART_OPEN_FAILED = 0x02


def parse_smartctl_json(text: str) -> Optional[SmartReading]:
    """smartctl -j output; None when it is not JSON (an old smartctl that has no -j)."""
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    messages = " ".join(
        str(m.get("string") or "") for m in (data.get("smartctl") or {}).get("messages") or [] if isinstance(m, dict)
    )
    if "standby" in messages.lower() or "sleep" in messages.lower():
        return SmartReading(None, asleep=True)
    temp = plausible_temp((data.get("temperature") or {}).get("current"))
    if temp is not None:
        return SmartReading(temp)
    # Some SATA disks report only the attribute table.
    table = ((data.get("ata_smart_attributes") or {}).get("table")) or []
    for attr_id in (194, 190):
        for row in table:
            if isinstance(row, dict) and row.get("id") == attr_id:
                raw = row.get("raw") or {}
                temp = plausible_temp(_first_int(str(raw.get("string") or "")) if raw.get("string") else raw.get("value"))
                if temp is not None:
                    return SmartReading(temp)
    nvme = (data.get("nvme_smart_health_information_log") or {}).get("temperature")
    temp = plausible_temp(nvme)
    if temp is not None:
        return SmartReading(temp)
    return SmartReading(None, error=messages.strip() or "no temperature in smartctl output")


def _first_int(text: str) -> Optional[int]:
    match = re.search(r"-?\d+", text)
    return int(match.group(0)) if match else None


def parse_smartctl_text(text: str) -> SmartReading:
    """smartctl -A text output (SATA attribute table, NVMe health log, or SCSI)."""
    lower = text.lower()
    if "standby mode" in lower or "sleep mode" in lower:
        return SmartReading(None, asleep=True)
    # SATA: ID# ATTRIBUTE_NAME FLAG VALUE WORST THRESH TYPE UPDATED WHEN_FAILED RAW_VALUE
    for attr_id in ("194", "190"):
        for line in text.splitlines():
            cols = line.split()
            if len(cols) >= 10 and cols[0] == attr_id:
                temp = plausible_temp(_first_int(" ".join(cols[9:])))
                if temp is not None:
                    return SmartReading(temp)
    # NVMe: "Temperature:                        38 Celsius"; SCSI: "Current Drive Temperature:     35 C"
    for pattern in (r"^\s*temperature:\s+(-?\d+)\s+celsius", r"^\s*current drive temperature:\s+(-?\d+)\s*c"):
        match = re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE)
        if match:
            temp = plausible_temp(match.group(1))
            if temp is not None:
                return SmartReading(temp)
    if "permission denied" in lower or "operation not permitted" in lower:
        return SmartReading(None, error="smartctl needs root")
    return SmartReading(None, error="no temperature in smartctl output")


def parse_smartctl(returncode: int, stdout: str, stderr: str) -> SmartReading:
    reading = parse_smartctl_json(stdout)
    if reading is None:
        reading = parse_smartctl_text(stdout + "\n" + stderr)
    if reading.temp_c is None and not reading.asleep and (returncode & _SMART_OPEN_FAILED):
        text = (stdout + stderr).lower()
        if "permission denied" in text or "operation not permitted" in text or "requires root" in text:
            return SmartReading(None, error="smartctl needs root")
        if "standby" in text or "sleep" in text:
            return SmartReading(None, asleep=True)
    return reading


def parse_nvme_smart_log(text: str) -> SmartReading:
    """nvme-cli "nvme smart-log": "temperature : 38 C (311 Kelvin)" or "temperature : 38°C"."""
    match = re.search(r"^\s*temperature\s*:\s*(-?\d+)", text, flags=re.IGNORECASE | re.MULTILINE)
    if match:
        temp = plausible_temp(match.group(1))
        if temp is not None:
            return SmartReading(temp)
    if "permission denied" in text.lower():
        return SmartReading(None, error="nvme smart-log needs root")
    return SmartReading(None, error="no temperature in nvme smart-log output")


__all__ = [
    "SmartReading",
    "parse_nvme_smart_log",
    "parse_smartctl",
    "parse_smartctl_json",
    "parse_smartctl_text",
    "plausible_temp",
    "whole_disk_name",
]
