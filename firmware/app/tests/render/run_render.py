#!/usr/bin/env python3
"""Renders the display's pages to PNG on the Mac, from the real ui/ and state/ code and LVGL 9.4.

  python3 tests/render/run_render.py                 # every scene, into build-render/png
  python3 tests/render/run_render.py docker          # only scenes whose name contains "docker"
  python3 tests/render/run_render.py --sheet         # also a contact sheet of every scene (sheet.png)
  python3 tests/render/run_render.py --touch         # the touch tests instead: a scripted finger on the real UI

LVGL is compiled once into build-render/lvgl (kept between runs); the UI and state code every run. The scenes are in
tests/render/render_pages.c.
"""

from __future__ import annotations

import concurrent.futures
import os
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
MAIN = APP / "main"
LVGL = APP / "managed_components" / "lvgl__lvgl"
RENDER = APP / "tests" / "render"
OUT = APP / "build-render"
CC = shutil.which("cc") or shutil.which("clang")
FLAGS = ["-std=gnu11", "-O1", "-g0", "-DLV_CONF_INCLUDE_SIMPLE", f"-I{RENDER}", f"-I{LVGL}", f"-I{LVGL / 'src'}"]


def compile_one(src: Path, obj: Path, extra: list[str]) -> str | None:
    obj.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([CC, *FLAGS, *extra, "-c", str(src), "-o", str(obj)], capture_output=True, text=True)
    return None if result.returncode == 0 else f"{src}:\n{result.stderr}"


def build_lvgl() -> list[Path]:
    stamp = OUT / "lvgl" / ".conf"
    conf = (RENDER / "lv_conf.h").read_text()
    if not stamp.is_file() or stamp.read_text() != conf:
        shutil.rmtree(OUT / "lvgl", ignore_errors=True)
    sources = [p for p in (LVGL / "src").rglob("*.c")]
    jobs = []
    objs = []
    for src in sources:
        obj = OUT / "lvgl" / (str(src.relative_to(LVGL)).replace("/", "_") + ".o")
        objs.append(obj)
        if not obj.is_file():
            jobs.append((src, obj))
    if jobs:
        print(f"compiling LVGL ({len(jobs)} files, once)")
        with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as pool:
            errors = [e for e in pool.map(lambda j: compile_one(j[0], j[1], ["-w"]), jobs) if e]
        if errors:
            print("\n".join(errors[:5]))
            sys.exit(1)
        stamp.write_text(conf)
    return objs


def build_renderer(lvgl_objs: list[Path]) -> Path:
    sources = (sorted((MAIN / "ui").glob("*.c")) + [MAIN / "ui" / "fonts" / "ui_font_data.c"] +
               sorted((MAIN / "state").glob("*.c")) + [MAIN / "link" / "hb1.c", MAIN / "net" / "wol_packet.c",
                                                     RENDER / "render_pages.c"])
    include = [f"-I{MAIN / d}" for d in ("ui", "state", "link", "net")]
    warn = ["-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", "-Wno-missing-field-initializers"]
    jobs = [(src, OUT / "app" / (src.stem + ".o")) for src in sources]
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as pool:
        errors = [e for e in pool.map(lambda j: compile_one(j[0], j[1], include + warn), jobs) if e]
    if errors:
        print("\n".join(errors))
        sys.exit(1)
    exe = OUT / "render_pages"
    result = subprocess.run([CC, *[str(o) for _, o in jobs], *map(str, lvgl_objs), "-lm", "-o", str(exe)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stderr)
        sys.exit(1)
    return exe


def read_ppm(path: Path) -> tuple[int, int, bytes]:
    data = path.read_bytes()
    parts = data.split(b"\n", 3)
    w, h = map(int, parts[1].split())
    return w, h, parts[3]


def write_png(path: Path, w: int, h: int, rgb: bytes) -> None:
    raw = b"".join(b"\x00" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def contact_sheet(pngs: list[tuple[str, int, int, bytes]], path: Path) -> None:
    cols, pad = 4, 8
    w, h = pngs[0][1], pngs[0][2]
    rows = (len(pngs) + cols - 1) // cols
    sw, sh = cols * (w + pad) + pad, rows * (h + pad) + pad
    sheet = bytearray(b"\x30" * (sw * sh * 3))
    for i, (_, _, _, rgb) in enumerate(pngs):
        ox, oy = pad + (i % cols) * (w + pad), pad + (i // cols) * (h + pad)
        for y in range(h):
            start = ((oy + y) * sw + ox) * 3
            sheet[start:start + w * 3] = rgb[y * w * 3:(y + 1) * w * 3]
    write_png(path, sw, sh, bytes(sheet))


def main() -> int:
    if CC is None:
        print("no C compiler")
        return 1
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    only = args[0] if args else ""
    exe = build_renderer(build_lvgl())
    if "--touch" in sys.argv:
        run = subprocess.run([str(exe), "touch"], capture_output=True, text=True)
        sys.stdout.write(run.stdout[-4000:])
        sys.stderr.write(run.stderr[-2000:])
        return run.returncode
    ppm_dir = OUT / "ppm"
    png_dir = OUT / "png"
    shutil.rmtree(ppm_dir, ignore_errors=True)
    ppm_dir.mkdir(parents=True)
    png_dir.mkdir(parents=True, exist_ok=True)
    run = subprocess.run([str(exe), str(ppm_dir)] + ([only] if only else []), capture_output=True, text=True)
    sys.stdout.write(run.stdout[-2000:])
    if run.returncode != 0:
        print(run.stderr[-4000:])
        return 1
    pngs = []
    for ppm in sorted(ppm_dir.glob("*.ppm")):
        w, h, rgb = read_ppm(ppm)
        write_png(png_dir / (ppm.stem + ".png"), w, h, rgb)
        pngs.append((ppm.stem, w, h, rgb))
    if "--sheet" in sys.argv and pngs:
        contact_sheet(pngs, OUT / "sheet.png")
        print(f"sheet: {OUT / 'sheet.png'}")
    print(f"{len(pngs)} PNGs in {png_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
