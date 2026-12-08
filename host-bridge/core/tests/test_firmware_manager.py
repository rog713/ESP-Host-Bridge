"""The Firmware tab (step 7): the agent's jobs (display_jobs.py) against a fake display, the feed's part, the web UI's
release store and recovery (firmware_manager.py), and the routes (firmware_routes.py)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from esp_host_bridge import display_feed, display_jobs, firmware_manager
from esp_host_bridge import firmware_usb as fw
from esp_host_bridge.agent_link import AgentLoop, DisplayLink, LinkPort
from esp_host_bridge.config import webui_default_cfg
from esp_host_bridge.runtime import DisplayCommandSettings, RuntimeState

import webui_testing  # noqa: F401  (a signed-in browser for the web page)
from test_firmware_usb_update import FakeDisplay, frame

OLD_BUILD = "1111111111111111"
DEV_LINE = ("HB1|T=DEV|PROTO=2|FW=0.7.4|BUILD=1111111111111111|SLOT=ota_1|IMG=valid|BOOT=AAAA0001|"
            "CAPS=update,settings,wifi,screenshot,layout,homes,coredump|LAYOUT=3|CORE=0")


def make_image(version: str = "0.7.5", build: str = "2222222222222222", project: str = "host_key",
               size: int = 20000) -> bytes:
    """An app image as far as Host Bridge reads one: the magic byte, then esp_app_desc_t at 0x20."""
    image = bytearray(os.urandom(size))
    image[0] = 0xE9
    image[0x20:0x24] = bytes.fromhex("3254cdab")
    for start, length, text in ((0x30, 32, version), (0x50, 32, project), (0x70, 16, "09:45:33"),
                                (0x80, 16, "Dec  8 2026"), (0x90, 32, "v5.5.4")):
        image[start:start + length] = text.encode().ljust(length, b"\0")
    image[0xB0:0xB8] = bytes.fromhex(build)
    return bytes(image)


def dev_of(line: str) -> dict:
    return dict(p.split("=", 1) for p in line.split("|")[1:] if "=" in p)


class Events:
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str, dict]] = []

    def __call__(self, job: str, phase: str, message: str, **fields) -> None:
        self.items.append((job, phase, message, fields))

    def last(self) -> tuple[str, str, str, dict]:
        return self.items[-1]


def wired(display: FakeDisplay):
    """A write function that hands each line to the fake display and the display's answers to the job's tap."""
    holder: dict = {}

    def write(text: str) -> None:
        display.write_line(text.rstrip("\n"))
        tap = holder["job"].tap
        while True:
            line = display.read_line(0)
            if line is None:
                break
            if tap is not None:
                tap.put(line)

    return holder, write


def frame_builder():
    seq = [0]

    def build(kind: str, **fields: str) -> str:
        seq[0] += 1
        return frame(kind, SEQ=str(seq[0]), **fields) + "\n"

    return build


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class UpdateJobTests(unittest.TestCase):
    def run_update(self, image: bytes, display: FakeDisplay) -> tuple[display_jobs.UpdateJob, Events, Clock]:
        events, clock = Events(), Clock()
        job = display_jobs.UpdateJob(image, dev_of(DEV_LINE), events, clock=clock)
        holder, write = wired(display)
        holder["job"] = job
        job.start(write, frame_builder())
        for _ in range(500):
            if job.phase != "sending":
                break
            import time
            time.sleep(0.01)
        return job, events, clock

    def test_sent_then_confirmed(self) -> None:
        image = make_image()
        display = FakeDisplay(win=3)
        job, events, _ = self.run_update(image, display)
        self.assertEqual(job.phase, "confirming", events.items[-1])
        self.assertEqual(bytes(display.data), image)
        self.assertIsNone(job.tap)   # the link's UPD lines go back to the link
        # A DEV from before the restart (same BOOT) says nothing; the new boot is pending, then valid.
        job.on_dev(dev_of(DEV_LINE))
        job.on_dev({**dev_of(DEV_LINE), "BUILD": "2222222222222222", "IMG": "pending", "BOOT": "BBBB0002"})
        self.assertEqual(job.phase, "confirming")
        job.on_dev({**dev_of(DEV_LINE), "FW": "0.7.5", "BUILD": "2222222222222222", "BOOT": "BBBB0002",
                    "SLOT": "ota_0"})
        self.assertEqual(job.phase, "done")
        self.assertEqual(events.last()[1], "done")
        self.assertIn("0.7.5", events.last()[2])
        progress = [e for e in events.items if e[1] == "sending"]
        self.assertTrue(progress and progress[-1][3].get("sent") == len(image))

    def test_old_build_back_is_a_rollback(self) -> None:
        job, events, _ = self.run_update(make_image(), FakeDisplay(win=3))
        job.on_dev({**dev_of(DEV_LINE), "BOOT": "CCCC0003", "RESET": "SW"})
        self.assertEqual(job.phase, "failed")
        self.assertIn("rolled back", events.last()[2])

    def test_no_word_from_the_new_image_fails_in_time(self) -> None:
        job, events, clock = self.run_update(make_image(), FakeDisplay(win=3))
        job.tick()
        self.assertEqual(job.phase, "confirming")
        clock.now += display_jobs.CONFIRM_WAIT_S + 1
        job.tick()
        self.assertEqual(job.phase, "failed")

    def test_refused_image_fails_at_once(self) -> None:
        display = FakeDisplay(win=3, refuse_always={0})
        job, events, _ = self.run_update(make_image(), display)
        self.assertEqual(job.phase, "failed")
        self.assertIn("did not take", events.last()[2])
        self.assertTrue(display.aborted)

    def test_crash_record_saved_with_its_build_then_erased(self) -> None:
        display = FakeDisplay()
        record = os.urandom(9000)
        display.crash = record
        events = Events()
        with tempfile.TemporaryDirectory() as tmp:
            job = display_jobs.CoreJob(Path(tmp), dev_of(DEV_LINE), events)
            holder, write = wired(display)
            holder["job"] = job
            job.start(write, frame_builder())
            for _ in range(300):
                if job.finished:
                    break
                import time
                time.sleep(0.01)
            self.assertEqual(events.last()[1], "done", events.items)
            saved = Path(tmp) / events.last()[3]["file"]
            self.assertEqual(saved.read_bytes(), record)
            meta = json.loads(saved.with_suffix(".json").read_text())
            self.assertEqual((meta["fw"], meta["build"]), ("0.7.4", OLD_BUILD))
            self.assertEqual(meta["sha256"], hashlib.sha256(saved.read_bytes()).hexdigest())
            self.assertIsNone(display.crash)   # erased by its SHA

    def test_settings_and_wifi_commands(self) -> None:
        self.assertEqual(display_jobs.settings_frame("bright=200 SLEEP=600")[0], {"BRIGHT": "200", "SLEEP": "600"})
        self.assertIsNone(display_jobs.settings_frame("COLOR=3")[0])
        self.assertIsNone(display_jobs.settings_frame("BRIGHT=high")[0])
        name, pw = base64.b64encode(b"Home").decode(), base64.b64encode(b"secret12").decode()
        self.assertEqual(display_jobs.wifi_frame(f"{name} {pw}")[0], {"SSID": name, "PASS": pw})
        self.assertEqual(display_jobs.wifi_frame("- -")[0], {"SSID": "", "PASS": ""})
        self.assertIsNone(display_jobs.wifi_frame("not|base64 x")[0])


class FakeSerial:
    def __init__(self) -> None:
        self.written = b""
        self.in_waiting = 0

    def write(self, data: bytes) -> None:
        self.written += data


class FeedCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))

    def events(self) -> list[dict]:
        return [e for e in (display_feed.parse_mark(line) for line in self.lines) if e is not None]


class AgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.capture = FeedCapture()
        logger = logging.getLogger("esp_host_bridge.feed")
        logger.addHandler(self.capture)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(setattr, logger, "propagate", True)
        self.addCleanup(logger.removeHandler, self.capture)
        self.ser = FakeSerial()
        self.writer = display_feed.FeedWriter()
        self.port = LinkPort(self.ser, on_write=self.writer.tx)
        self.state = RuntimeState()
        # The agent loop without its threads: just what the Firmware tab's commands use.
        self.loop = AgentLoop.__new__(AgentLoop)
        self.loop.state, self.loop.feed = self.state, self.writer
        self.loop.update_job, self.loop.core_job = None, None
        self.link = DisplayLink(self.state, self.port, DisplayCommandSettings(args=SimpleNamespace()),
                                feed=self.writer, tap_for=self.loop._tap, on_dev_heard=self.loop._dev_heard,
                                sending_update=self.loop._sending_update)
        self.loop.connection = SimpleNamespace(port=self.port, link=self.link)

    def fw_events(self) -> list[dict]:
        return [e for e in self.capture.events() if e["k"] == "fw"]

    def test_an_esphome_display_gets_no_firmware_actions(self) -> None:
        for word, rest in (("update", "/nonexistent"), ("set", "BRIGHT=10"), ("wake", ""), ("core", "/tmp")):
            self.loop._display_job(word, rest)
            self.assertIn("ESPHome", self.fw_events()[-1]["text"])
        self.assertEqual(self.ser.written, b"")

    def test_settings_wifi_wake_go_out_and_the_password_stays_out_of_the_feed(self) -> None:
        self.link.handle_line(DEV_LINE)
        self.loop._display_job("set", "BRIGHT=120 PARTICLES=90")
        self.loop._display_job("wake", "")
        pw = base64.b64encode(b"hunter22").decode()
        self.loop._display_job("wifi", f"{base64.b64encode(b'Home').decode()} {pw}")
        sent = self.ser.written.decode()
        self.assertRegex(sent, r"HB1\|T=SET\|SEQ=\d+\|BRIGHT=120\|PARTICLES=90\n")
        self.assertRegex(sent, r"HB1\|T=WAKE\|SEQ=\d+\n")
        self.assertIn(f"PASS={pw}", sent)
        everything = "\n".join(self.capture.lines)
        self.assertNotIn(pw, everything)
        self.assertIn("PASS=*", everything)

    def test_update_refused_while_pending_or_same_build(self) -> None:
        self.link.handle_line(DEV_LINE.replace("IMG=valid", "IMG=pending"))
        self.loop._display_job("update", "/nonexistent")
        self.assertIn("confirmed", self.fw_events()[-1]["text"])
        self.link.handle_line(DEV_LINE)
        with tempfile.TemporaryDirectory() as tmp:
            same = Path(tmp) / "same.bin"
            same.write_bytes(make_image(build=OLD_BUILD))
            self.loop._display_job("update", str(same))
            self.assertIn("already runs", self.fw_events()[-1]["text"])
            other = Path(tmp) / "other.bin"
            other.write_bytes(make_image(project="keypad"))
            self.loop._display_job("update", str(other))
            self.assertIn("not the Host Key", self.fw_events()[-1]["text"])

    def test_while_sending_the_link_hands_upd_lines_to_the_job_and_ignores_commands(self) -> None:
        self.link.handle_line(DEV_LINE)
        job = display_jobs.UpdateJob(make_image(), dev_of(DEV_LINE), self.writer.fw)
        job.tap = display_jobs.LineTap(("HB1|T=UPD|",), self.port.write)
        self.loop.update_job = job
        with self.assertLogs(level="INFO") as logs:
            self.link.handle_line("HB1|T=UPD|OP=ACK|OFF=2880|FOR=0")
            self.link.handle_line("HB1|T=CMD|ID=4|DO=display_sleep")
            logging.info("end")
        self.assertEqual(job.tap.read_line(0), "HB1|T=UPD|OP=ACK|OFF=2880|FOR=0")
        self.assertFalse(any("OP=ACK" in m for m in logs.output))
        self.assertNotIn(b"T=ACK", self.ser.written)   # no answer to the display's command mid-transfer
        # Other commands wait for the update.
        self.loop._display_job("set", "BRIGHT=10")
        self.assertIn("update is running", self.fw_events()[-1]["text"])
        # A DEV from the new image reaches the job.
        job.phase, job.tap = "confirming", None
        self.link.handle_line(DEV_LINE.replace(OLD_BUILD, "2222222222222222").replace("AAAA0001", "BBBB0002"))
        self.assertEqual(job.phase, "done")

    def test_update_data_stays_out_of_the_feed(self) -> None:
        self.port.write("HB1|T=UPD|SEQ=4|OP=DATA|OFF=0|D=AAAA|CRC=00000000\n")
        self.port.write("HB1|T=UPD|SEQ=5|OP=END\n")
        lines = [e["line"] for e in self.capture.events() if e["k"] == "tx"]
        self.assertEqual(lines, ["HB1|T=UPD|SEQ=5|OP=END"])

    def test_feed_keeps_each_jobs_last_word(self) -> None:
        feed = display_feed.DisplayFeed()
        feed.ingest({"k": "fw", "t": 1, "job": "update", "phase": "sending", "text": "Sending", "size": 100,
                     "build": "2222222222222222"})
        feed.ingest({"k": "fw", "t": 2, "job": "update", "phase": "sending", "text": "Sent 50 %", "sent": 50,
                     "size": 100})
        job = feed.jobs()["update"]
        self.assertEqual((job["sent"], job["build"], job["text"]), (50, "2222222222222222", "Sent 50 %"))
        feed.forget_job("update")
        self.assertEqual(feed.jobs(), {})


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = firmware_manager.FirmwareStore(Path(self.tmp.name) / "firmware")

    def archive_zip(self, image: bytes, damage: str = "") -> bytes:
        files = {"host_key.bin": image, "bootloader.bin": b"boot" * 100, "partition-table.bin": b"\xaa" * 3072,
                 "ota_data_initial.bin": b"\xff" * 8192}
        sums = "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in files.items())
        if damage:
            files[damage] = files[damage] + b"x"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in files.items():
                z.writestr(f"0.7.5-2222222222222222/{name}", data)
            z.writestr("0.7.5-2222222222222222/SHA256SUMS", sums)
            z.writestr("0.7.5-2222222222222222/host_key.elf", b"elf")
        return buf.getvalue()

    def test_a_bin_is_kept_for_installing_only(self) -> None:
        release = self.store.add("host_key.bin", make_image())
        self.assertEqual((release["id"], release["version"], release["recoverable"]),
                         ("0.7.5-2222222222222222", "0.7.5", False))
        self.assertEqual([r["id"] for r in self.store.list()], ["0.7.5-2222222222222222"])
        self.assertTrue(self.store.image_path(release["id"]).is_file())

    def test_a_zip_archive_can_recover(self) -> None:
        release = self.store.add("build.zip", self.archive_zip(make_image()))
        self.assertTrue(release["recoverable"])
        fw.check_archive(self.store.path(release["id"]))
        self.assertFalse((self.store.path(release["id"]) / "host_key.elf").exists())   # only what recovery writes

    def test_refusals(self) -> None:
        for name, data, words in (("x.bin", b"\0" * 400, "Not an ESP32"),
                                  ("x.bin", make_image(project="keypad"), "keypad"),
                                  ("x.zip", self.archive_zip(make_image(), damage="ota_data_initial.bin"), "does not check"),
                                  ("x.zip", b"PK\x03\x04broken", "could not be read")):
            with self.assertRaises(firmware_manager.FirmwareError) as e:
                self.store.add(name, data)
            self.assertIn(words, str(e.exception))
        self.assertEqual(self.store.list(), [])
        for bad in ("../x", "0.7.5-zz", ""):
            with self.assertRaises(firmware_manager.FirmwareError):
                self.store.path(bad)
        with self.assertRaises(firmware_manager.FirmwareError):
            self.store.crash_file("../config.json")

    def test_recovery_checks_the_table_first_and_restarts_the_agent(self) -> None:
        release = self.store.add("build.zip", self.archive_zip(make_image()))
        build_dir = self.store.path(release["id"])
        for table, want in ((b"\xbb" * 3072, "failed"), (b"\xaa" * 3072, "done")):
            calls: list[list[str]] = []

            def run(cmd, **kw):
                calls.append(cmd)
                if "read_flash" in cmd:
                    Path(cmd[-1]).write_bytes(table)
                return subprocess.CompletedProcess(cmd, 0, "ok", "")

            agent = []
            recovery = firmware_manager.Recovery(run=run)
            with patch.object(firmware_manager, "esptool_command", return_value=["esptool"]), \
                    patch.object(firmware_manager.time, "sleep"):
                recovery.start(build_dir, "/dev/cu.test", True, lambda: agent.append("stop"),
                               lambda: agent.append("start"))
                recovery._thread.join(5)
            self.assertEqual(recovery.status()["phase"], want, recovery.status())
            self.assertEqual(agent, ["stop", "start"])
            wrote = any("write_flash" in c for c in calls)
            self.assertEqual(wrote, want == "done")
            self.assertEqual(any("erase_region" in c for c in calls), want == "done")
            self.assertEqual(any("read_mac" in c for c in calls), want == "failed")


    def test_first_install_refuses_a_host_key_display_and_writes_an_esphome_one(self) -> None:
        release = self.store.add("build.zip", self.archive_zip(make_image()))
        build_dir = self.store.path(release["id"])
        for table, want in ((b"\xaa" * 3072, "failed"), (b"\xbb" * 3072, "done")):
            calls: list[list[str]] = []

            def run(cmd, **kw):
                calls.append(cmd)
                if "read_flash" in cmd:
                    Path(cmd[-1]).write_bytes(table)
                return subprocess.CompletedProcess(cmd, 0, "ok", "")

            agent = []
            recovery = firmware_manager.Recovery(run=run)
            with patch.object(firmware_manager, "esptool_command", return_value=["esptool"]), \
                    patch.object(firmware_manager.time, "sleep"):
                recovery.start(build_dir, "/dev/cu.test", False, lambda: agent.append("stop"),
                               lambda: agent.append("start"), first_install=True)
                recovery._thread.join(5)
            status = recovery.status()
            self.assertEqual((status["phase"], status["kind"]), (want, "first"), status)
            self.assertEqual(agent, ["stop", "start"])
            self.assertEqual(any("read_mac" in c for c in calls), want == "failed")
            erased = [c[-2] for c in calls if "erase_region" in c]
            self.assertEqual(erased, ["0xc000", "0xe20000"] if want == "done" else [])
            writes = [c for c in calls if "write_flash" in c]
            self.assertEqual(len(writes), 1 if want == "done" else 0)
            if writes:
                self.assertEqual(writes[0][writes[0].index("write_flash") + 1], "0x0")


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmpdir.name) / "config.json"
        seed = webui_default_cfg()
        seed["webui_session_secret"] = "test-session-secret"
        self.cfg_path.write_text(json.dumps(seed))
        self._env = patch.dict(os.environ, {"WEBUI_CONFIG": str(self.cfg_path)})
        self._env.start()
        from esp_host_bridge.webui_app import create_app

        self.app = create_app(autostart_override=False)
        self.client = self.app.test_client()
        self.runner = self.app.extensions["host_bridge_runner"]
        self.sent: list[str] = []
        self.runner.agent_command = lambda line: (self.sent.append(line) or (True, ""))

    def tearDown(self) -> None:
        self._env.stop()
        self._tmpdir.cleanup()

    def speak(self, line: str = DEV_LINE) -> None:
        self.runner.display_feed.ingest({"k": "rx", "t": 1, "line": line})

    def test_state_and_refusals_without_dev(self) -> None:
        state = self.client.get("/api/firmware").get_json()
        self.assertEqual(state["display"]["kind"], "none")
        for path, body in (("/api/firmware/install", {"release": "x"}), ("/api/display/settings", {"BRIGHT": 3}),
                           ("/api/display/wake", {}), ("/api/display/wifi", {"ssid": "a"}),
                           ("/api/firmware/core", {})):
            resp = self.client.post(path, json=body)
            self.assertEqual(resp.status_code, 409, path)
        self.assertEqual(self.sent, [])

    def test_install_through_the_agent(self) -> None:
        self.speak()
        up = self.client.post("/api/firmware/releases", data={"file": (io.BytesIO(make_image()), "host_key.bin")},
                              content_type="multipart/form-data")
        self.assertEqual(up.status_code, 200, up.get_json())
        release = up.get_json()["release"]["id"]
        state = self.client.get("/api/firmware").get_json()
        self.assertEqual(state["display"]["dev"]["FW"], "0.7.4")
        self.assertEqual([r["id"] for r in state["releases"]], [release])
        self.assertEqual(self.client.post("/api/firmware/install", json={"release": release}).status_code, 200)
        self.assertEqual(self.sent, [f"update {self.cfg_path.resolve().parent / 'firmware' / 'releases' / release / 'host_key.bin'}"])
        self.assertEqual(self.client.post("/api/firmware/install", json={"release": "../etc"}).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/firmware/releases/{release}").status_code, 200)
        self.assertEqual(self.client.get("/api/firmware").get_json()["releases"], [])
        bad = self.client.post("/api/firmware/releases", data={"file": (io.BytesIO(b"nope" * 100), "x.bin")},
                               content_type="multipart/form-data")
        self.assertEqual(bad.status_code, 400)

    def test_first_install_needs_exactly_one_display_in_download_mode(self) -> None:
        from esp_host_bridge import firmware_routes
        release = self.client.post("/api/firmware/releases", data={"file": (io.BytesIO(
            StoreTests.archive_zip(None, make_image())), "build.zip")},
            content_type="multipart/form-data").get_json()["release"]["id"]
        for ports, status, words in (([], 409, "download mode"), (["/dev/a", "/dev/b"], 409, "leave only"),
                                     (["/dev/a"], 200, "")):
            started: list = []
            with patch.object(firmware_routes, "get_download_ports", return_value=ports), \
                    patch.object(firmware_manager.Recovery, "start",
                                 lambda self, *a, **kw: started.append((a, kw))):
                resp = self.client.post("/api/firmware/first-install", json={"release": release})
            self.assertEqual(resp.status_code, status, resp.get_json())
            self.assertIn(words, resp.get_json().get("message", ""))
            self.assertEqual(len(started), 1 if status == 200 else 0)
            if started:
                self.assertEqual(started[0][0][1], "/dev/a")
                self.assertTrue(started[0][1]["first_install"])

    def test_timeout_names(self) -> None:
        from esp_host_bridge.firmware_routes import duration_text
        self.assertEqual([duration_text(v) for v in (30, 60, 90, 900, 3600, 7200)],
                         ["30 seconds", "1 minute", "90 seconds", "15 minutes", "1 hour", "2 hours"])

    def test_settings_wifi_wake_core(self) -> None:
        self.speak()
        self.assertEqual(self.client.post("/api/display/settings", json={"BRIGHT": "300", "SLEEP": 600,
                                                                         "SSAVER": ""}).status_code, 200)
        self.assertEqual(self.sent[-1], "set BRIGHT=255 SLEEP=600")
        self.assertEqual(self.client.post("/api/display/settings", json={"BRIGHT": "x"}).status_code, 400)
        # Brightness never below the display's own slider floor; the particle count is not the page's to change.
        self.assertEqual(self.client.post("/api/display/settings", json={"BRIGHT": 0, "PARTICLES": 300}).status_code, 200)
        self.assertEqual(self.sent[-1], "set BRIGHT=10")
        self.assertEqual(self.client.post("/api/display/settings", json={"PARTICLES": 300}).status_code, 400)
        self.assertEqual(self.client.post("/api/display/wake").status_code, 200)
        self.assertEqual(self.sent[-1], "wake")
        self.assertEqual(self.client.post("/api/display/wifi", json={"ssid": "Home", "password": "secret12"}).status_code, 200)
        self.assertEqual(self.sent[-1], f"wifi {base64.b64encode(b'Home').decode()} {base64.b64encode(b'secret12').decode()}")
        self.assertEqual(self.client.post("/api/display/wifi", json={"ssid": "Home", "password": "short"}).status_code, 400)
        self.assertEqual(self.client.post("/api/display/wifi", json={"forget": True}).status_code, 200)
        self.assertEqual(self.sent[-1], "wifi - -")
        self.assertEqual(self.client.post("/api/firmware/core").status_code, 200)
        self.assertTrue(self.sent[-1].startswith("core ") and self.sent[-1].endswith("crash"))
        crash = Path(self.sent[-1][len("core "):])
        name = display_jobs.save_crash_record(crash, b"core bytes", hashlib.sha256(b"core bytes").hexdigest(),
                                              dev_of(DEV_LINE))
        records = self.client.get("/api/firmware").get_json()["crash_records"]
        self.assertEqual((records[0]["file"], records[0]["build"]), (name, OLD_BUILD))
        download = self.client.get(f"/api/firmware/core/{name}")
        self.assertEqual(download.data, b"core bytes")
        download.close()

    def test_crash_record_is_named_after_the_build_that_crashed(self) -> None:
        # The ESP_CORE_DUMP_INFO note as ESP-IDF writes it: namesz, descsz, type, name padded to 4, version, the hex.
        def core(build: str) -> bytes:
            name = b"ESP_CORE_DUMP_INFO\x00\x00"
            desc = b"\x02\x01\x09\x00" + build.encode() + b"\x00" * (64 - len(build))
            return b"\x7fELF" + b"\x00" * 40 + len(name[:19]).to_bytes(4, "little") + len(desc).to_bytes(4, "little") + \
                b"J \x00\x00" + name + desc + b"more"
        crashed = "e9a3fc4ab5c6f587"
        self.assertEqual(display_jobs.core_build(core(crashed)), crashed)
        self.assertEqual(display_jobs.core_build(b"no note here"), "")
        dev = dev_of(DEV_LINE)
        with tempfile.TemporaryDirectory() as tmp:
            crash = Path(tmp) / "crash"
            # Unknown build: named by the record's build, version unknown, the running image kept apart.
            name = display_jobs.save_crash_record(crash, core(crashed), "ab" * 32, dev)
            self.assertEqual(name, f"core-unknown-{crashed}-abababababab.bin")
            meta = json.loads((crash / name).with_suffix(".json").read_text())
            self.assertEqual((meta["fw"], meta["build"], meta["running_build"]), ("unknown", crashed, OLD_BUILD))
            # A release of that build kept beside it gives the version.
            (Path(tmp) / "releases" / f"0.7.5-{crashed}").mkdir(parents=True)
            name = display_jobs.save_crash_record(crash, core(crashed), "cd" * 32, dev)
            self.assertEqual(name, f"core-0.7.5-{crashed}-cdcdcdcdcdcd.bin")
            # The running image crashed: DEV's version.
            name = display_jobs.save_crash_record(crash, core(OLD_BUILD), "ef" * 32, dev)
            self.assertEqual(name, f"core-{dev['FW']}-{OLD_BUILD}-efefefefefef.bin")

    def test_settings_need_the_cap(self) -> None:
        self.speak(DEV_LINE.replace("CAPS=update,settings,wifi,", "CAPS=update,"))
        self.assertEqual(self.client.post("/api/display/settings", json={"BRIGHT": 3}).status_code, 409)
        self.assertEqual(self.client.post("/api/display/wifi", json={"ssid": "a"}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
