"""The display panel module the web page runs (esp_host_bridge/display_panel, built by firmware/wasm/build.py).

- It was built from the display's current UI code: the manifest's digest of its sources must match the tree.
- Under node: fed the frames Host Bridge sends, it draws the display's page and reports what it drew where; a
  screenshot of exactly that picture, through the contract's coding and Host Bridge's assembler, compares as
  "Matches the display exactly", and a changed one is caught with its place marked.

The renders themselves are compared with the firmware's Mac renders, scene by scene, by build.py.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from esp_host_bridge import hb1_shot
from esp_host_bridge.runtime import parse_hb1_line

HERE = Path(__file__).resolve().parent
PANEL = HERE.parent / "esp_host_bridge" / "display_panel"
REPO = HERE.parents[2]
WASM_SRC = REPO / "firmware" / "wasm"

T0 = 1_796_400_000.0


def _feed(view: str = "DOCKER") -> list[dict]:
    """A minute of a version 2 link as the agent writes it: HELLO, SYS each second, WORK, and the display's VIEW."""
    b64 = lambda s: base64.b64encode(s.encode()).decode()
    entries = [{"t": T0, "dir": "tx", "line": "HB1|T=HELLO|SEQ=1|SESSION=T1|HOSTNAME=host-a|PWR=RUNNING|PROTO=2|"
                                             f"TIME={int(T0)}|TZ=-360"}]
    for i in range(60):
        entries.append({"t": T0 + 1 + i, "dir": "tx",
                        "line": f"HB1|T=SYS|SEQ={i + 2}|MODE=GENERIC|CPU={10 + i % 7}.0|MEM=55.0|TEMP=48.0|TEMPAV=1|"
                                f"UP={9000 + i}|RX={2000 + i * 10}|TX=500|IFACE=en0|WOLMAC=|DISK=|DISKTAV=0|DISKPCT=71.0"})
    dock = ";".join(f"{b64(n)},{r},{b64(s)}" for n, r, s in [("web", 1, "Up 2 days"), ("db/primary", 1, "Up 2 days"),
                                                               ("old", 0, "Exited (0)")])
    entries.append({"t": T0 + 30.5, "dir": "tx", "line": f"HB1|T=WORK|SEQ=99|DOCKEN=1|DOCK={dock}|VMSEN=0|VMS="})
    entries.append({"t": T0 + 31, "dir": "rx", "line": f"HB1|T=VIEW|PAGE={view}"})
    entries.sort(key=lambda e: e["t"])
    return entries


@unittest.skipUnless((PANEL / "manifest.json").is_file(), "no display panel module in this tree")
class PanelModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads((PANEL / "manifest.json").read_text())

    def test_files_are_the_ones_built(self) -> None:
        for name, key in (("hk_panel.js", "js_sha256"), ("hk_panel.wasm", "wasm_sha256")):
            self.assertEqual(hashlib.sha256((PANEL / name).read_bytes()).hexdigest(), self.manifest[key], name)

    @unittest.skipUnless((WASM_SRC / "panel_sources.py").is_file(), "no firmware tree beside this package")
    def test_built_from_the_current_ui_code(self) -> None:
        sys.path.insert(0, str(WASM_SRC))
        try:
            import panel_sources
        finally:
            sys.path.remove(str(WASM_SRC))
        self.assertEqual(panel_sources.sources_sha256(), self.manifest["sources_sha256"],
                         "the display's UI code changed: run python3 firmware/wasm/build.py")


@unittest.skipUnless((PANEL / "hk_panel.wasm").is_file() and shutil.which("node"), "needs the module and node")
class PanelUnderNodeTests(unittest.TestCase):
    def run_panel(self, request: dict) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(request, fh)
        try:
            done = subprocess.run(["node", str(HERE / "display_panel_node.mjs"), str(PANEL), fh.name],
                                  capture_output=True, text=True, timeout=120)
        finally:
            Path(fh.name).unlink()
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return json.loads(done.stdout)

    def shot_of(self, frame_b64: str, page: str, layers: list[str]) -> dict:
        """The panel's own picture as the display would send it, read back by Host Bridge's assembler."""
        raw = base64.b64decode(frame_b64)
        pixels = list(memoryview(raw).cast("H"))
        asm = hb1_shot.ShotAssembler()
        shot = None
        for line in hb1_shot.encode_lines(pixels, 456, 280, shot_id=1, page=page, layers=layers):
            shot = asm.feed(parse_hb1_line(line)[1]) or shot
        self.assertIsNotNone(shot, asm.error)
        return shot.as_dict()

    def test_draws_the_reported_page_from_the_feed(self) -> None:
        out = self.run_panel({"entries": _feed(), "view": "DOCKER", "at_ms": (T0 + 60) * 1000})
        self.assertTrue(out["shown"] and out["rgba_ok"])
        self.assertEqual(out["describe"], {"page": "DOCKER", "layers": []})
        self.assertEqual(out["fed"], 63)
        for name in ("web", "db/primary", "old"):
            self.assertIn(name, out["labels"])

    def test_screenshot_comparison(self) -> None:
        at = (T0 + 60) * 1000
        out = self.run_panel({"entries": _feed(), "view": "INFO_2", "at_ms": at})
        shot = self.shot_of(out["frame"], "INFO_2", [])
        same = self.run_panel({"entries": _feed(), "view": "INFO_2", "at_ms": at, "shot": shot})
        self.assertEqual(same["diff"]["pixels"], 0)
        self.assertEqual(same["verdict"], {"ok": True, "text": "Matches the display exactly"})
        # Change a 10 x 4 block of the display's picture: caught, and marked where it is.
        raw = bytearray(base64.b64decode(shot["rgb565"]))
        for y in range(100, 104):
            for x in range(200, 210):
                raw[(y * 456 + x) * 2] ^= 0xFF
        shot["rgb565"] = base64.b64encode(bytes(raw)).decode()
        moved = self.run_panel({"entries": _feed(), "view": "INFO_2", "at_ms": at, "shot": shot})
        self.assertEqual(moved["diff"]["pixels"], 40)
        self.assertFalse(moved["verdict"]["ok"])
        self.assertIn("40 pixels", moved["verdict"]["text"])
        for box in moved["diff"]["boxes"]:
            self.assertTrue(box["x"] <= 209 and box["x"] + box["w"] > 200 and box["y"] <= 103 and box["y"] + box["h"] > 100)
        # A different page, or something over the page on the display, is said in words.
        other = self.run_panel({"entries": _feed(), "view": "HOME", "at_ms": at, "shot": {**shot, "page": "INFO_2"}})
        self.assertIn("Different page", other["verdict"]["text"])
        saver = self.run_panel({"entries": _feed(), "view": "INFO_2", "at_ms": at, "shot": {**shot, "layers": ["SAVER"]}})
        self.assertIn("the screensaver", saver["verdict"]["text"])


if __name__ == "__main__":
    unittest.main()
