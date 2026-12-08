"""HB1 version 2 (contracts/hb1/README.md "Version 2") and the agent's separate jobs (agent_link.py).

The v2 vectors in contracts/hb1/vectors/frames.json are built and read exactly; the version switch, the version 2
cadence (fake clock), command answers, a slow command beside the frames, and the unchanged version 1 rotation.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from esp_host_bridge import hb1_v2
from esp_host_bridge import runtime as rt
from esp_host_bridge.agent_link import AgentLoop, DisplayLink, FrameSender, LinkConnection, LinkPort, LinkReader, Snapshot
from esp_host_bridge.integrations import CommandOutcome
from esp_host_bridge.integrations import docker as docker_mod
from esp_host_bridge.integrations import host as host_mod
from esp_host_bridge.runtime import DisplayCommandSettings, RunnerManager, RuntimeState, build_status_line, parse_hb1_line
from esp_host_bridge.telemetry.hostinfo import describe_host, using_host

LINUX_HOST = describe_host({}, "Linux")
HA_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")
UNRAID_HOST = describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "unraid"}, "Linux")


def setUpModule() -> None:
    # Every test here runs on a plain Linux host unless it says otherwise with using_host(...).
    global _HOST_CM
    _HOST_CM = using_host(LINUX_HOST)
    _HOST_CM.__enter__()


def tearDownModule() -> None:
    _HOST_CM.__exit__(None, None, None)

REPO = Path(__file__).resolve().parents[3]
FRAMES = REPO / "contracts" / "hb1" / "vectors" / "frames.json"


def _vectors() -> dict:
    return json.loads(FRAMES.read_text(encoding="utf-8"))


def _v2(name: str) -> dict:
    return next(case for case in _vectors()["v2"] if case["name"] == name)


def _parse_case(name: str) -> dict:
    return next(case for case in _vectors()["parse"] if case["name"] == name)


def _b64(value: str) -> str:
    return base64.b64decode(value, validate=True).decode("utf-8") if value else ""


def _fields(line: str) -> dict:
    parsed = parse_hb1_line(line)
    assert parsed is not None, line
    return parsed[1]


def _count(text: str) -> int:
    return int(text) if text else -1


def _read_dock(value: str) -> list[dict]:
    rows = []
    for item in value.split(";") if value else []:
        name, running, status = item.split(",")
        rows.append({"name": _b64(name), "running": running == "1", "status": _b64(status)})
    return rows


def _read_vms(value: str) -> list[dict]:
    rows = []
    for item in value.split(";") if value else []:
        name, state, vcpus, mem, label = item.split(",")
        rows.append({"name": _b64(name), "state": state, "vcpus": _count(vcpus), "mem_mib": _count(mem), "label": _b64(label)})
    return rows


# Integration items as the Docker integration and virsh deliver them, in an order the sort must fix.
DOCKER_ITEMS = [
    {"name": "a;b=c|d", "State": "exited", "Status": "Exited (0) 2 hours ago"},
    {"Names": ["/nginx"], "State": "running", "Status": "Up 3 days"},
    {"name": "db/primary", "State": "running", "Status": "Up 3 days (healthy)"},
]
VM_ITEMS = [
    {"name": "truenas", "state": "shut off", "vcpus": 2, "max_mem_mib": 16384},
    {"name": "win11", "state": "running", "vcpus": 4, "max_mem_mib": 8192},
    {"name": "old", "state": "shut off", "vcpus": 0, "max_mem_mib": 1024},
    {"name": "ubuntu/dev", "state": "paused", "vcpus": 2, "max_mem_mib": 4096},
]


class FakeSerial:
    """A serial port in memory: lines fed in are read by the reader; everything written is kept."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._incoming = b""
        self.written = b""

    def feed(self, text: str) -> None:
        with self._lock:
            self._incoming += text.encode("utf-8")

    @property
    def in_waiting(self) -> int:
        with self._lock:
            return len(self._incoming)

    def read(self, n: int) -> bytes:
        with self._lock:
            data, self._incoming = self._incoming[:n], self._incoming[n:]
            return data

    def write(self, data: bytes) -> None:
        with self._lock:
            self.written += data

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None

    def lines(self) -> list[str]:
        with self._lock:
            return self.written.decode("utf-8").split("\n")[:-1]


class StubPoller:
    def __init__(self, data: dict) -> None:
        self.snapshot = Snapshot(1, data)

    def latest(self) -> Snapshot:
        return self.snapshot

    def poll_soon(self) -> None:
        return None


def _wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _polled() -> dict:
    return {
        "host": {
            "enabled": True,
            "metrics": {
                "cpu_pct": 12.3,
                "mem_pct": 67.8,
                "uptime_s": 1234,
                "cpu_temp_c": 45.6,
                "cpu_temp_available": True,
                "disk_temp_available": True,
                "active_iface": "en13",
                "rx_kbps": 10,
                "tx_kbps": 20,
                "disk_temp_c": 51.2,
                "disk_usage_pct": 73.4,
                "unknown": [],
            },
        },
        "docker": {"enabled": True, "items": DOCKER_ITEMS, "counts": {"running": 2, "stopped": 1, "unhealthy": 0},
                   "compact": "nginx|up;db/primary|up"},
        "vms": {"enabled": True, "items": VM_ITEMS, "counts": {"running": 1, "stopped": 2, "paused": 1, "other": 0},
                "compact": "win11|running|4|8192|Running"},
    }


class PatchedHost(unittest.TestCase):
    """Fixes the host's name and addresses so frames are the same on every machine."""

    def setUp(self) -> None:
        for target, value in (
            ("esp_host_bridge.runtime.HOST_NAME_USB", "host-a"),
            ("esp_host_bridge.runtime.SUPERVISOR_TOKEN", ""),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, value in (
            ("esp_host_bridge.runtime._iface_ipv4_address", ""),
            ("esp_host_bridge.runtime._iface_mac_address", ""),
            ("esp_host_bridge.runtime.poll_integrations", _polled()),
        ):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def snapshot_data(self, state: RuntimeState) -> dict:
        data = rt.poll_runtime_snapshot(argparse.Namespace(), state, now=100.0)
        data["host_ip"] = ""
        return data


@unittest.skipUnless(FRAMES.is_file(), "contract vectors not in this tree")
class V2VectorTests(PatchedHost):
    def test_hello_v2_vector(self) -> None:
        case = _v2("hello_v2")
        state = RuntimeState(hb1_session_id="7F3A21C0", hb1_proto_seen=True)
        fields = hb1_v2.hello_fields({"POWER": "RUNNING"}, state, host_ip="", now=1796400000, tz_minutes=-360)
        self.assertEqual(hb1_v2.build_frame("HELLO", fields, state), case["line"] + "\n")
        parsed = _fields(case["line"])
        self.assertEqual(int(parsed["PROTO"]), case["expect"]["proto"])
        self.assertEqual(int(parsed["TIME"]), case["expect"]["time"])
        self.assertEqual(int(parsed["TZ"]), case["expect"]["tz_minutes"])

    def test_hello_tz_is_the_hosts_local_offset(self) -> None:
        old = os.environ.get("TZ")
        os.environ["TZ"] = "CST6CDT"
        time.tzset()
        try:
            self.assertEqual(hb1_v2.local_utc_offset_minutes(1796400000), -360)  # December: standard time
            self.assertEqual(hb1_v2.local_utc_offset_minutes(1783000000), -300)  # July: daylight saving time
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_hello_change_ignores_the_clock(self) -> None:
        state = RuntimeState(hb1_proto_seen=True)
        a = hb1_v2.hello_fields({"POWER": "RUNNING"}, state, host_ip="", now=1000, tz_minutes=0)
        b = hb1_v2.hello_fields({"POWER": "RUNNING"}, state, host_ip="", now=1001, tz_minutes=0)
        c = hb1_v2.hello_fields({"POWER": "RESTARTING"}, state, host_ip="", now=1001, tz_minutes=0)
        self.assertEqual(hb1_v2.hello_change_key(a), hb1_v2.hello_change_key(b))
        self.assertNotEqual(hb1_v2.hello_change_key(a), hb1_v2.hello_change_key(c))

    def test_work_v2_vector_from_integration_items(self) -> None:
        case = _v2("work_v2")
        state = RuntimeState(hb1_seq=2)
        status = {"docker": {"enabled": True, "items": DOCKER_ITEMS}, "vms": {"enabled": True, "items": VM_ITEMS}}
        line = hb1_v2.build_frame("WORK", hb1_v2.work_fields_from_status(status), state)
        self.assertEqual(line, case["line"] + "\n")
        fields = _fields(case["line"])
        self.assertEqual(_read_dock(fields["DOCK"]), case["expect"]["docker"])
        self.assertEqual(_read_vms(fields["VMS"]), case["expect"]["vms"])

    def test_work_v2_empty_vector(self) -> None:
        case = _v2("work_v2_empty")
        state = RuntimeState(hb1_seq=3)
        status = {"docker": {"enabled": True, "items": []}, "vms": {"enabled": False, "items": VM_ITEMS}}
        self.assertEqual(hb1_v2.build_frame("WORK", hb1_v2.work_fields_from_status(status), state), case["line"] + "\n")
        fields = _fields(case["line"])
        self.assertEqual(_read_dock(fields["DOCK"]), case["expect"]["docker"])
        self.assertEqual(fields["VMSEN"] == "1", case["expect"]["vms_enabled"])

    def test_ack_vectors(self) -> None:
        for name in ("ack_ok", "ack_refused"):
            with self.subTest(name):
                case = _v2(name)
                expect = case["expect"]
                self.assertEqual(hb1_v2.build_ack_line(expect["id"], expect["ok"], expect["msg"]), case["line"] + "\n")

    def test_cmd_vectors(self) -> None:
        for name in ("cmd_docker_stop", "cmd_shutdown"):
            with self.subTest(name):
                case = _v2(name)
                command = hb1_v2.parse_cmd(_fields(case["line"]))
                assert command is not None
                self.assertEqual(
                    (command.cmd_id, command.verb, command.target, command.error),
                    (case["expect"]["id"], case["expect"]["verb"], case["expect"]["target"], ""),
                )
        self.assertEqual(hb1_v2.parse_cmd(_fields(_v2("cmd_docker_stop")["line"])).legacy_form(), "docker_stop:db/primary")

    def test_net_vectors(self) -> None:
        for name in ("net_connected", "net_disconnected", "net_off"):
            with self.subTest(name):
                case = _v2(name)
                net = hb1_v2.parse_net(_fields(case["line"]))
                assert net is not None
                got = hb1_v2.net_as_dict(net)
                for key, value in case["expect"].items():
                    self.assertEqual(got[key], value, key)

    def test_dev_and_cfg_from_display(self) -> None:
        dev = _fields(_parse_case("dev_from_display")["line"])
        self.assertEqual(hb1_v2.proto_of_dev(dev), 2)
        self.assertEqual(hb1_v2.rx_max_of_dev(dev), 4096)
        cfg = hb1_v2.settings_of_cfg(_fields(_parse_case("cfg_from_display")["line"]))
        self.assertEqual(cfg["WIFI"], "Bench Net")
        self.assertEqual(cfg["BRIGHT"], "180")


class V2FieldTests(unittest.TestCase):
    def test_sys_v2_sends_unknown_values_empty_and_v1_keeps_zero(self) -> None:
        metrics = {"CPU": "0.0", "MEM": "41.5", "TEMP": "0.0", "TEMPAV": "0", "UP": "0", "RX": "0", "TX": "0",
                   "IFACE": "", "WOLMAC": "", "DISK": "38.0", "DISKTAV": "1", "DISKPCT": "0.0"}
        fields = hb1_v2.sys_fields(metrics, ["cpu_pct", "uptime_s", "rx_kbps", "tx_kbps", "disk_usage_pct"])
        for key in ("CPU", "UP", "RX", "TX", "DISKPCT", "TEMP"):
            self.assertEqual(fields[key], "", key)
        self.assertEqual((fields["MEM"], fields["DISK"], fields["TEMPAV"]), ("41.5", "38.0", "0"))
        self.assertIn("|CPU=0.0|", rt.build_hb1_sys_frame(metrics, RuntimeState()))

    def test_host_poll_names_failed_readings_and_keeps_zero_for_v1(self) -> None:
        from esp_host_bridge.telemetry import Sample, Telemetry

        telemetry = Telemetry([])
        now = telemetry.clock()
        for key, value in (
            ("cpu_pct", None),
            ("mem_pct", 55.0),
            ("uptime_s", None),
            ("cpu_temp", None),
            ("net", {"iface": "en0", "rx_kbps": None, "tx_kbps": None}),
            ("disk_io", {"disk": "disk0", "read_kbs": 1.0, "write_kbs": 2.0}),
            ("disk_usage", None),
            ("disk_temp", {"c": 38.0, "device": "disk0"}),
        ):
            telemetry.store.put(key, Sample(value, now, "fake"))
        state = RuntimeState(telemetry=telemetry)
        ctx = mock.Mock(now=100.0, state=state)
        ctx.args = argparse.Namespace(timeout=1.0, disk_temp_device=None, disk_device=None, iface=None, cpu_temp_sensor=None)
        metrics = host_mod.poll(ctx)["metrics"]
        self.assertEqual((metrics["cpu_pct"], metrics["uptime_s"], metrics["disk_usage_pct"]), (0.0, 0.0, 0.0))
        self.assertEqual((metrics["mem_pct"], metrics["disk_temp_c"]), (55.0, 38.0))
        self.assertFalse(metrics["cpu_temp_available"])
        self.assertEqual(
            set(metrics["unknown"]), {"cpu_pct", "uptime_s", "disk_usage_pct", "rx_kbps", "tx_kbps", "cpu_temp_c"}
        )

    def test_v2_lists_carry_full_names_and_v1_still_cuts_them(self) -> None:
        long_name = "a-container-with-a-really-long-name-40ch"
        rows = hb1_v2.docker_rows([{"name": long_name, "State": "running", "Status": "Up"}])
        self.assertEqual(_read_dock(hb1_v2.encode_dock(rows))[0]["name"], long_name)
        self.assertEqual(docker_mod.compact_containers([{"name": long_name, "status": "running"}]), long_name[:24] + "|up")

    def test_lists_stop_at_32_items_and_fit_the_display_line(self) -> None:
        items = [{"name": f"c{i:03d}" * 20, "State": "running", "Status": "Up 3 days (healthy)"} for i in range(40)]
        self.assertEqual(len(hb1_v2.docker_rows(items)), 32)
        status = {"docker": {"enabled": True, "items": items}, "vms": {"enabled": True, "items": VM_ITEMS}}
        line = hb1_v2.build_frame("WORK", hb1_v2.work_fields_from_status(status, rx_max=2048), RuntimeState())
        self.assertLessEqual(len(line.encode("utf-8")) - 1, 2048)
        self.assertTrue(_fields(line)["VMS"])

    def test_bad_commands_are_answered_not_run(self) -> None:
        self.assertIsNone(hb1_v2.parse_cmd({"DO": "shutdown"}))
        self.assertEqual(hb1_v2.parse_cmd({"ID": "3", "DO": "format_disk"}).error, "Unknown command format_disk")
        self.assertEqual(hb1_v2.parse_cmd({"ID": "4", "DO": "docker_stop"}).error, "No name given")
        self.assertEqual(hb1_v2.parse_cmd({"ID": "5", "DO": "docker_stop", "NAME": "!!"}).error, "Name is not readable")

    def test_net_becomes_the_esp_wifi_line_the_web_page_reads(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")
        net = hb1_v2.parse_net(_fields(_v2("net_connected")["line"]))
        runner._try_capture_esp_wifi("INFO: display wifi: " + hb1_v2.esp_wifi_line(net))
        status = runner.status()["esp_status"]
        self.assertEqual((status["wifi_state"], status["wifi_rssi_dbm"], status["wifi_ip"]), ("CONNECTED", -61, "192.0.2.50"))
        self.assertEqual(status["wifi_ssid"], "Bench_ Net")
        off = hb1_v2.esp_wifi_line(hb1_v2.parse_net({"STATE": "DISCONNECTED", "REASON": "201", "SSID": "QmVuY2g="}))
        self.assertEqual(off, "ESP=WIFI,STATE=DISCONNECTED,REASON=201,SSID_LEN=5")

    def test_display_frames_in_the_log_are_not_metrics(self) -> None:
        runner = RunnerManager(Path("host_metrics.py"), "python3")
        runner._try_capture_metrics("INFO: usb_rx: " + _parse_case("dev_from_display")["line"])
        runner._try_capture_metrics("INFO: usb_rx: " + _parse_case("cfg_from_display")["line"])
        runner._try_capture_metrics("INFO: usb_rx: " + _v2("net_connected")["line"])
        runner._try_capture_metrics("INFO: usb_tx: HB1|T=HELLO|SEQ=9|SESSION=S|HOSTNAME=h|PWR=SHUTTING_DOWN|PROTO=2|TIME=1|TZ=0")
        for key in ("PROTO", "FW", "BRIGHT", "STATE", "TIME", "TZ"):
            self.assertNotIn(key, runner._last_metrics)
        self.assertEqual(runner._last_metrics["POWER"], "SHUTTING_DOWN")
        esp = runner.status()["esp_status"]
        self.assertEqual(esp["display_identity"]["FW"], "0.1.0")
        self.assertEqual(esp["display_settings"]["WIFI"], "Bench Net")


class V2ScheduleTests(unittest.TestCase):
    def _run(self, schedule: hb1_v2.V2Schedule, start: float, end: float, *, sleeping: bool = False,
             work_key_at=lambda t: "w") -> dict:
        # The main loop's 50 ms tick, as exact steps (i / 20) so the fake clock does not drift.
        sent: dict[str, list[float]] = {"HELLO": [], "SYS": [], "WORK": []}
        for i in range(int(start * 20), int(end * 20) + 1):
            t = i / 20
            keys = {"HELLO": "h", "WORK": work_key_at(t)}
            for kind in schedule.due(t, sleeping=sleeping, keys=keys):
                sent[kind].append(round(t, 2))
                schedule.sent(kind, t, keys.get(kind))
        return sent

    def test_cadence_sys_1s_hello_5s_work_10s(self) -> None:
        sent = self._run(hb1_v2.V2Schedule(), 0.0, 30.0)
        self.assertEqual(sent["SYS"], [float(s) for s in range(31)])
        self.assertEqual(sent["HELLO"], [0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0])
        self.assertEqual(sent["WORK"], [0.0, 10.0, 20.0, 30.0])

    def test_work_goes_at_once_on_a_change(self) -> None:
        sent = self._run(hb1_v2.V2Schedule(), 0.0, 25.0, work_key_at=lambda t: "a" if t < 12.3 else "b")
        self.assertEqual(sent["WORK"], [0.0, 10.0, 12.3, 22.3])

    def test_hello_goes_at_once_on_a_change(self) -> None:
        schedule = hb1_v2.V2Schedule()
        schedule.sent("HELLO", 0.0, "h")
        self.assertEqual(schedule.due(2.0, sleeping=False, keys={"HELLO": "h"}), ["SYS", "WORK"])
        self.assertEqual(schedule.due(2.0, sleeping=False, keys={"HELLO": "changed"})[0], "HELLO")

    def test_only_hello_while_the_display_sleeps(self) -> None:
        sent = self._run(hb1_v2.V2Schedule(), 0.0, 20.0, sleeping=True)
        self.assertEqual(sent["SYS"], [])
        self.assertEqual(sent["WORK"], [])
        self.assertEqual(sent["HELLO"], [0.0, 5.0, 10.0, 15.0, 20.0])


class LinkTests(PatchedHost):
    def _link(self, *, allow_host_cmds: bool = False, version: int = 2) -> tuple[DisplayLink, FakeSerial, RuntimeState]:
        ser = FakeSerial()
        state = RuntimeState(hb1_session_id="7F3A21C0")
        settings = DisplayCommandSettings(args=argparse.Namespace(docker_socket="/tmp/test-docker.sock"),
                                          allow_host_cmds=allow_host_cmds)
        link = DisplayLink(state, LinkPort(ser), settings)
        if version == 2:
            link.handle_line(_parse_case("dev_from_display")["line"])
        return link, ser, state

    def _sender(self, state: RuntimeState) -> FrameSender:
        return FrameSender(argparse.Namespace(interval=1.0), state, StubPoller(self.snapshot_data(state)))

    def test_version_follows_dev_boot_and_reconnect(self) -> None:
        link, ser, state = self._link(version=1)
        self.assertEqual(link.version, 1)
        link.handle_line(_parse_case("dev_from_display")["line"])
        self.assertEqual(link.version, 2)
        self.assertEqual(state.display_identity["FW"], "0.1.0")
        link.handle_line("ESP=BOOT,ID=0A1B2C3D,REASON=POWERON")
        self.assertEqual(link.version, 1)
        link.handle_line(_parse_case("dev_from_display")["line"])
        self.assertEqual(link.version, 2)
        link.handle_line(_parse_case("cfg_from_display")["line"])
        self.assertEqual(state.display_settings["WIFI"], "Bench Net")

        loop = AgentLoop(argparse.Namespace(serial_port="/dev/cu.test", baud=115200, interval=1.0), None)
        with (
            mock.patch.object(rt, "try_open_serial_once", side_effect=lambda *a, **k: (FakeSerial(), "/dev/cu.test")),
            mock.patch.object(rt, "refresh_agent_process_lock", return_value=None),
        ):
            loop._connect(0.0)
            loop.connection.link.handle_line(_parse_case("dev_from_display")["line"])
            self.assertEqual(loop.connection.link.version, 2)
            with self.assertLogs(level="WARNING"):
                loop._drop_connection(OSError("unplugged"))
            loop._connect(10.0)
            self.assertEqual(loop.connection.link.version, 1)
            loop.connection.close()

    def test_v2_frames_after_dev_and_v1_lines_in_the_log(self) -> None:
        link, ser, state = self._link()
        sender = self._sender(state)
        with self.assertLogs(level="INFO") as logs:
            for t in range(0, 11):
                sender.tick(float(t), LinkConnection(link.port, link, mock.Mock()))
        wire = [line for line in ser.lines() if line.startswith("HB1|")]
        self.assertTrue(wire[0].startswith("HB1|T=HELLO|") and "|PROTO=2|" in wire[0] and "|TIME=" in wire[0])
        # The display's BOOT from its DEV comes back in HELLO (how a new image knows the host hears it).
        boot = state.display_identity.get("BOOT")
        if boot:
            self.assertIn(f"|DEVBOOT={boot}|", wire[0])
        types = [_fields(line) and parse_hb1_line(line)[0] for line in wire]
        self.assertEqual(types.count("SYS"), 11)
        self.assertEqual(types.count("HELLO"), 3)
        self.assertEqual(types.count("WORK"), 2)
        self.assertIn("|DOCK=", next(line for line in wire if "T=WORK" in line))
        seqs = [int(_fields(line)["SEQ"]) for line in wire]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))
        logged = [entry for entry in logs.output if "HB1|T=" in entry and "usb_rx" not in entry]
        self.assertEqual(len(logged), 11)
        self.assertTrue(all("PROTO" not in entry and "DOCK=" not in entry for entry in logged))
        self.assertTrue(any("|DOCKTXT=" in entry for entry in logged))

    def test_only_hello_while_a_v2_display_sleeps(self) -> None:
        link, ser, state = self._link()
        sender = self._sender(state)
        link.handle_line("HB1|T=CMD|ID=1|DO=display_sleep")
        for t in range(0, 12):
            sender.tick(float(t), LinkConnection(link.port, link, mock.Mock()))
        wire = [line for line in ser.lines() if line.startswith("HB1|T=") and not line.startswith("HB1|T=ACK")]
        self.assertEqual({parse_hb1_line(line)[0] for line in wire}, {"HELLO"})
        self.assertEqual(len(wire), 3)
        self.assertIn(hb1_v2.build_ack_line(1, True, "Display asleep").strip(), ser.lines())
        link.handle_line("HB1|T=CMD|ID=2|DO=display_wake")
        sender.tick(12.0, LinkConnection(link.port, link, mock.Mock()))
        tail = [parse_hb1_line(line)[0] for line in ser.lines()[-3:]]
        self.assertEqual(tail, ["HELLO", "SYS", "WORK"])

    def test_refused_host_command_is_answered(self) -> None:
        link, ser, _state = self._link(allow_host_cmds=False)
        with mock.patch.object(rt, "execute_host_command") as host_cmd:
            link.handle_line(_v2("cmd_shutdown")["line"])
            self.assertTrue(_wait_for(lambda: any(line.startswith("HB1|T=ACK") for line in ser.lines())))
        host_cmd.assert_not_called()
        self.assertIn(_v2("ack_refused")["line"], ser.lines())

    def test_allowed_shutdown_sends_the_power_hello_and_answers(self) -> None:
        link, ser, _state = self._link(allow_host_cmds=True)
        with (
            mock.patch.object(rt, "execute_host_command", return_value=CommandOutcome(True, "Shutting down")) as host_cmd,
            mock.patch.object(rt.time, "sleep"),
        ):
            link.handle_line(_v2("cmd_shutdown")["line"])
            self.assertTrue(_wait_for(lambda: any(line.startswith("HB1|T=ACK") for line in ser.lines())))
        host_cmd.assert_called_once()
        hello = next(line for line in ser.lines() if "PWR=SHUTTING_DOWN" in line)
        self.assertIn("|PROTO=2|TIME=", hello)
        self.assertIn(hb1_v2.build_ack_line(8, True, "Shutting down").strip(), ser.lines())

    def test_docker_stop_by_full_name_is_answered_with_its_outcome(self) -> None:
        link, ser, _state = self._link()
        requests: list[tuple[str, str, float]] = []

        class FakeConnection:
            def __init__(self, socket_path: str, timeout: float) -> None:
                self.timeout = timeout

            def request(self, method: str, path: str) -> None:
                requests.append((method, path, self.timeout))

            def getresponse(self) -> Any:
                return mock.Mock(status=204, read=lambda: b"")

            def close(self) -> None:
                return None

        with mock.patch.object(docker_mod, "UnixHTTPConnection", FakeConnection):
            link.handle_line(_v2("cmd_docker_stop")["line"])
            self.assertTrue(_wait_for(lambda: any(line.startswith("HB1|T=ACK") for line in ser.lines())))
        self.assertIn(_v2("ack_ok")["line"], ser.lines())
        method, path, timeout = requests[0]
        self.assertEqual((method, path), ("POST", "/containers/db%2Fprimary/stop?t=10"))
        self.assertGreater(timeout, 10.0)  # longer than Docker's own 10 s stop, so a slow stop is not a failure

    def test_missing_container_is_answered(self) -> None:
        self.assertEqual(
            docker_mod._engine_outcome("start", "web", 404, b'{"message":"No such container: web"}'),
            CommandOutcome(False, "No container named web"),
        )

    def test_unknown_verb_is_answered(self) -> None:
        link, ser, _state = self._link()
        link.handle_line("HB1|T=CMD|ID=9|DO=format_disk")
        self.assertIn(hb1_v2.build_ack_line(9, False, "Unknown command format_disk").strip(), ser.lines())

    def test_a_slow_command_does_not_delay_frames(self) -> None:
        link, ser, state = self._link()
        sender = self._sender(state)
        release = threading.Event()

        def slow_command(*_args: Any) -> CommandOutcome:
            release.wait(5.0)
            return CommandOutcome(True, "Stopped web")

        with mock.patch.object(rt, "run_display_command", side_effect=slow_command):
            started = time.monotonic()
            link.handle_line("HB1|T=CMD|ID=3|DO=docker_stop|NAME=" + hb1_v2.b64_text("web"))
            for t in range(0, 4):
                sender.tick(float(t), LinkConnection(link.port, link, mock.Mock()))
            elapsed = time.monotonic() - started
            sys_frames = [line for line in ser.lines() if line.startswith("HB1|T=SYS|")]
            self.assertEqual(len(sys_frames), 4)
            self.assertFalse(any(line.startswith("HB1|T=ACK") for line in ser.lines()))
            self.assertLess(elapsed, 1.0)
            release.set()
            self.assertTrue(_wait_for(lambda: hb1_v2.build_ack_line(3, True, "Stopped web").strip() in ser.lines()))

    def test_a_command_past_the_deadline_is_answered_once(self) -> None:
        answers: list[tuple[int, CommandOutcome]] = []
        release = threading.Event()
        from esp_host_bridge.agent_link import CommandRunner

        runner = CommandRunner(lambda cmd_id, outcome: answers.append((cmd_id, outcome)), deadline_s=0.05)
        runner.submit(4, lambda: (release.wait(2.0), CommandOutcome(True, "late"))[1])
        self.assertTrue(_wait_for(lambda: len(answers) == 1))
        release.set()
        time.sleep(0.1)
        self.assertEqual(answers, [(4, CommandOutcome(False, "No answer in time"))])

    def test_reader_hands_complete_lines_to_the_link(self) -> None:
        link, ser, state = self._link(version=1)
        reader = LinkReader(link.port, link.handle_line)
        reader.start()
        try:
            ser.feed("HB1|T=VIEW|PA")
            time.sleep(0.05)
            ser.feed("GE=DOCKER\r\n" + _parse_case("dev_from_display")["line"] + "\n")
            self.assertTrue(_wait_for(lambda: link.version == 2))
            self.assertEqual(state.hb1_active_page, "DOCKER")
        finally:
            reader.stop()


class V1RotationTests(PatchedHost):
    def test_v1_wire_is_the_rotation_build_status_line_gives(self) -> None:
        args = argparse.Namespace(interval=1.0, disable_docker_polling=False, disable_vm_polling=False)
        expected_state = RuntimeState(hb1_session_id="S1")
        expected = [build_status_line(args, expected_state) for _ in range(6)]

        state = RuntimeState(hb1_session_id="S1")
        ser = FakeSerial()
        link = DisplayLink(state, LinkPort(ser), DisplayCommandSettings(args=args))
        sender = FrameSender(args, state, StubPoller(self.snapshot_data(state)))
        state.hb1_seq = 0
        with self.assertLogs(level="INFO") as logs:
            for t in range(6):
                sender.tick(float(t), LinkConnection(link.port, link, mock.Mock()))
        self.assertEqual([line + "\n" for line in ser.lines()], expected)
        self.assertEqual([entry.split("INFO:root:", 1)[1] + "\n" for entry in logs.output if "HB1|" in entry], expected)

    def test_v1_sleep_sends_only_hello_and_the_probe(self) -> None:
        args = argparse.Namespace(interval=1.0)
        state = RuntimeState()
        ser = FakeSerial()
        link = DisplayLink(state, LinkPort(ser), DisplayCommandSettings(args=args))
        sender = FrameSender(args, state, StubPoller(self.snapshot_data(state)))
        link.handle_line("CMD=display_sleep")
        for t in range(10, 16):
            sender.tick(float(t), LinkConnection(link.port, link, mock.Mock()))
        written = ser.written.decode()
        self.assertEqual([chunk.split("|")[1] if chunk else "probe" for chunk in written.split("\n")[:-1]],
                         ["T=HELLO", "probe", "T=HELLO", "probe"])
        self.assertNotIn("PROTO", written)

    def test_v1_legacy_command_runs_off_the_link_and_is_not_answered(self) -> None:
        args = argparse.Namespace(interval=1.0)
        state = RuntimeState()
        ser = FakeSerial()
        link = DisplayLink(state, LinkPort(ser), DisplayCommandSettings(args=args))
        ran = threading.Event()
        with mock.patch.object(rt, "run_display_command", side_effect=lambda *a: (ran.set(), CommandOutcome(True, "x"))[1]):
            link.handle_line("CMD=docker_start:nginx")
            self.assertTrue(ran.wait(2.0))
        time.sleep(0.05)
        self.assertEqual(ser.written, b"")


if __name__ == "__main__":
    unittest.main()
