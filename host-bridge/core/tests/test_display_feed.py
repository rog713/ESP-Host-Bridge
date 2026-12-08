"""The display panel's feed (display_feed.py): the agent's HBFEED lines, the web UI's store and routes, and the agent's
screenshot path (a request out, the display's SHOT lines in, one checked picture to the page)."""

from __future__ import annotations

import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from esp_host_bridge import display_feed, hb1_shot
from esp_host_bridge.agent_link import DisplayLink, LinkPort
from esp_host_bridge.config import webui_default_cfg
from esp_host_bridge.runtime import DisplayCommandSettings, RuntimeState

import webui_testing  # noqa: F401  (a signed-in browser for the web page)


class CaptureFeed(logging.Handler):
    """Collects the agent's HBFEED lines as the web UI would see them in its output."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))

    def events(self) -> list[dict]:
        return [e for e in (display_feed.parse_mark(line) for line in self.lines) if e is not None]


class FakeSerial:
    def __init__(self) -> None:
        self.written = b""
        self.in_waiting = 0

    def write(self, data: bytes) -> None:
        self.written += data

    def flush(self) -> None:
        pass


def _settings() -> DisplayCommandSettings:
    from types import SimpleNamespace

    return DisplayCommandSettings(args=SimpleNamespace())


class FeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.capture = CaptureFeed()
        logger = logging.getLogger("esp_host_bridge.feed")
        logger.addHandler(self.capture)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(setattr, logger, "propagate", True)
        self.addCleanup(logger.removeHandler, self.capture)

    def test_writer_lines_reach_the_store(self) -> None:
        w = display_feed.FeedWriter()
        w.tx("HB1|T=HELLO|SEQ=1|SESSION=A|HOSTNAME=h|PWR=RUNNING|PROTO=2\n")
        w.tx("\n")   # a version 1 probe: nothing
        w.rx("HB1|T=VIEW|PAGE=DOCKER")
        w.rx("HB1|T=DEV|PROTO=2|FW=0.5.0|CAPS=update,settings,wifi,screenshot")
        w.rx("I (1234) link: a log line")   # not kept
        w.rx("HB1|T=CMD|ID=1|DO=display_wake")   # not kept
        events = self.capture.events()
        self.assertEqual([e["k"] for e in events], ["tx", "rx", "rx"])
        feed = display_feed.DisplayFeed()
        for e in events:
            feed.ingest(e)
        out = feed.since(0)
        self.assertEqual(len(out["entries"]), 3)
        self.assertEqual(out["view"], "DOCKER")
        self.assertEqual(out["display_proto"], 2)
        self.assertEqual(out["host_proto"], 2)
        self.assertIn("screenshot", out["caps"])
        self.assertEqual(feed.since(out["next"])["entries"], [])

    def test_parse_mark_ignores_other_lines(self) -> None:
        self.assertIsNone(display_feed.parse_mark("INFO: usb_rx: HB1|T=VIEW|PAGE=HOME"))
        self.assertIsNone(display_feed.parse_mark("INFO: HBFEED not json"))
        self.assertIsNone(display_feed.parse_mark("x" * 60 + "HBFEED {\"k\":\"tx\"}"))
        self.assertEqual(display_feed.parse_mark('INFO: HBFEED {"k":"note","t":1,"text":"x"}')["k"], "note")

    def test_store_keeps_the_newest_and_times_out_a_request(self) -> None:
        clock = [100.0]
        feed = display_feed.DisplayFeed(maxlen=3, clock=lambda: clock[0])
        for i in range(5):
            feed.ingest({"k": "tx", "t": 99 + i, "line": f"HB1|T=SYS|SEQ={i}"})
        out = feed.since(0)
        self.assertEqual([e["id"] for e in out["entries"]], [3, 4, 5])
        self.assertEqual(out["first"], 3)
        feed.asked()
        self.assertTrue(feed.since(6)["shot_pending"])
        clock[0] += 16
        out = feed.since(6)
        self.assertFalse(out["shot_pending"])
        self.assertEqual(out["shot_note"], "No screenshot came back")

    def test_an_ok_layout_answer_updates_the_display_layout(self) -> None:
        feed = display_feed.DisplayFeed()
        feed.ingest({"k": "rx", "t": 1, "line": "HB1|T=DEV|PROTO=2|FW=0.6.0|CAPS=layout|LAYOUT=2"})
        feed.ingest({"k": "rx", "t": 2, "line": "HB1|T=LAYOUT|OP=ERR|N=3|CODE=RULE|MSG="})
        self.assertEqual(feed.layout_status()["layout"], 2)
        feed.ingest({"k": "rx", "t": 3, "line": "HB1|T=LAYOUT|OP=OK|N=4"})
        self.assertEqual(feed.layout_status()["layout"], 4)
        self.assertTrue(feed.layout_status()["answer"]["ok"])

    def test_command_reader(self) -> None:
        reader = display_feed.CommandReader(io.StringIO("shot\nrm -rf /\n SHOT \n"))
        reader._run()
        self.assertEqual(reader.drain(), ["shot", "shot"])


class AgentShotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.capture = CaptureFeed()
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
        self.link = DisplayLink(self.state, self.port, _settings(), feed=self.writer)

    def _speak_v2(self, caps: str) -> None:
        self.link.handle_line(f"HB1|T=DEV|PROTO=2|FW=0.5.0|BUILD=0123456789abcdef|CAPS={caps}")

    def test_request_needs_a_display_that_can(self) -> None:
        self.assertIn("cannot", self.link.request_shot())
        self._speak_v2("update,settings,wifi")
        self.assertIn("cannot", self.link.request_shot())
        self.assertEqual(self.ser.written, b"")
        self._speak_v2("update,settings,wifi,screenshot")
        self.assertEqual(self.link.request_shot(), "")
        self.assertRegex(self.ser.written.decode(), r"^HB1\|T=SHOT\|SEQ=\d+\|OP=GET\n$")
        # What was written also went to the feed, as the panel must see every line the display gets.
        tx = [e for e in self.capture.events() if e["k"] == "tx"]
        self.assertTrue(tx and tx[-1]["line"].startswith("HB1|T=SHOT|"))

    def test_display_lines_become_one_picture(self) -> None:
        self._speak_v2("screenshot")
        w, h = 456, 280
        pixels = [((x // 8) * 31 + y) & 0xFFFF for y in range(h) for x in range(w)]
        lines = hb1_shot.encode_lines(pixels, w, h, shot_id=5, page="INFO_2", layers=["TOAST"], ms=48)
        with self.assertLogs(level="INFO") as logs:
            for line in lines:
                self.link.handle_line(line)
        self.assertFalse(any("OP=DATA" in m for m in logs.output))   # DATA lines are never logged
        shots = [e["shot"] for e in self.capture.events() if e["k"] == "shot"]
        self.assertEqual(len(shots), 1)
        shot = shots[0]
        self.assertEqual((shot["id"], shot["page"], shot["layers"], shot["w"], shot["h"]), (5, "INFO_2", ["TOAST"], w, h))
        import base64

        self.assertEqual(base64.b64decode(shot["rgb565"]), hb1_shot.pack_pixels(pixels))

    def test_a_broken_picture_is_a_note(self) -> None:
        self._speak_v2("screenshot")
        lines = hb1_shot.encode_lines([1, 2, 3, 4], 2, 2, shot_id=9, page="HOME")
        lines[-1] = lines[-1].replace("CRC=", "CRC=0")
        for line in lines:
            self.link.handle_line(line)
        notes = [e["text"] for e in self.capture.events() if e["k"] == "note"]
        self.assertTrue(notes and "CRC" in notes[-1])


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        cfg_path = os.path.join(self._tmpdir.name, "config.json")
        seed = webui_default_cfg()
        seed["webui_session_secret"] = "test-session-secret"
        Path(cfg_path).write_text(json.dumps(seed))
        self._env = patch.dict(os.environ, {"WEBUI_CONFIG": cfg_path,
                                            "FIRMWARE_DATA_ROOT": os.path.join(self._tmpdir.name, "data")})
        self._env.start()
        from esp_host_bridge.webui_app import create_app

        self.app = create_app(autostart_override=False)
        self.client = self.app.test_client()
        self.runner = self.app.extensions["host_bridge_runner"]

    def tearDown(self) -> None:
        self._env.stop()
        self._tmpdir.cleanup()

    def test_page_has_the_panel(self) -> None:
        text = self.client.get("/").get_data(as_text=True)
        # The dashboard's Display section is gone (owner, 8 Dec); the page editor still draws with the panel.
        self.assertNotIn('id="displayPanel"', text)
        self.assertNotIn('ESP Web UI', text)
        self.assertIn('Wi-Fi Signal', text)
        self.assertNotIn("Screenshot from the display", text)
        self.assertIn("/display-panel/display_panel.js", text)
        self.assertIn('data-wasm="/display-panel/hk_panel.wasm"', text)

    def test_panel_files(self) -> None:
        wasm = self.client.get("/display-panel/hk_panel.wasm")
        self.assertEqual(wasm.status_code, 200)
        self.assertEqual(wasm.mimetype, "application/wasm")
        self.assertEqual(wasm.data[:4], b"\0asm")
        self.assertEqual(self.client.get("/display-panel/display_panel.js").status_code, 200)
        self.assertEqual(self.client.get("/display-panel/manifest.json").status_code, 404)
        self.assertEqual(self.client.get("/display-panel/..%2Fwebui_app.py").status_code, 404)

    def test_feed_and_shot_through_the_agent_output(self) -> None:
        self.assertEqual(self.client.get("/api/display/shot").status_code, 404)
        lines = hb1_shot.encode_lines([7] * 6, 3, 2, shot_id=1, page="HOME")
        asm = hb1_shot.ShotAssembler()
        from esp_host_bridge.runtime import parse_hb1_line

        shot = None
        for line in lines:
            shot = asm.feed(parse_hb1_line(line)[1]) or shot
        # The agent's output as the web UI reads it: feed lines are taken out of the log.
        before = self.runner.status()["next_log_id"]
        self.runner._append_log('INFO: HBFEED {"k":"tx","t":5,"line":"HB1|T=HELLO|SEQ=1|PROTO=2"}\n')
        self.runner._append_log("INFO: HBFEED " + json.dumps({"k": "shot", "t": 6, "shot": shot.as_dict()}) + "\n")
        self.assertEqual(self.runner.status()["next_log_id"], before)
        feed = self.client.get("/api/display/feed?since=0").get_json()
        self.assertEqual(feed["entries"][0]["line"], "HB1|T=HELLO|SEQ=1|PROTO=2")
        self.assertEqual(feed["shot"]["page"], "HOME")
        self.assertNotIn("rgb565", feed["shot"])
        full = self.client.get("/api/display/shot").get_json()["shot"]
        self.assertEqual(full["w"], 3)
        png = self.client.get("/api/display/shot.png")
        self.assertEqual(png.mimetype, "image/png")
        self.assertTrue(png.data.startswith(b"\x89PNG"))

    def test_request_without_an_agent(self) -> None:
        resp = self.client.post("/api/display/shot")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("not running", resp.get_json()["message"])


if __name__ == "__main__":
    unittest.main()
