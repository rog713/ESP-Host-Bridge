"""Runs the HB1 contract vectors (contracts/hb1/vectors) against both halves of the link.

The Python half: build_hb1_frame and parse_hb1_line from runtime.py. The C half:
the display's parser, firmware/app/main/link/hb1.c, compiled here with the Mac's C compiler and called through
ctypes (skipped where there is no compiler or no firmware tree, as in the packaged copies).
"""

from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from esp_host_bridge.runtime import build_hb1_frame, parse_hb1_line

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "contracts" / "hb1" / "vectors"
HB1_C = REPO / "firmware" / "app" / "main" / "link" / "hb1.c"


def _load(name: str) -> dict:
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


@unittest.skipUnless(VECTORS.is_dir(), "contract vectors not in this tree")
class Hb1PythonContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frames = _load("frames.json")

    def test_builder_matches_vectors(self) -> None:
        for case in self.frames["build"]:
            with self.subTest(case["name"]):
                fields = {key: value for key, value in case["fields"]}
                self.assertEqual(build_hb1_frame(case["type"], case["seq"], **fields), case["line"] + "\n")

    def test_parser_matches_vectors(self) -> None:
        for case in self.frames["parse"]:
            with self.subTest(case["name"]):
                parsed = parse_hb1_line(case["line"])
                self.assertIsNotNone(parsed)
                frame_type, fields = parsed
                self.assertEqual(frame_type, case["type"])
                self.assertEqual(fields, case["fields"])
                for key in case["missing"]:
                    self.assertNotIn(key, fields)

    def test_parser_rejects_non_frames(self) -> None:
        for case in self.frames["reject"] + self.frames["no_type"]:
            with self.subTest(case["name"]):
                self.assertIsNone(parse_hb1_line(case["line"]))


def _compile_c_parser() -> "ctypes.CDLL | None":
    compiler = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if compiler is None or not HB1_C.is_file():
        return None
    out_dir = Path(tempfile.mkdtemp(prefix="hb1_c_"))
    library = out_dir / "libhb1.so"
    result = subprocess.run(
        [compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-O1", str(HB1_C), "-o", str(library)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError("hb1.c does not compile:\n" + result.stderr)
    lib = ctypes.CDLL(str(library))
    lib.hb1_is_frame.argtypes = [ctypes.c_char_p]
    lib.hb1_is_frame.restype = ctypes.c_bool
    lib.hb1_get.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.hb1_get.restype = ctypes.c_bool
    lib.hb1_get_u32.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_ulong)]
    lib.hb1_get_u32.restype = ctypes.c_bool
    lib.hb1_sanitize.argtypes = [ctypes.c_char_p]
    lib.hb1_sanitize.restype = None
    return lib


@unittest.skipUnless(VECTORS.is_dir() and HB1_C.is_file(), "firmware tree not present")
class Hb1DisplayParserContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.lib = _compile_c_parser()
        if cls.lib is None:
            raise unittest.SkipTest("no C compiler")
        cls.frames = _load("frames.json")

    def _get(self, line: str, key: str, size: int = 8192):
        out = ctypes.create_string_buffer(size)
        found = self.lib.hb1_get(line.encode("utf-8"), key.encode("ascii"), out, size)
        return found, out.value.decode("utf-8")

    def test_display_reads_every_vector_field(self) -> None:
        for case in self.frames["parse"]:
            with self.subTest(case["name"]):
                self.assertTrue(self.lib.hb1_is_frame(case["line"].encode("utf-8")))
                self.assertEqual(self._get(case["line"], "T"), (True, case["type"]))
                for key, value in case["fields"].items():
                    self.assertEqual(self._get(case["line"], key), (True, value), key)
                for key in case["missing"]:
                    self.assertFalse(self._get(case["line"], key)[0], key)

    def test_display_ignores_non_frames(self) -> None:
        for case in self.frames["reject"]:
            with self.subTest(case["name"]):
                self.assertFalse(self.lib.hb1_is_frame(case["line"].encode("utf-8")))
        for case in self.frames["no_type"]:
            with self.subTest(case["name"]):
                self.assertFalse(self._get(case["line"], "T")[0])

    def test_display_cuts_long_values_and_terminates(self) -> None:
        self.assertEqual(self._get("HB1|T=SYS|IFACE=abcdefgh", "IFACE", 4), (True, "abc"))

    def test_display_numbers(self) -> None:
        value = ctypes.c_ulong(0)
        self.assertTrue(self.lib.hb1_get_u32(b"HB1|T=UPD|OFF=4294967295", b"OFF", ctypes.byref(value)))
        self.assertEqual(value.value, 4294967295)
        for bad in (b"HB1|T=UPD|OFF=", b"HB1|T=UPD|OFF=12a", b"HB1|T=UPD|OFF=4294967296", b"HB1|T=UPD|OFF=-1"):
            self.assertFalse(self.lib.hb1_get_u32(bad, b"OFF", ctypes.byref(value)), bad)

    def test_display_sanitize(self) -> None:
        for case in self.frames["sanitize"]:
            with self.subTest(case["name"]):
                buf = ctypes.create_string_buffer(case["in"].encode("utf-8"))
                self.lib.hb1_sanitize(buf)
                self.assertEqual(buf.value.decode("utf-8"), case["out"])


@unittest.skipUnless((REPO / "firmware" / "app" / "tests" / "run_host_tests.py").is_file(), "firmware tree not present")
class FirmwareHostTests(unittest.TestCase):
    """The firmware's own C tests (state, timing, settings, wake packet), which read the same vectors."""

    def test_firmware_host_tests_pass(self) -> None:
        if shutil.which("cc") is None and shutil.which("clang") is None and shutil.which("gcc") is None:
            self.skipTest("no C compiler")
        runner = REPO / "firmware" / "app" / "tests" / "run_host_tests.py"
        result = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_firmware_touch_tests_pass(self) -> None:
        # A scripted finger on the real UI: swipes never tap, taps and holds need a still finger, a swipe never
        # sends Shutdown. Needs LVGL's sources (fetched by the firmware build).
        if shutil.which("cc") is None and shutil.which("clang") is None:
            self.skipTest("no C compiler")
        if not (REPO / "firmware" / "app" / "managed_components" / "lvgl__lvgl").is_dir():
            self.skipTest("LVGL sources not fetched")
        runner = REPO / "firmware" / "app" / "tests" / "render" / "run_render.py"
        result = subprocess.run([sys.executable, str(runner), "--touch"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
