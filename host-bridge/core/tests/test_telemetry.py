"""The telemetry source layer (esp_host_bridge/telemetry): fake /proc and /sys trees, fake subprocesses and clients,
real timeouts, rate resets, smartctl output from SATA and NVMe disks, and the Unraid and Home Assistant providers."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Optional, Sequence
from unittest import mock

from esp_host_bridge import hb1_v2
from esp_host_bridge import runtime as rt
from esp_host_bridge.integrations import docker as docker_mod
from esp_host_bridge.integrations import host as host_mod
from esp_host_bridge.integrations import unraid as unraid_mod
from esp_host_bridge.integrations import vms as vms_mod
from esp_host_bridge.runtime import RuntimeState
from esp_host_bridge.telemetry import Sample, Telemetry, ViewState, hostinfo
from esp_host_bridge.telemetry import core, disks, local, model, providers, workloads
from esp_host_bridge.telemetry.core import CommandResult, CommandTimeout, RateTracker, Source, run_command
from esp_host_bridge.telemetry.hostinfo import describe_host, using_host

LINUX_HOST = describe_host({}, "Linux")
HA_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")
UNRAID_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "unraid"}, "Linux")


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


PROC_STAT_1 = "cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 50 0 50 350 50 0 0 0 0 0\n"
PROC_STAT_2 = "cpu  150 0 150 750 150 0 0 0 0 0\ncpu0 75 0 75 375 75 0 0 0 0 0\n"
MEMINFO = "MemTotal:       16000000 kB\nMemFree:         1000000 kB\nMemAvailable:    4000000 kB\nBuffers: 1 kB\n"
NET_DEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 5000 10 0 0 0 0 0 0 5000 10 0 0 0 0 0 0
  eth0: {rx} 100 0 0 0 0 0 0 {tx} 100 0 0 0 0 0 0
"""
DISKSTATS = """   8       0 sda 100 0 {sda_r} 0 50 0 {sda_w} 0 0 0 0 0 0 0 0
   8       1 sda1 100 0 999999 0 50 0 999999 0 0 0 0 0 0 0 0
 259       0 nvme0n1 100 0 {nv_r} 0 50 0 {nv_w} 0 0 0 0 0 0 0 0
 259       1 nvme0n1p1 100 0 999999 0 50 0 999999 0 0 0 0 0 0 0 0
   7       0 loop0 1 0 999999 0 0 0 0 0 0 0 0 0 0 0 0
   9       1 md1 1 0 999999 0 0 0 999999 0 0 0 0 0 0 0 0
"""


class ProcParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proc = str(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cpu_needs_two_readings_then_reports_busy_share(self) -> None:
        write(self.root, "stat", PROC_STAT_1)
        source = local.ProcCpuSource(self.proc)
        self.assertTrue(source.detect().found)
        self.assertIsNone(source.sample())  # nothing to compare with yet: unknown, not 0
        write(self.root, "stat", PROC_STAT_2)
        # total +200, idle(+iowait) +100 -> 50 % busy
        self.assertAlmostEqual(source.sample(), 50.0)

    def test_mem_uptime_and_missing_files(self) -> None:
        write(self.root, "meminfo", MEMINFO)
        write(self.root, "uptime", "12345.67 9999.0\n")
        self.assertAlmostEqual(local.read_mem_percent(self.proc), 75.0)
        self.assertAlmostEqual(local.read_uptime(self.proc), 12345.67)
        empty = tempfile.mkdtemp()
        self.assertIsNone(local.read_mem_percent(empty))
        self.assertIsNone(local.read_uptime(empty))
        self.assertIsNone(local.read_cpu_times(empty))
        self.assertFalse(local.ProcMemSource(empty).detect().found)
        with self.assertRaises(RuntimeError):
            local.ProcMemSource(empty).sample()

    def test_diskstats_keeps_whole_disks_only(self) -> None:
        write(self.root, "diskstats", DISKSTATS.format(sda_r=10, sda_w=20, nv_r=30, nv_w=40))
        stats = local.read_diskstats(self.proc)
        self.assertEqual(sorted(stats), ["nvme0n1", "sda"])
        self.assertEqual(stats["nvme0n1"], (30 * 512.0, 40 * 512.0))

    def test_net_dev(self) -> None:
        write(self.root, "net/dev", NET_DEV.format(rx=1000, tx=2000))
        self.assertEqual(local.read_net_dev(self.proc)["eth0"], (1000.0, 2000.0))


class DiskNameTests(unittest.TestCase):
    def test_partitions_map_to_their_disk_and_disks_keep_their_digits(self) -> None:
        cases = {
            "/dev/nvme0n1": "nvme0n1",
            "nvme0n1p2": "nvme0n1",
            "/dev/sda3": "sda",
            "sdb": "sdb",
            "mmcblk0p1": "mmcblk0",
            "mmcblk0": "mmcblk0",
            "/dev/disk3s1s1": "disk3",
            "disk0": "disk0",
            "xvda2": "xvda",
            "md1": "md1",
        }
        for given, expected in cases.items():
            self.assertEqual(disks.whole_disk_name(given), expected, given)
        self.assertIsNone(disks.whole_disk_name(""))


SATA_TEXT = """smartctl 7.3 2022-02-28 r5338 [x86_64-linux-6.1.0] (local build)
=== START OF READ SMART DATA SECTION ===
SMART Attributes Data Structure revision number: 16
Vendor Specific SMART Attributes with Thresholds:
ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE
  1 Raw_Read_Error_Rate     0x000f   200   200   051    Pre-fail  Always       -       0
  9 Power_On_Hours          0x0032   062   062   000    Old_age   Always       -       28157
190 Airflow_Temperature_Cel 0x0022   064   052   045    Old_age   Always       -       36
194 Temperature_Celsius     0x0022   114   102   000    Old_age   Always       -       36 (Min/Max 20/48)
"""
SATA_TEXT_TEMP_NOT_FIRST = SATA_TEXT.replace("Temperature_Celsius     0x0022   114", "Temperature_Celsius     0x0022   0")
NVME_TEXT = """smartctl 7.3
=== START OF SMART DATA SECTION ===
SMART/Health Information (NVMe Log 0x02)
Critical Warning:                   0x00
Temperature:                        41 Celsius
Available Spare:                    100%
"""
SATA_JSON = json.dumps(
    {
        "smartctl": {"version": [7, 3], "exit_status": 0},
        "ata_smart_attributes": {"table": [{"id": 194, "name": "Temperature_Celsius", "flags": {"value": 34}, "raw": {"value": 158914887716, "string": "36 (Min/Max 20/48)"}}]},
    }
)
SATA_JSON_WITH_TEMP = json.dumps({"smartctl": {"exit_status": 0}, "temperature": {"current": 35}})
NVME_JSON = json.dumps({"smartctl": {"exit_status": 0}, "nvme_smart_health_information_log": {"temperature": 41}})
STANDBY_JSON = json.dumps(
    {"smartctl": {"exit_status": 2, "messages": [{"string": "Device is in STANDBY mode, exit(2)", "severity": "information"}]}}
)


class SmartctlTests(unittest.TestCase):
    def test_sata_text_reads_the_raw_value_not_the_flag(self) -> None:
        # The old parser took the "0" of "0x0022" as 0 °C.
        self.assertEqual(disks.parse_smartctl(0, SATA_TEXT, "").temp_c, 36.0)
        self.assertEqual(disks.parse_smartctl(0, SATA_TEXT_TEMP_NOT_FIRST, "").temp_c, 36.0)

    def test_nvme_text(self) -> None:
        self.assertEqual(disks.parse_smartctl(0, NVME_TEXT, "").temp_c, 41.0)

    def test_json_forms(self) -> None:
        self.assertEqual(disks.parse_smartctl(0, SATA_JSON, "").temp_c, 36.0)
        self.assertEqual(disks.parse_smartctl(0, SATA_JSON_WITH_TEMP, "").temp_c, 35.0)
        self.assertEqual(disks.parse_smartctl(0, NVME_JSON, "").temp_c, 41.0)

    def test_standby_is_asleep_not_zero(self) -> None:
        reading = disks.parse_smartctl(2, STANDBY_JSON, "")
        self.assertTrue(reading.asleep)
        self.assertIsNone(reading.temp_c)
        self.assertTrue(disks.parse_smartctl(2, "Device is in STANDBY mode, exit(2)\n", "").asleep)

    def test_permission_denied(self) -> None:
        reading = disks.parse_smartctl(2, "", "Smartctl open device: /dev/sda failed: Permission denied")
        self.assertEqual(reading.error, "smartctl needs root")

    def test_nvme_cli(self) -> None:
        self.assertEqual(disks.parse_nvme_smart_log("temperature                             : 38 C (311 Kelvin)\n").temp_c, 38.0)


class FakeRunner:
    def __init__(self, answers: dict[str, CommandResult]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> CommandResult:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, result in self.answers.items():
            if needle in joined:
                return result
        return CommandResult(1, "", "unexpected command")


class DiskTempSourceTests(unittest.TestCase):
    def _source(self, hint: Optional[str], runner: FakeRunner, default: Optional[str] = "sda", sys_root: str = "/nonexistent"):
        return local.DiskTempSource(
            hint, lambda: default, sys_root=sys_root, which=lambda name: f"/usr/sbin/{name}" if name == "smartctl" else None, runner=runner
        )

    def test_smartctl_runs_with_standby_on_the_chosen_disk_only(self) -> None:
        runner = FakeRunner({"/dev/nvme0n1": CommandResult(0, NVME_JSON, "")})
        source = self._source("/dev/nvme0n1p1", runner)
        self.assertEqual(source.sample(), {"c": 41.0, "device": "nvme0n1"})
        self.assertEqual(runner.calls, [["/usr/sbin/smartctl", "-n", "standby", "-A", "-j", "/dev/nvme0n1"]])

    def test_sleeping_disk_stays_asleep_and_reads_unknown(self) -> None:
        runner = FakeRunner({"/dev/sda": CommandResult(2, STANDBY_JSON, "")})
        value = self._source(None, runner).sample()
        self.assertIsNone(value["c"])
        self.assertTrue(value["asleep"])

    def test_failure_names_the_disk_and_never_reads_another(self) -> None:
        runner = FakeRunner({"/dev/sdb": CommandResult(2, "", "Permission denied")})
        with self.assertRaisesRegex(RuntimeError, "sdb: smartctl needs root"):
            self._source("sdb", runner).sample()
        self.assertEqual(len(runner.calls), 1)

    def test_kernel_hwmon_first(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            write(Path(td), "block/sda/device/hwmon/hwmon3/temp1_input", "34000\n")
            runner = FakeRunner({})
            source = self._source(None, runner, sys_root=td)
            self.assertEqual(source.sample(), {"c": 34.0, "device": "sda"})
            self.assertEqual(runner.calls, [])
            self.assertTrue(source.detect().found)

    def test_no_tool_and_no_hwmon_is_reported_plainly(self) -> None:
        source = local.DiskTempSource(None, lambda: "sda", sys_root="/nonexistent", which=lambda name: None)
        detection = source.detect()
        self.assertFalse(detection.found)
        self.assertIn("smartctl is not installed", detection.detail)


class RunCommandTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "process groups")
    def test_timeout_kills_the_whole_group(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pidfile = Path(td) / "pid"
            script = f"sleep 30 & echo $! > {pidfile}; wait"
            started = time.monotonic()
            with self.assertRaises(CommandTimeout):
                run_command(["/bin/sh", "-c", script], 0.5)
            self.assertLess(time.monotonic() - started, 5.0)
            pid = int(pidfile.read_text().strip())
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, "the grandchild sleep survived the timeout")

    def test_output_and_exit_code(self) -> None:
        result = run_command([sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"], 10.0)
        self.assertEqual((result.returncode, result.stdout.strip()), (3, "hi"))


class RateTrackerTests(unittest.TestCase):
    def test_rates_reset_on_key_change_wrap_and_same_moment(self) -> None:
        tracker = RateTracker()
        self.assertIsNone(tracker.update("eth0", (1000, 2000), 10.0))
        self.assertEqual(tracker.update("eth0", (3000, 2500), 12.0), (1000.0, 250.0))
        # Same moment again (the old refresh frame re-polled with the same "now"): no 0 rate, base kept.
        self.assertIsNone(tracker.update("eth0", (3100, 2600), 12.0))
        self.assertEqual(tracker.update("eth0", (5000, 4500), 14.0), (1000.0, 1000.0))
        # Another interface: its counters are not comparable with the old ones.
        self.assertIsNone(tracker.update("wlan0", (10, 10), 15.0))
        self.assertEqual(tracker.update("wlan0", (20, 30), 16.0), (10.0, 20.0))
        # A counter that went backwards (driver reload, wrap): unknown, then rates from the new base.
        self.assertIsNone(tracker.update("wlan0", (5, 5), 17.0))
        self.assertEqual(tracker.update("wlan0", (15, 5), 18.0), (10.0, 0.0))


class NetAndDiskIoTests(unittest.TestCase):
    def test_interface_switch_starts_rates_again(self) -> None:
        clock = FakeClock()
        stats = {"eth0": (0.0, 0.0), "wlan0": (0.0, 0.0)}
        up = {"eth0": True, "wlan0": True}
        source = local.NetSource(lambda: dict(stats), "fake", None, is_up=lambda n: up.get(n), routable=lambda n: n == "eth0", clock=clock)
        self.assertEqual(source.sample(), {"iface": "eth0", "rx_kbps": None, "tx_kbps": None})
        clock.t += 1.0
        stats["eth0"] = (1000.0, 500.0)
        self.assertEqual(source.sample(), {"iface": "eth0", "rx_kbps": 8.0, "tx_kbps": 4.0})
        # eth0 goes down: the auto pick moves on and does not compare wlan0's counters with eth0's.
        up["eth0"] = False
        clock.t += 1.0
        stats["wlan0"] = (99999.0, 99999.0)
        self.assertEqual(source.sample(), {"iface": "wlan0", "rx_kbps": None, "tx_kbps": None})

    def test_chosen_interface_missing_falls_back_and_says_so(self) -> None:
        source = local.NetSource(lambda: {"eth0": (1.0, 1.0)}, "fake", "en13", is_up=lambda n: True, routable=lambda n: True)
        self.assertIn("en13 is not present; using eth0", source.detect().detail)
        value = source.sample()
        self.assertEqual((value["iface"], value["note"]), ("eth0", "chosen en13 is not present"))

    def test_chosen_disk_without_counters_falls_back_and_says_so(self) -> None:
        source = local.DiskIoSource(lambda: {"disk0": (5.0, 5.0), "disk4": (1.0, 1.0)}, "fake", "/dev/disk3")
        value = source.sample()
        self.assertEqual((value["disk"], value["note"]), ("disk0", "chosen disk3 has no counters"))

    def test_disk_io_picks_the_busiest_disk_and_keeps_it(self) -> None:
        clock = FakeClock()
        stats = {"sda": (1e6, 1e6), "nvme0n1": (9e9, 9e9)}  # sda: the small flash drive
        source = local.DiskIoSource(lambda: dict(stats), "fake", None, clock=clock)
        self.assertEqual(source.sample()["disk"], "nvme0n1")
        stats["sda"] = (9e12, 9e12)
        clock.t += 1.0
        self.assertEqual(source.sample()["disk"], "nvme0n1")

    def test_disk_io_honours_a_partition_hint(self) -> None:
        source = local.DiskIoSource(lambda: {"sda": (0.0, 0.0), "nvme0n1": (1.0, 1.0)}, "fake", "/dev/nvme0n1p2")
        self.assertEqual(source.sample()["disk"], "nvme0n1")


class CpuTempTests(unittest.TestCase):
    SENSORS = [("acpitz", "", 27.8), ("coretemp", "core 0", 50.0), ("coretemp", "package id 0", 55.0), ("nvme", "composite", 40.0)]
    ZONES = [("/sys/class/thermal/thermal_zone0", "acpitz", 27.8), ("/sys/class/thermal/thermal_zone1", "x86_pkg_temp", 54.0)]

    def _source(self, hint: Optional[str] = None, sensors=None, zones=None, macmon=None) -> local.CpuTempSource:
        return local.CpuTempSource(
            hint,
            psutil_sensors=lambda: list(self.SENSORS if sensors is None else sensors),
            zones=lambda: list(self.ZONES if zones is None else zones),
            macmon=macmon,
        )

    def test_auto_prefers_the_package_sensor(self) -> None:
        self.assertEqual(self._source().sample(), {"c": 55.0, "sensor": "psutil:coretemp:package id 0"})

    def test_chosen_sensor_in_every_saved_form(self) -> None:
        for hint in ("psutil:coretemp:core 0", "coretemp:core 0", "core 0", "PSUTIL:CORETEMP:CORE 0"):
            self.assertEqual(self._source(hint).sample(), {"c": 50.0, "sensor": "psutil:coretemp:core 0"}, hint)
        self.assertEqual(
            self._source("/sys/class/thermal/thermal_zone1/").sample(),
            {"c": 54.0, "sensor": "/sys/class/thermal/thermal_zone1"},
        )

    def test_missing_chosen_sensor_is_unknown_never_another(self) -> None:
        source = self._source("psutil:k10temp:tctl")
        self.assertFalse(source.detect().found)
        with self.assertRaisesRegex(RuntimeError, "not found"):
            source.sample()
        self.assertFalse(self._source("macmon:cpu_temp").detect().found)  # chosen macmon on a host without it

    def test_non_cpu_sensors_are_never_reported_as_cpu(self) -> None:
        source = self._source(sensors=[("acpitz", "", 27.8), ("nvme", "composite", 40.0)], zones=[("/sys/class/thermal/thermal_zone0", "acpitz", 27.8)])
        self.assertFalse(source.detect().found)
        self.assertIsNone(source.sample())

    def test_macmon_first_on_a_mac_and_stale_macmon_is_unknown(self) -> None:
        reading = {"value": 48.5}
        source = self._source(sensors=[], zones=[], macmon=lambda: reading["value"])
        self.assertEqual(source.sample(), {"c": 48.5, "sensor": "macmon:cpu_temp"})
        reading["value"] = None
        self.assertIsNone(source.sample())
        chosen = self._source("macmon:cpu_temp", sensors=[], zones=[], macmon=lambda: 47.0)
        self.assertEqual(chosen.sample(), {"c": 47.0, "sensor": "macmon:cpu_temp"})


class ScriptedSource(Source):
    def __init__(self, key: str, values: list[Any], interval: float = 1.0) -> None:
        self.key = key
        self.source_id = f"scripted:{key}"
        self.values = list(values)
        self.interval = interval
        self.calls = 0

    def sample(self) -> Any:
        self.calls += 1
        value = self.values.pop(0) if self.values else None
        if isinstance(value, Exception):
            raise value
        return value


class RunnerTests(unittest.TestCase):
    def test_values_go_stale_and_errors_are_kept_apart(self) -> None:
        clock = FakeClock()
        source = ScriptedSource("cpu_pct", [12.5, RuntimeError("boom")])
        telemetry = Telemetry([source], clock=clock)
        telemetry.run_once()
        self.assertEqual(telemetry.value("cpu_pct"), 12.5)
        clock.t += source.stale_after + 0.1
        self.assertIsNone(telemetry.value("cpu_pct"))
        telemetry.run_once()
        sample = telemetry.store.sample("cpu_pct")
        self.assertIsNone(sample.value)
        self.assertEqual(sample.error, "boom")
        self.assertEqual(telemetry.failures("cpu_pct"), 1)
        row = telemetry.report()[0]
        self.assertEqual((row["key"], row["error"], row["failures"]), ("cpu_pct", "boom", 1))

    def test_failures_back_off_up_to_six_times(self) -> None:
        source = ScriptedSource("x", [], interval=5.0)
        self.assertEqual([source.next_interval(ViewState(), n) for n in (0, 1, 2, 3)], [5.0, 10.0, 20.0, 30.0])

    def test_a_hung_source_holds_up_no_other(self) -> None:
        release = threading.Event()

        class Hung(Source):
            key, source_id, interval = "hung", "hung", 0.1

            def sample(self) -> Any:
                release.wait(10)
                return 1

        quick = ScriptedSource("quick", [1, 2, 3, 4, 5, 6, 7, 8], interval=0.1)
        telemetry = Telemetry([Hung(), quick])
        telemetry.start()
        try:
            deadline = time.monotonic() + 3.0
            while quick.calls < 3 and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertGreaterEqual(quick.calls, 3)
            self.assertIsNone(telemetry.store.sample("hung"))
        finally:
            release.set()
            telemetry.stop()

    def test_poll_soon_samples_at_once(self) -> None:
        slow = ScriptedSource("containers", [[], [], []], interval=60.0)
        telemetry = Telemetry([slow])
        telemetry.start()
        try:
            deadline = time.monotonic() + 2.0
            while slow.calls < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            telemetry.poll_soon(["containers"])
            deadline = time.monotonic() + 2.0
            while slow.calls < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(slow.calls, 2)
        finally:
            telemetry.stop()


VIRSH_LIST = """ Id   Name            State
---------------------------------------
 1    Windows 11      running
 -    ubuntu server   shut off
 3    mac-vm          paused
"""
DOMINFO = "Id:             1\nName:           Windows 11\nUUID:           abc-123\nCPU(s):         4\nMax memory:     8388608 KiB\n"


class WorkloadTests(unittest.TestCase):
    def test_virsh_one_list_per_poll_and_dominfo_only_when_needed(self) -> None:
        clock = FakeClock()
        runner = FakeRunner({"list --all": CommandResult(0, VIRSH_LIST, ""), "dominfo": CommandResult(0, DOMINFO, "")})
        source = workloads.VirshSource("virsh", "qemu:///system", 10.0, 2.0, runner=runner, resolve=lambda b: "/usr/bin/virsh", clock=clock)
        vms = source.sample()
        self.assertEqual([(v.name, v.state) for v in vms], [("Windows 11", "running"), ("ubuntu server", "shutoff"), ("mac-vm", "paused")])
        self.assertEqual((vms[0].vcpus, vms[0].mem_mib), (4, 8192))
        self.assertEqual(len(runner.calls), 4)  # list + 3 dominfo
        source.sample()
        self.assertEqual(len(runner.calls), 5)  # list only
        self.assertIn(["/usr/bin/virsh", "-c", "qemu:///system", "list", "--all"], runner.calls)

    def test_virsh_uri_is_found_once(self) -> None:
        runner = FakeRunner({"qemu:///system list": CommandResult(0, VIRSH_LIST, ""), "dominfo": CommandResult(0, DOMINFO, "")})
        runner.answers["virsh list"] = CommandResult(0, " Id Name State\n----\n", "")
        source = workloads.VirshSource("virsh", None, 10.0, 2.0, runner=runner, resolve=lambda b: "virsh")
        self.assertEqual(len(source.sample()), 3)
        lists = [c for c in runner.calls if "list" in c]
        source.sample()
        self.assertEqual(len([c for c in runner.calls if "list" in c]) - len(lists), 1)
        self.assertEqual(source.uri, "qemu:///system")

    def test_no_virsh_is_not_available_rather_than_zero_vms(self) -> None:
        source = workloads.VirshSource("virsh", None, 10.0, 2.0, resolve=lambda b: None)
        detection = source.detect()
        self.assertFalse(detection.found)
        self.assertIn("not installed", detection.detail)
        telemetry = Telemetry([source])
        telemetry.run_once()
        status = vms_mod.poll(mock.Mock(args=argparse.Namespace(), state=RuntimeState(telemetry=telemetry), host=LINUX_HOST))
        self.assertTrue(status["enabled"])
        self.assertFalse(status["health"]["available"])
        self.assertIn("not installed", status["health"]["last_error"])

    def test_paused_container_is_not_running_anywhere(self) -> None:
        rows = [
            {"Id": "1", "Names": ["/web"], "State": "running", "Status": "Up 3 days (unhealthy)"},
            {"Id": "2", "Names": ["/db"], "State": "paused", "Status": "Up 3 days (Paused)"},
            {"Id": "3", "Names": ["/job"], "State": "exited", "Status": "Exited (0) 2 hours ago"},
        ]
        containers = [model.container_from_engine(r) for r in rows]
        self.assertEqual(model.container_counts(containers), {"running": 1, "stopped": 2, "unhealthy": 1})
        items = [c.as_item() for c in containers]
        self.assertEqual(docker_mod.compact_containers(items), "web|up;db|down;job|down")
        self.assertEqual([r.running for r in hb1_v2.docker_rows(items)], [True, False, False])

    def test_vm_states_agree_between_versions(self) -> None:
        for words, v2, v1 in (
            ("running", "running", "running"),
            ("in shutdown", "running", "running"),
            ("shut off", "shutoff", "stopped"),
            ("SHUTOFF", "shutoff", "stopped"),
            ("crashed", "crashed", "stopped"),
            ("pmsuspended", "paused", "paused"),
            ("PAUSED", "paused", "paused"),
        ):
            self.assertEqual(model.vm_state(words), v2, words)
            self.assertEqual(hb1_v2.classify_vm_state_v2(words)[0], v2, words)
            self.assertEqual(vms_mod.classify_vm_state(words)[0], v1, words)


UNRAID_BUNDLE = {
    "docker": {"containers": [{"id": "c1", "names": ["/plex"], "state": "RUNNING", "status": "Up 2 days"}]},
    "vms": {"domain": [{"id": "v1", "uuid": "u1", "name": "Home Assistant", "state": "SHUTOFF"}]},
    "array": {"disks": [{"name": "disk1", "temp": 33}, {"name": "disk2", "temp": 39}]},
}


class ProviderTests(unittest.TestCase):
    def _args(self, **extra: Any) -> argparse.Namespace:
        base = dict(timeout=2.0, iface=None, disk_device=None, disk_temp_device=None, cpu_temp_sensor=None,
                    docker_socket="/nonexistent.sock", docker_interval=5.0, vm_interval=10.0,
                    virsh_binary="/nonexistent/virsh", virsh_uri=None)
        base.update(extra)
        return argparse.Namespace(**base)

    def _proc(self) -> str:
        td = tempfile.mkdtemp()
        root = Path(td)
        write(root, "stat", PROC_STAT_1)
        write(root, "meminfo", MEMINFO)
        write(root, "uptime", "100.0 50.0\n")
        write(root, "net/dev", NET_DEV.format(rx=0, tx=0))
        write(root, "diskstats", DISKSTATS.format(sda_r=1, sda_w=1, nv_r=1, nv_w=1))
        return td

    def test_host_description(self) -> None:
        self.assertEqual(hostinfo.describe_host({}, "Darwin").platform, "macos")
        self.assertEqual(hostinfo.describe_host({}, "Linux").platform, "linux")
        self.assertEqual(hostinfo.describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "unraid"}, "Linux").platform, "unraid")
        self.assertEqual(hostinfo.describe_host({"SUPERVISOR_TOKEN": "x"}, "Linux").platform, "homeassistant")
        ha = hostinfo.describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")
        self.assertEqual(hostinfo.power_config_overrides(ha), {"host_cmd_use_sudo": False, "shutdown_cmd": "", "restart_cmd": ""})
        self.assertEqual(hostinfo.power_config_overrides(hostinfo.describe_host({}, "Linux")), {})

    def test_the_platform_is_the_only_answer(self) -> None:
        # HB1 MODE, the web page's words and the power defaults' os all follow HostDescription.platform.
        cases = [
            ({}, "Linux", "linux", "LINUX", "Linux"),
            ({}, "Darwin", "macos", "MACOS", "macOS"),
            ({"ESP_HOST_BRIDGE_PLATFORM_MODE": "unraid"}, "Linux", "unraid", "UNRAID", "Unraid"),
            ({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux", "homeassistant", "HOMEASSISTANT", "Home Assistant"),
            ({}, "Windows", "other", "GENERIC", "Standalone"),
        ]
        for env, system, platform_word, mode, label in cases:
            host = hostinfo.describe_host(env, system)
            self.assertEqual(host.platform, platform_word)
            self.assertEqual(hostinfo.hb1_mode(host), mode)
            self.assertEqual(hostinfo.platform_label(host.platform), label)
            self.assertEqual(hostinfo.power_command_defaults(host)["os"], platform_word)
            with hostinfo.using_host(host):
                self.assertIs(hostinfo.current_host(), host)
                self.assertEqual(rt.hb1_sys_fields({})["MODE"], mode)
                runner = rt.RunnerManager(Path("esp_host_bridge.py"), sys.executable)
                self.assertEqual(runner.status()["platform_mode"], platform_word)
        self.assertEqual(hostinfo.platform_label("host"), "Standalone")  # what older Host Bridges reported

    def test_only_hostinfo_decides_the_platform(self) -> None:
        # The environment variable, the Supervisor token and platform.system() are read in telemetry/hostinfo.py only.
        package = Path(rt.__file__).resolve().parent
        readers = ("platform.system()", "ESP_HOST_BRIDGE_PLATFORM_MODE", "container_environment/SUPERVISOR_TOKEN",
                   'environ.get("SUPERVISOR_TOKEN"')
        offenders = [
            f"{path.relative_to(package)}: {needle}"
            for path in sorted(package.rglob("*.py"))
            if path.name != "hostinfo.py"
            for needle in readers
            if needle in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(offenders, [])

    def test_linux_provider_reads_fake_proc_into_the_host_integration(self) -> None:
        host = hostinfo.HostDescription("linux", "linux", "", False, proc_root=self._proc())
        sources, rejected, unraid_ok = providers.build_sources(self._args(), host)
        self.assertIsNone(unraid_ok)
        ids = {s.key: s.source_id for s in sources}
        self.assertTrue(ids["cpu_pct"].startswith("procfs:"))
        telemetry = Telemetry([s for s in sources if s.key in ("cpu_pct", "mem_pct", "uptime_s", "net", "disk_io")])
        telemetry.run_once()
        metrics = host_mod.poll(mock.Mock(args=self._args(), state=RuntimeState(telemetry=telemetry)))["metrics"]
        self.assertAlmostEqual(metrics["mem_pct"], 75.0)
        self.assertEqual(metrics["uptime_s"], 100.0)
        self.assertEqual(metrics["active_iface"], "eth0")
        self.assertIn("cpu_pct", metrics["unknown"])  # one reading: no CPU share yet
        self.assertIn("rx_kbps", metrics["unknown"])

    def test_unraid_api_first_then_local_fallback(self) -> None:
        host = hostinfo.HostDescription("unraid", "linux", "unraid", False, proc_root=self._proc())
        answers: list[Any] = [UNRAID_BUNDLE, RuntimeError("connection refused")]

        def client(url: str, key: str, timeout: float) -> dict:
            value = answers.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

        args = self._args(enable_unraid_api=True, unraid_api_url="http://127.0.0.1/graphql", unraid_api_key="k", unraid_api_interval=5.0)
        sources, _rejected, unraid_ok = providers.build_sources(args, host, unraid_client=client)
        docker_src = next(s for s in sources if s.key == "containers")
        self.assertTrue(docker_src.enabled())  # before the API has answered, the local socket stands in
        telemetry = Telemetry(sources, unraid_ok=unraid_ok)
        telemetry.run_once(["unraid"])
        self.assertTrue(unraid_ok())
        self.assertFalse(docker_src.enabled())
        state = RuntimeState(telemetry=telemetry)
        ctx = mock.Mock(args=args, state=state, host=LINUX_HOST)
        docker_status = docker_mod.poll(ctx)
        self.assertEqual([i["name"] for i in docker_status["items"]], ["plex"])
        self.assertEqual(docker_status["health"]["source"], "unraid_graphql")
        self.assertEqual(vms_mod.poll(ctx)["items"][0]["state"], "shutoff")
        self.assertEqual(host_mod.poll(ctx)["metrics"]["disk_temp_c"], 39.0)  # hottest array disk, no smartctl
        self.assertTrue(unraid_mod.poll(ctx)["health"]["available"])
        telemetry.run_once(["unraid"])  # the API stops answering
        self.assertFalse(unraid_ok())
        self.assertTrue(docker_src.enabled())
        self.assertNotEqual(docker_mod.poll(ctx)["health"]["source"], "unraid_graphql")
        self.assertFalse(unraid_mod.poll(ctx)["health"]["available"])

    def test_homeassistant_lists_come_from_the_supervisor(self) -> None:
        host = hostinfo.HostDescription("homeassistant", "linux", "homeassistant", True, proc_root=self._proc())
        addons = [
            {"slug": "core_mosquitto", "name": "Mosquitto broker", "state": "started", "update_available": True},
            {"slug": "esp_host_bridge", "name": "ESP Host Bridge", "state": "started"},
            {"slug": "a0d7b954_vscode", "name": "Studio Code Server", "state": "stopped"},
        ]
        sources, _r, _u = providers.build_sources(
            self._args(), host, addons_client=lambda t: addons, ha_integrations_client=lambda t: {"mqtt": 12, "sun": 1},
            ha_label=lambda slug: slug.upper(), ha_self_slug="esp_host_bridge",
        )
        telemetry = Telemetry(sources)
        telemetry.run_once(["containers", "vms"])
        ctx = mock.Mock(args=self._args(), state=RuntimeState(telemetry=telemetry), host=HA_HOST)
        docker_status = docker_mod.poll(ctx)
        self.assertEqual([(i["name"], i["running"], i["status"]) for i in docker_status["items"]],
                         [("Mosquitto broker", True, "running issue"), ("Studio Code Server", False, "stopped")])
        self.assertTrue(docker_status["api_ok"])
        vm_items = vms_mod.poll(ctx)["items"]
        self.assertEqual([(i["name"], i["state_label"]) for i in vm_items], [("MQTT", "12 entities"), ("SUN", "1 entity")])

    def test_disabled_polling_reports_disabled(self) -> None:
        host = hostinfo.HostDescription("linux", "linux", "", False, proc_root=self._proc())
        args = self._args(disable_docker_polling=True)
        sources, _r, _u = providers.build_sources(args, host)
        docker_src = next(s for s in sources if s.key == "containers")
        self.assertFalse(docker_src.enabled())
        status = docker_mod.poll(mock.Mock(args=args, state=RuntimeState(telemetry=Telemetry(sources)), host=LINUX_HOST))
        self.assertFalse(status["enabled"])
        self.assertEqual(status["items"], [])

    def test_workload_interval_follows_the_display(self) -> None:
        source = workloads.DockerEngineSource("/x.sock", 5.0, 2.0)
        self.assertEqual(source.next_interval(ViewState("HOME", False), 0), 5.0)
        self.assertEqual(source.next_interval(ViewState("DOCKER", False), 0), 2.5)
        self.assertEqual(source.next_interval(ViewState("HOME", True), 0), 15.0)


if __name__ == "__main__":
    unittest.main()
