"""The screenshot vectors (contracts/hb1/vectors/shot.json) against Host Bridge's half: the RLE16 coder and decoder,
the assembler that reads the display's SHOT lines back into a checked picture, and the PNG it serves."""

from __future__ import annotations

import json
import struct
import unittest
import zlib
from pathlib import Path

from esp_host_bridge import hb1_shot
from esp_host_bridge.runtime import parse_hb1_line

REPO = Path(__file__).resolve().parents[3]
SHOT = REPO / "contracts" / "hb1" / "vectors" / "shot.json"


def _fields(line: str) -> dict:
    parsed = parse_hb1_line(line)
    assert parsed is not None and parsed[0] == "SHOT", line
    return parsed[1]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@unittest.skipUnless(SHOT.is_file(), "contract vectors not in this tree")
class ShotVectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.v = json.loads(SHOT.read_text(encoding="utf-8"))

    def test_request(self) -> None:
        from esp_host_bridge.runtime import RuntimeState
        from esp_host_bridge import hb1_v2

        state = RuntimeState()
        state.hb1_seq = 11
        self.assertEqual(hb1_v2.build_frame("SHOT", hb1_shot.request_fields(), state), self.v["get"] + "\n")

    def test_rle_codes_and_decodes(self) -> None:
        for case in self.v["rle"]:
            with self.subTest(case["name"]):
                coded = bytes.fromhex(case["coded"])
                self.assertEqual(hb1_shot.encode_row(case["pixels"]), coded)
                row, end = hb1_shot.decode_row(coded, 0, len(case["pixels"]))
                self.assertEqual(row, case["pixels"])
                self.assertEqual(end, len(coded))

    def test_rle_packets_by_hand(self) -> None:
        # Read independently of the coder: header 0x81 = a repeat of 3, header 0x02 = 3 pixels as they are.
        row, end = hb1_shot.decode_row(bytes([0x81, 0x34, 0x12, 0x02, 1, 0, 2, 0, 3, 0]), 0, 6)
        self.assertEqual(row, [0x1234] * 3 + [1, 2, 3])
        self.assertEqual(end, 10)

    def test_images_encode_to_the_vector_lines(self) -> None:
        for img in self.v["images"]:
            with self.subTest(img["name"]):
                lines = hb1_shot.encode_lines(img["pixels"], img["w"], img["h"], shot_id=img["id"], page=img["page"],
                                              layers=img["layers"], chunk_max=img["chunk_max"], ms=img["ms"])
                self.assertEqual(lines, img["lines"])
                for line in lines:
                    if "OP=DATA" in line:
                        import base64
                        self.assertLessEqual(len(base64.b64decode(_fields(line)["D"])), img["chunk_max"])

    def test_assembler_reads_the_images(self) -> None:
        for img in self.v["images"]:
            with self.subTest(img["name"]):
                asm = hb1_shot.ShotAssembler()
                results = [asm.feed(_fields(line)) for line in img["lines"]]
                self.assertTrue(all(r is None for r in results[:-1]))
                shot = results[-1]
                self.assertIsNotNone(shot, asm.error)
                self.assertEqual((shot.width, shot.height, shot.page, shot.layers, shot.shot_id, shot.draw_ms),
                                 (img["w"], img["h"], img["page"], img["layers"], img["id"], img["ms"]))
                self.assertEqual(list(struct.unpack(f"<{img['w'] * img['h']}H", shot.pixels)), img["pixels"])
                self.assertEqual(shot.crc, img["crc"])
                self.assertEqual(f"{zlib.crc32(shot.pixels) & 0xFFFFFFFF:08x}", img["crc"])

    def test_assembler_drops_the_bad_answers(self) -> None:
        for case in self.v["bad"]:
            with self.subTest(case["name"]):
                asm = hb1_shot.ShotAssembler()
                results = [asm.feed(_fields(line)) for line in case["lines"]]
                self.assertTrue(all(r is None for r in results))
                self.assertNotEqual(asm.error, "")

    def test_full_screen_lines_stay_under_the_host_line_limit(self) -> None:
        # Worst case for the coder: no two neighbours equal anywhere.
        w, h = 456, 280
        pixels = [(x * 7 + y * 13 + (x * y) % 5) & 0xFFFF for y in range(h) for x in range(w)]
        lines = hb1_shot.encode_lines(pixels, w, h, shot_id=3, page="HOME")
        self.assertLess(max(len(line) for line in lines), 3700)
        asm = hb1_shot.ShotAssembler()
        shot = None
        for line in lines:
            shot = asm.feed(_fields(line)) or shot
        self.assertIsNotNone(shot, asm.error)
        self.assertEqual(shot.pixels, hb1_shot.pack_pixels(pixels))

    def test_gives_up_after_quiet(self) -> None:
        img = self.v["images"][0]
        clock = FakeClock()
        asm = hb1_shot.ShotAssembler(clock)
        asm.feed(_fields(img["lines"][0]))
        self.assertTrue(asm.busy())
        clock.now += hb1_shot.GIVE_UP_S + 0.1
        self.assertFalse(asm.busy())
        self.assertIn("nothing for", asm.error)
        for line in img["lines"][1:]:
            self.assertIsNone(asm.feed(_fields(line)))

    def test_png(self) -> None:
        img = self.v["images"][1]
        png = hb1_shot.png_of(hb1_shot.pack_pixels(img["pixels"]), img["w"], img["h"])
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        width, height = struct.unpack(">II", png[16:24])
        self.assertEqual((width, height), (3, 2))
        idat = png.index(b"IDAT")
        size = struct.unpack(">I", png[idat - 4:idat])[0]
        raw = zlib.decompress(png[idat + 4:idat + 4 + size])
        self.assertEqual(raw[:10], bytes([0, 0, 255, 0, 0, 255, 0, 0, 255, 0]))   # 0x07E0 is pure green


if __name__ == "__main__":
    unittest.main()
