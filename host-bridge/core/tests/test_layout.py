"""The layout vectors (contracts/hb1/vectors/layout.json) against Host Bridge's half: the reader and its checks, the
canonical text, the editor's JSON, the T=LAYOUT frames and the display's answers."""

from __future__ import annotations

import base64
import json
import unittest
import zlib
from pathlib import Path

from esp_host_bridge import layout as L
from esp_host_bridge.runtime import parse_hb1_line

REPO = Path(__file__).resolve().parents[3]
VECTORS = json.loads((REPO / "contracts" / "hb1" / "vectors" / "layout.json").read_text(encoding="utf-8"))


class LayoutVectors(unittest.TestCase):
    def test_default_is_the_contract_default(self) -> None:
        self.assertEqual(L.DEFAULT_TEXT, VECTORS["default"])
        self.assertEqual(L.format_layout(L.default_layout()), L.DEFAULT_TEXT)

    def test_good_layouts_read_as_expected(self) -> None:
        for case in VECTORS["good"]:
            with self.subTest(case["name"]):
                got = L.parse(case["text"]).to_dict()
                exp = case["expect"]
                self.assertEqual([[h["grid"], len(h["tiles"])] for h in got["homes"]], exp["homes"])
                self.assertEqual(got["ring"], exp["ring"])
                self.assertEqual(got["pages"], exp["pages"])

    def test_good_layouts_survive_text_and_json(self) -> None:
        for case in VECTORS["good"]:
            with self.subTest(case["name"]):
                layout = L.parse(case["text"])
                text = L.format_layout(layout)
                self.assertEqual(L.parse(text).to_dict(), layout.to_dict())
                self.assertEqual(L.format_layout(L.from_dict(layout.to_dict())), text)

    def test_bad_layouts_are_refused_with_the_contract_code(self) -> None:
        for case in VECTORS["bad"]:
            with self.subTest(case["name"]):
                with self.assertRaises(L.LayoutError) as caught:
                    L.parse(case["text"])
                self.assertEqual(caught.exception.code, case["code"], str(caught.exception))

    def test_frames(self) -> None:
        fr = VECTORS["frames"]
        self.assertEqual(L.frames(fr["text"], fr["n"]), fr["lines"])
        raw = b""
        for line in fr["lines"]:
            self.assertLess(len(line), 4096)
            kind, fields = parse_hb1_line(line)
            self.assertEqual(kind, "LAYOUT")
            if fields["OP"] == "DATA":
                self.assertEqual(int(fields["OFF"]), len(raw))
                raw += base64.b64decode(fields["D"])
        begin = parse_hb1_line(fr["lines"][0])[1]
        self.assertEqual(int(begin["SIZE"]), len(raw))
        self.assertEqual(begin["CRC"], f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}")
        self.assertEqual(raw.decode("utf-8"), fr["text"])

    def test_answers(self) -> None:
        for case in VECTORS["frames"]["answers"]:
            with self.subTest(case["line"]):
                answer = L.parse_answer(parse_hb1_line(case["line"])[1])
                self.assertEqual(answer["ok"], case["ok"])
                self.assertEqual(answer["number"], case["n"])
                self.assertEqual(answer["code"], case["code"])
                self.assertEqual(answer["message"], case.get("message", ""))

    def test_a_draft_kept_with_one_home(self) -> None:
        # Drafts saved before several HOME pages hold "home"; they read as one HOME page.
        old = L.default_layout().to_dict()
        old["home"] = old.pop("homes")[0]
        self.assertEqual(L.format_layout(L.from_dict(old)), L.DEFAULT_TEXT)

    def test_a_draft_with_six_places_splits(self) -> None:
        # Six places were dropped (too small on this display): the middle tiles move to a new HOME page after it.
        tile = lambda place, icon, page: {"place": place, "icon": icon, "page": page}
        old = L.default_layout().to_dict()
        old["homes"] = [{"grid": 6, "tiles": [tile("TL", "vms", "VMS"), tile("TM", "play", "DOCKER"),
                                               tile("BM", "gauge", "INFO_2"), tile("BR", "settings", "SETTINGS_1")]}]
        split = L.from_dict(old).to_dict()["homes"]
        self.assertEqual([[t["place"] + ":" + t["page"] for t in h["tiles"]] for h in split],
                         [["TL:VMS", "BR:SETTINGS_1"], ["TL:DOCKER", "TR:INFO_2"]])
        self.assertTrue(all(h["grid"] == 4 for h in split))

    def test_editor_json_refusals(self) -> None:
        good = L.default_layout().to_dict()
        for mutate, code in [
            (lambda d: d["homes"][0]["tiles"].pop(3), "RULE"),
            (lambda d: d["pages"].append({"id": "P1", "kind": "DOCKER", "title": "Media", "items": []}), "FORMAT"),
            (lambda d: d.update(ring=[]), "FORMAT"),
            (lambda d: d["homes"][0]["tiles"].append({"place": "TL", "icon": "play", "page": "DOCKER"}), "LIMIT"),
            (lambda d: d["homes"][0]["tiles"][0].update(icon="a b"), "FORMAT"),
            (lambda d: d.pop("homes"), "FORMAT"),
            (lambda d: d.update(homes=d["homes"] * 5), "LIMIT"),
            (lambda d: d["homes"].append({"grid": 4, "tiles": []}), "FORMAT"),
        ]:
            data = json.loads(json.dumps(good))
            mutate(data)
            with self.assertRaises(L.LayoutError) as caught:
                L.from_dict(data)
            self.assertEqual(caught.exception.code, code, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
