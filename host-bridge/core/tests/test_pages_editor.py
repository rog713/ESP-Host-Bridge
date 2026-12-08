"""The Pages editor: its model (pages_editor/pages_model.js, under node) writes the same layout text as layout.py and
applies the editor's rules; the routes keep the draft, refuse bad layouts and hand a layout to the agent; the agent
sends a layout only to a display that takes them and polls a workload list page as the list it filters."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from esp_host_bridge import agent_link, display_feed, layout as L, layout_store
from esp_host_bridge.config import webui_default_cfg
from esp_host_bridge.runtime import RuntimeState

import webui_testing  # noqa: F401  (a signed-in browser for the web page)

HERE = Path(__file__).resolve().parent
EDITOR = HERE.parent / "esp_host_bridge" / "pages_editor"
REPO = HERE.parents[2]
VECTORS = json.loads((REPO / "contracts" / "hb1" / "vectors" / "layout.json").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("node"), "needs node")
class ModelUnderNode(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        layouts = {case["name"]: L.parse(case["text"]).to_dict() for case in VECTORS["good"]}
        # Layouts the display refuses, as the editor could hold them: the model's check gives the same code.
        bad = {}
        for case in VECTORS["bad"]:
            try:
                L.parse(case["text"])
            except L.LayoutError:
                pass
        d = L.default_layout().to_dict()
        no_settings = json.loads(json.dumps(d))
        no_settings["homes"][0]["tiles"] = [t for t in no_settings["homes"][0]["tiles"] if t["page"] != "SETTINGS_1"]
        bad["no settings"] = (no_settings, "RULE")
        list_in_ring = json.loads(json.dumps(d))
        list_in_ring["pages"] = [{"id": "P1", "kind": "DOCKER", "title": "Media", "items": ["plex"]}]
        list_in_ring["ring"] = ["P1"]
        bad["list in ring"] = (list_in_ring, "REF")
        long_title = json.loads(json.dumps(d))
        long_title["pages"] = [{"id": "P1", "kind": "METRICS", "title": "A" * 33, "items": ["CPU"]}]
        bad["long title"] = (long_title, "LIMIT")
        empty_home = json.loads(json.dumps(d))
        empty_home["homes"].append({"grid": 4, "tiles": []})
        bad["an empty HOME page"] = (empty_home, "FORMAT")
        five_homes = json.loads(json.dumps(d))
        five_homes["homes"] = five_homes["homes"] * 5
        bad["five HOME pages"] = (five_homes, "LIMIT")
        cls.bad = bad
        layouts.update({k: v[0] for k, v in bad.items()})
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(layouts, fh)
        done = subprocess.run(["node", str(HERE / "pages_model_node.mjs"), str(EDITOR), "", fh.name],
                              capture_output=True, text=True, timeout=60)
        Path(fh.name).unlink()
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.out = json.loads(done.stdout)

    def test_text_is_layout_py_text(self) -> None:
        for case in VECTORS["good"]:
            with self.subTest(case["name"]):
                self.assertEqual(self.out["format"][case["name"]], L.format_layout(L.parse(case["text"])))
                self.assertEqual(self.out["check"][case["name"]], "")

    def test_check_matches_the_contract_codes(self) -> None:
        for name, (layout, code) in self.bad.items():
            with self.subTest(name):
                self.assertEqual(self.out["check"][name], code)
                with self.assertRaises(L.LayoutError) as caught:
                    L.from_dict(layout)
                self.assertEqual(caught.exception.code, code)

    def test_edits(self) -> None:
        c = self.out["cases"]
        self.assertEqual(c["swap"], "4:TL=VMS,TR=RING,BL=DOCKER,BR=SETTINGS_1")
        self.assertEqual(c["fifth"], "HOME is full: add a HOME page.")
        self.assertEqual(c["dropOnFull"], "HOME is full: add a HOME page.")
        self.assertEqual(c["dropOnUsed"], "4:TL=DOCKER,TR=INFO_3,BL=RING,BR=SETTINGS_1")
        self.assertTrue(c["removeSettings"].startswith("Settings stays on HOME"))
        self.assertTrue(c["retargetSettings"].startswith("Settings stays on HOME"))
        self.assertEqual(c["ringMove"], "INFO_2,INFO_3,INFO_1,INFO_4,INFO_5,INFO_8,INFO_7")
        self.assertEqual(c["ringMoveBack"], "INFO_4,INFO_1,INFO_2,INFO_3,INFO_5,INFO_8,INFO_7")
        self.assertEqual(c["newId"], "P1")
        self.assertEqual(c["ringAdd"], "INFO_1,P1,INFO_2,INFO_3,INFO_4,INFO_5,INFO_8,INFO_7")
        self.assertTrue(c["ringKind"].startswith("A workload list cannot be in the info ring"))
        self.assertEqual(c["listInvalid"], "FORMAT")
        self.assertEqual(c["ringTen"], 10)
        self.assertEqual(c["ringFull"], "The info ring holds ten pages at most.")
        self.assertEqual(c["ringEmpty"], "The info ring needs at least one page.")
        self.assertEqual(c["pagesFull"], "Eight new pages at most.")
        self.assertEqual(c["deleted"], "4:TR=DOCKER,BL=RING,BR=SETTINGS_1|" + ",".join(L.INFO_PAGES) + "|0")
        self.assertTrue(c["title33"].startswith("A title is 1 to 32 bytes"))
        self.assertEqual(c["metrics5"], "A metrics page shows four values at most.")
        self.assertEqual(c["unused"], "VMS")
        self.assertEqual(c["undo"], "4:TL=VMS,TR=RING,BL=DOCKER,BR=SETTINGS_1 ; 4:TL=VMS,TR=DOCKER,BL=RING,BR=SETTINGS_1 ; none ; "
                                    "4:TL=VMS,TR=RING,BL=DOCKER,BR=SETTINGS_1")
        self.assertEqual(c["views"], "INFO_1,PAGE_3,P3,DOCKER")

    def test_home_pages(self) -> None:
        c = self.out["cases"]
        self.assertEqual(c["addHome"], "1|HOME 2 needs a tile.")
        self.assertEqual(c["moveToHome"], "4:TL=VMS,TR=DOCKER,BL=RING / 4:TL=SETTINGS_1 / ok")
        self.assertEqual(c["format2"], "HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING | HOME 4 TL:settings:SETTINGS_1")
        self.assertEqual(c["deleteSettingsHome"], "Settings stays on HOME: move it to another HOME page first.")
        self.assertEqual(c["deleteLastHome"], "The display needs at least one HOME page.")
        self.assertEqual(c["deleteEmpty"], 1)
        self.assertEqual(c["reorder"], "1,3")
        self.assertEqual(c["homeFull"], "HOME 2 is full: add a HOME page.")
        self.assertEqual(c["addOnFull"], "HOME 2 is full: add a HOME page.")
        self.assertEqual(c["toFreePlace"], "4:TL=SETTINGS_1,TR=INFO_2,BL=VMS")
        self.assertEqual(c["gridSix"], "FORMAT")
        self.assertEqual(c["homesFull"], "Four HOME pages at most.")
        self.assertEqual(c["drawable"], "HOME,|1")
        self.assertEqual(c["homeViews"], "HOME,HOME_3,2,-1,HOME 2")
        self.assertEqual(c["upgrade"], "4:TL=VMS,TR=DOCKER,BL=RING,BR=SETTINGS_1")
        self.assertEqual(c["removeSettingsTwo"], "removed")

    def test_two_homes_match_layout_py(self) -> None:
        name = "two HOME pages, Settings on the second"
        text = next(c["text"] for c in VECTORS["good"] if c["name"] == name)
        self.assertEqual(self.out["format"][name], L.format_layout(L.parse(text)))


class FakePort:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str, flush: bool = False) -> None:
        self.lines.extend(x for x in text.splitlines() if x)


# A layout with a metrics page in the ring and a container list (P2), whatever the vector is called.
RICH = next(c["text"] for c in VECTORS["good"] if "PAGE P2 DOCKER" in c["text"])
NO_PAGES = next(c["text"] for c in VECTORS["good"] if "PAGE " not in c["text"] and c["text"] != L.DEFAULT_TEXT)


class AgentSendsLayouts(unittest.TestCase):
    def link(self, caps: str, proto: str = "2") -> agent_link.DisplayLink:
        state = RuntimeState()
        port = FakePort()
        link = agent_link.DisplayLink(state, port, mock.Mock())
        link.handle_line(f"HB1|T=DEV|PROTO={proto}|FW=0.6.0|CAPS={caps}|LAYOUT=0")
        return link

    def test_sent_only_to_a_display_that_takes_layouts(self) -> None:
        self.assertIn("does not take layouts", self.link("update,settings,screenshot").send_layout(RICH, 3))
        self.assertIn("does not take layouts", self.link("layout", proto="1").send_layout(RICH, 3))
        # Several HOME pages only to firmware that lists homes (0.7.0 on).
        self.assertIn("one HOME page", self.link("update,layout").send_layout(RICH, 3))
        link = self.link("update,layout,homes")
        self.assertEqual(link.send_layout(RICH, 3), "")
        sent = link.port.lines
        self.assertTrue(sent[0].startswith("HB1|T=LAYOUT|SEQ="))
        # The frames carry exactly layout.frames' fields, with a SEQ each.
        strip = [l.split("|SEQ=")[0] + "|" + l.split("|", 3)[3] for l in sent]
        self.assertEqual(strip, L.frames(RICH, 3))
        # Which views are workload lists follows the layout once the display takes it, not before.
        self.assertNotEqual(link.state.layout_list_pages, {"PAGE_2": "DOCKER"})
        link.handle_line("HB1|T=LAYOUT|OP=OK|N=3")
        self.assertEqual(link.state.layout_list_pages, {"PAGE_2": "DOCKER"})

    def test_a_bad_layout_is_not_sent(self) -> None:
        link = self.link("layout")
        self.assertIn("RULE", link.send_layout("HKL 1\nHOME 4 TL:info:RING\nRING INFO_1\n", 4))
        self.assertEqual(link.port.lines, [])

    def test_list_page_polls_as_its_list(self) -> None:
        poller = agent_link.SnapshotPoller(mock.Mock(), RuntimeState())
        poller.state.layout_list_pages = {"PAGE_2": "DOCKER"}
        poller.state.hb1_active_page = "PAGE_2"
        self.assertEqual(poller._view().page, "DOCKER")
        poller.state.hb1_active_page = "PAGE_1"
        self.assertEqual(poller._view().page, "PAGE_1")
        # Every HOME page counts as HOME.
        poller.state.hb1_active_page = "HOME_3"
        self.assertEqual(poller._view().page, "HOME")

    def test_agent_command_round_trip(self) -> None:
        cmd = layout_store.agent_command(7, RICH)
        word, rest = cmd.split(" ", 1)
        self.assertEqual(word, "layout")
        self.assertEqual(layout_store.parse_agent_command(rest), (7, RICH))
        self.assertIsNone(layout_store.parse_agent_command("x y z"))

    def test_command_reader_keeps_arguments(self) -> None:
        cmd = layout_store.agent_command(2, L.DEFAULT_TEXT)
        reader = display_feed.CommandReader(stream=["SHOT\n", cmd + "\n", "nonsense\n"])
        reader._run()
        self.assertEqual(reader.drain(), ["shot", cmd])


class FeedKnowsLayouts(unittest.TestCase):
    def test_answers_dev_and_names(self) -> None:
        feed = display_feed.DisplayFeed(clock=lambda: 100.0)
        feed.ingest({"k": "rx", "t": 1, "line": "HB1|T=DEV|PROTO=2|FW=0.6.0|CAPS=layout|LAYOUT=4"})
        dock = ";".join(f"{base64.b64encode(n.encode()).decode()},1,{base64.b64encode(b'Up').decode()}" for n in ("plex", "a,b"))
        feed.ingest({"k": "tx", "t": 2, "line": f"HB1|T=WORK|SEQ=9|DOCKEN=1|DOCK={dock}|VMSEN=1|VMS="})
        feed.ingest({"k": "rx", "t": 3, "line": "HB1|T=LAYOUT|OP=ERR|N=5|CODE=REF|MSG=" + base64.b64encode(b"line 2: x").decode()})
        feed.ingest({"k": "layout", "t": 4, "text": "Sent layout 5"})
        st = feed.layout_status()
        self.assertEqual(st["layout"], 4)
        self.assertEqual(st["caps"], ["layout"])
        self.assertEqual(st["names"], {"docker": ["plex", "a,b"], "vms": []})
        self.assertEqual(st["answer"], {"ok": False, "number": 5, "code": "REF", "message": "line 2: x", "at": 3.0})
        self.assertEqual(st["note"], {"text": "Sent layout 5", "at": 4.0})
        feed.ingest({"k": "tx", "t": 5, "line": "HB1|T=WORK|SEQ=10|DOCKEN=1|DOCKTXT=nginx/Up;redis/Exited"})
        self.assertEqual(feed.layout_status()["names"]["docker"], ["nginx", "redis"])


class Routes(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Path(self.tmp.name) / "config.json"
        seed = webui_default_cfg()
        seed["webui_session_secret"] = "test-session-secret"
        cfg.write_text(json.dumps(seed))
        env = mock.patch.dict(os.environ, {"WEBUI_CONFIG": str(cfg), "FIRMWARE_DATA_ROOT": os.path.join(self.tmp.name, "data")})
        env.start()
        self.addCleanup(env.stop)
        from esp_host_bridge.webui_app import create_app

        self.app = create_app(autostart_override=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.pub = self.app.extensions["host_bridge_runner"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_writes_from_another_site_are_refused(self) -> None:
        put = lambda **headers: self.client.put("/api/layout", json={"layout": L.default_layout().to_dict()},
                                                 headers=headers).status_code
        self.assertEqual(put(Origin="http://evil.example"), 403)
        self.assertEqual(put(Origin="null"), 403)
        self.assertEqual(put(Referer="http://evil.example/page"), 403)
        self.assertEqual(put(Origin="http://localhost"), 200)            # this page (the test client's host)
        self.assertEqual(put(), 200)                                      # no browser (curl)
        # The Ingress header counts only from Home Assistant's own proxy; sent from anywhere else it changes nothing.
        self.assertEqual(put(Origin="http://homeassistant.local:8123", **{"X-Ingress-Path": "/api/hassio_ingress/x"}), 403)
        from esp_host_bridge.telemetry.hostinfo import describe_host, using_host
        with using_host(describe_host({"ESP_HOST_BRIDGE_PLATFORM_MODE": "homeassistant"}, "Linux")):
            resp = self.client.put("/api/layout", json={"layout": L.default_layout().to_dict()},
                                   headers={"Origin": "http://homeassistant.local:8123", "X-Ingress-Path": "/api/hassio_ingress/x"},
                                   environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.client.get("/api/layout", headers={"Origin": "http://evil.example"}).status_code, 200)

    def test_draft_starts_as_default_and_is_kept(self) -> None:
        body = self.client.get("/api/layout").get_json()
        self.assertEqual(body["draft"], L.default_layout().to_dict())
        self.assertEqual(body["draft_text"], L.DEFAULT_TEXT)
        self.assertEqual(body["lists"]["icons"][0], "play")
        rich = L.parse(NO_PAGES).to_dict()
        resp = self.client.put("/api/layout", json={"layout": rich})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["text"], L.format_layout(L.parse(NO_PAGES)))
        self.assertEqual(self.client.get("/api/layout").get_json()["draft"], rich)
        self.assertEqual(Path(self.tmp.name, "display_layout.json").is_file(), True)

    def test_new_pages_refused(self) -> None:
        resp = self.client.put("/api/layout", json={"layout": L.parse(RICH).to_dict()})
        self.assertEqual((resp.status_code, resp.get_json()["code"]), (400, "PAGES"))
        layout_store.LayoutStore(Path(self.tmp.name, "display_layout.json")).save_draft(L.parse(RICH).to_dict())
        with mock.patch.object(self.pub, "send_layout", return_value=(True, "ok")) as send:
            self.assertEqual(self.client.post("/api/layout/send").status_code, 400)
        send.assert_not_called()

    def test_bad_layout_refused(self) -> None:
        bad = L.default_layout().to_dict()
        bad["homes"][0]["tiles"] = bad["homes"][0]["tiles"][:3]
        resp = self.client.put("/api/layout", json={"layout": bad})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "RULE")
        self.assertEqual(self.client.put("/api/layout", json={}).status_code, 400)

    def test_send_hands_the_agent_numbered_layouts(self) -> None:
        self.client.put("/api/layout", json={"layout": L.parse(NO_PAGES).to_dict()})
        with mock.patch.object(self.pub, "send_layout", return_value=(True, "ok")) as send:
            first = self.client.post("/api/layout/send").get_json()
            second = self.client.post("/api/layout/send").get_json()
        self.assertEqual((first["number"], second["number"]), (1, 2))
        self.assertEqual(send.call_args[0], (2, L.format_layout(L.parse(NO_PAGES))))
        body = self.client.get("/api/layout").get_json()
        self.assertEqual(body["sent"]["number"], 2)
        # The display's answer to that layout is kept with it.
        self.pub.display_feed.ingest({"k": "rx", "t": 9, "line": "HB1|T=LAYOUT|OP=OK|N=2"})
        self.assertEqual(self.client.get("/api/layout").get_json()["answer"]["ok"], True)
        self.assertEqual(layout_store.LayoutStore(Path(self.tmp.name, "display_layout.json")).load()["answer"]["number"], 2)

    def test_send_refused_without_agent_or_firmware(self) -> None:
        resp = self.client.post("/api/layout/send")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("agent is not running", resp.get_json()["message"])
        self.pub.display_feed.ingest({"k": "rx", "t": 1, "line": "HB1|T=DEV|PROTO=2|FW=0.5.1|CAPS=update,screenshot"})
        resp = self.client.post("/api/layout/send")
        self.assertEqual(resp.get_json()["code"], "FIRMWARE")

    def test_several_homes_need_a_display_that_takes_them(self) -> None:
        two = L.default_layout().to_dict()
        two["homes"].append({"grid": 4, "tiles": [{"place": "TL", "icon": "play", "page": "DOCKER"}]})
        self.assertEqual(self.client.put("/api/layout", json={"layout": two}).status_code, 200)
        self.pub.display_feed.ingest({"k": "rx", "t": 1, "line": "HB1|T=DEV|PROTO=2|FW=0.6.0|CAPS=update,layout|LAYOUT=0"})
        with mock.patch.object(self.pub, "send_layout", return_value=(True, "ok")) as send:
            resp = self.client.post("/api/layout/send")
            self.assertEqual(resp.status_code, 409)
            self.assertEqual(resp.get_json()["message"], "The display's firmware takes one HOME page; update it first")
            send.assert_not_called()
            self.pub.display_feed.ingest({"k": "rx", "t": 2, "line": "HB1|T=DEV|PROTO=2|FW=0.7.0|CAPS=update,layout,homes|LAYOUT=0"})
            self.assertEqual(self.client.post("/api/layout/send").status_code, 200)
            self.assertIn("HOME 4 TL:play:DOCKER", send.call_args[0][1])

    def test_a_draft_kept_with_one_home_reads_as_homes(self) -> None:
        store = layout_store.LayoutStore(Path(self.tmp.name, "display_layout.json"))
        old = L.default_layout().to_dict()
        old["home"] = old.pop("homes")[0]
        store.save_draft(old)
        self.assertEqual(self.client.get("/api/layout").get_json()["draft"], L.default_layout().to_dict())

    def test_default_puts_the_draft_back(self) -> None:
        self.client.put("/api/layout", json={"layout": L.parse(RICH).to_dict()})
        body = self.client.post("/api/layout/default").get_json()
        self.assertEqual(body["draft"], L.default_layout().to_dict())

    def test_editor_assets_served(self) -> None:
        for name in ("pages_model.js", "pages_editor.js", "pages_editor.css", "pages_icons.ttf"):
            self.assertEqual(self.client.get(f"/pages-editor/{name}").status_code, 200, name)
        self.assertEqual(self.client.get("/pages-editor/make_icons.py").status_code, 404)

    def test_agent_started_with_the_store(self) -> None:
        self.assertEqual(self.pub.layout_file, Path(self.tmp.name, "display_layout.json"))


class PackageData(unittest.TestCase):
    def test_every_served_file_is_installed(self) -> None:
        # pip installs only the data files pyproject.toml names; a web asset left out works from the repo and is
        # missing once installed (the Pages tab's script and font were, once).
        import fnmatch
        import tomllib

        core = Path(__file__).resolve().parents[1]
        patterns = tomllib.loads((core / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["esp_host_bridge"]
        package = core / "esp_host_bridge"
        for path in package.rglob("*"):
            if path.suffix not in (".js", ".css", ".wasm", ".json", ".ttf") or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(package).as_posix()
            with self.subTest(rel):
                self.assertTrue(any(fnmatch.fnmatch(rel, p) for p in patterns), f"{rel} is not in package-data")


if __name__ == "__main__":
    unittest.main()
