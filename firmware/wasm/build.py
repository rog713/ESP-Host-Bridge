#!/usr/bin/env python3
"""Builds the display panel for the Host Bridge web page: the display's own ui/ and state/ code (with LVGL 9.4)
compiled to WebAssembly, and checks that it draws exactly what the Mac renders draw. Never part of a display image.

    python3 firmware/wasm/build.py [--jobs N]

In order:
1. the Mac renders (firmware/app/tests/render/run_render.py): every scene as PPM, and the host lines the replayable
   scenes are made of (render_pages lines);
2. LVGL, the UI, the state code and hk_panel.c with emcc (objects kept in firmware/wasm/build/ between runs);
3. the render scenes themselves (render_pages.c) built with emcc and run under node: all of them must equal the Mac's
   renders byte for byte (the same code drawing the same thing through another compiler);
4. the panel module under node (check.mjs): the replayable scenes fed through the panel's API as lines must equal the
   Mac's renders too, and what was drawn where (hkp_hits) must name what is on the page;
5. hk_panel.js, hk_panel.wasm and manifest.json into host-bridge/core/esp_host_bridge/display_panel/.

Needs emsdk 7.0.1 in ~/Developer/emsdk (or $EMSDK), managed_components (an idf.py build of firmware/app), node.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import panel_sources  # noqa: E402

APP = panel_sources.APP
MAIN = panel_sources.MAIN
REPO = HERE.parents[1]
LVGL = APP / "managed_components" / "lvgl__lvgl"
RENDER = APP / "tests" / "render"
WORK = HERE / "build"
OUT_DIR = REPO / "host-bridge" / "core" / "esp_host_bridge" / "display_panel"
EXPORTS = ("hkp_init", "hkp_reset", "hkp_feed", "hkp_advance", "hkp_tick_1s", "hkp_show", "hkp_view", "hkp_describe",
           "hkp_render", "hkp_frame565", "hkp_width", "hkp_height", "hkp_hits", "hkp_layout", "malloc", "free")


def emsdk_env() -> tuple[str, dict[str, str]]:
    root = Path(os.environ.get("EMSDK") or Path.home() / "Developer" / "emsdk")
    emcc = root / "upstream" / "emscripten" / "emcc"
    if not emcc.exists():
        sys.exit(f"build.py: no emcc at {emcc}; install emsdk {panel_sources.EMSDK_VERSION} in {root}")
    env = dict(os.environ, EMSDK=str(root), EM_CONFIG=str(root / ".emscripten"))
    env["PATH"] = os.pathsep.join([str(root), str(root / "upstream" / "emscripten"), env.get("PATH", "")])
    first = subprocess.run([str(emcc), "--version"], capture_output=True, text=True, env=env).stdout.splitlines()[:1]
    if not first or not re.search(rf"\b{re.escape(panel_sources.EMSDK_VERSION)}\b", first[0]):
        sys.exit(f"build.py: emcc is not {panel_sources.EMSDK_VERSION}: {first}")
    return str(emcc), env


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def mac_renders() -> tuple[Path, str]:
    done = run([sys.executable, str(RENDER / "run_render.py")], cwd=APP)
    if done.returncode != 0:
        sys.exit(f"build.py: the Mac renders failed:\n{done.stdout[-1500:]}{done.stderr[-1500:]}")
    lines = run([str(APP / "build-render" / "render_pages"), "lines"])
    if lines.returncode != 0:
        sys.exit(f"build.py: render_pages lines failed: {lines.stderr[-800:]}")
    return APP / "build-render" / "ppm", lines.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    args = parser.parse_args()
    emcc, env = emsdk_env()
    if not (LVGL / "src").is_dir():
        sys.exit(f"build.py: no LVGL in {LVGL} (run an idf.py build of firmware/app first)")
    if shutil.which("node") is None:
        sys.exit("build.py: node is needed for the checks")
    digest = panel_sources.sources_sha256()

    # 1. The Mac renders.
    ppm_dir, scene_lines = mac_renders()
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "scenes.txt").write_text(scene_lines)

    # 2. Everything with emcc. LVGL's objects are kept while its configuration and the flags stay the same.
    flags = ["-std=gnu11", "-O2", f"-ffile-prefix-map={HERE.parents[1]}=.", "-DLV_CONF_INCLUDE_SIMPLE", f"-I{RENDER}", f"-I{LVGL}", f"-I{LVGL / 'src'}"]
    include = [f"-I{MAIN / d}" for d in ("ui", "state", "link", "net")]
    stamp = WORK / "lvgl" / ".stamp"
    key = (RENDER / "lv_conf.h").read_text() + " ".join(flags) + panel_sources.EMSDK_VERSION + panel_sources.lvgl_version()
    if not stamp.is_file() or stamp.read_text() != key:
        shutil.rmtree(WORK / "lvgl", ignore_errors=True)
    units = [(src, WORK / "lvgl" / (str(src.relative_to(LVGL)).replace("/", "_") + ".o"), flags + ["-w"])
             for src in sorted((LVGL / "src").rglob("*.c"))]
    app_sources = (sorted((MAIN / "ui").glob("*.c")) + [MAIN / "ui" / "fonts" / "ui_font_data.c"] +
                   sorted((MAIN / "state").glob("*.c")) + [MAIN / "link" / "hb1.c", MAIN / "net" / "wol_packet.c"])
    warn = ["-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", "-Wno-missing-field-initializers"]
    app_units = [(src, WORK / "app" / (src.stem + ".o"), flags + include + warn) for src in app_sources]
    panel_unit = (HERE / "hk_panel.c", WORK / "app" / "hk_panel.o", flags + include + warn)
    render_unit = (RENDER / "render_pages.c", WORK / "app" / "render_pages.o", flags + include + warn)

    def compile_unit(unit) -> str | None:
        src, obj, unit_flags = unit
        obj.parent.mkdir(parents=True, exist_ok=True)
        done = run([emcc, "-c", *unit_flags, str(src), "-o", str(obj)], env=env)
        return None if done.returncode == 0 else f"{src.name}: {done.stderr[-1500:]}"

    todo = [u for u in units if not u[1].is_file()] + app_units + [panel_unit, render_unit]
    print(f"compiling {len(todo)} units with emcc")
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        errors = [e for e in pool.map(compile_unit, todo) if e]
    if errors:
        print("\n".join(errors[:4]))
        sys.exit("build.py: a unit did not compile")
    stamp.write_text(key)
    common = [str(u[1]) for u in units + app_units]

    module = WORK / "module"
    module.mkdir(exist_ok=True)
    js = module / "hk_panel.js"
    done = run([emcc, *common, panel_unit[1].as_posix(), "-O2", "-lm", "-sMODULARIZE=1", "-sEXPORT_NAME=HostKeyPanel",
                "-sENVIRONMENT=web,node", "-sALLOW_MEMORY_GROWTH=1", "-sINITIAL_MEMORY=32MB", "-sSTACK_SIZE=1MB",
                "-sFILESYSTEM=0", "-sEXPORTED_FUNCTIONS=" + ",".join("_" + name for name in EXPORTS),
                "-sEXPORTED_RUNTIME_METHODS=ccall,cwrap,HEAPU8,HEAPU16,UTF8ToString,stringToNewUTF8",
                "-o", str(js)], env=env)
    if done.returncode != 0:
        print(done.stderr[-3000:])
        sys.exit("build.py: the panel module did not link")
    renderer = WORK / "render_pages.js"
    done = run([emcc, *common, render_unit[1].as_posix(), "-O2", "-lm", "-sENVIRONMENT=node", "-sNODERAWFS=1",
                "-sALLOW_MEMORY_GROWTH=1", "-sINITIAL_MEMORY=32MB", "-sSTACK_SIZE=1MB", "-sEXIT_RUNTIME=1",
                "-o", str(renderer)], env=env)
    if done.returncode != 0:
        print(done.stderr[-3000:])
        sys.exit("build.py: the render scenes did not link")

    # 3. Every scene through emcc's build of the renderer, against the Mac's.
    wasm_ppm = WORK / "ppm"
    shutil.rmtree(wasm_ppm, ignore_errors=True)
    wasm_ppm.mkdir()
    done = run(["node", str(renderer), str(wasm_ppm)], timeout=900)
    if done.returncode != 0:
        sys.exit(f"build.py: the WebAssembly renders failed: {done.stderr[-1500:]}")
    native = sorted(ppm_dir.glob("*.ppm"))
    differ = [p.stem for p in native if not (wasm_ppm / p.name).is_file() or (wasm_ppm / p.name).read_bytes() != p.read_bytes()]
    if not native or differ:
        sys.exit(f"build.py: WebAssembly renders differ from the Mac's: {differ[:10]}")
    renders_check = f"{len(native)} scenes drawn by the WebAssembly build equal the Mac renders"
    print(renders_check)

    # 4. The panel module through its API.
    done = run(["node", str(HERE / "check.mjs"), str(js), str(WORK / "scenes.txt"), str(ppm_dir)], timeout=600)
    print(done.stdout.strip())
    if done.returncode != 0:
        print(done.stderr[-2000:])
        sys.exit("build.py: the panel module does not draw what the Mac renders draw; nothing written")

    # 5. Into Host Bridge.
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    wasm = module / "hk_panel.wasm"
    for path in (js, wasm):
        shutil.copyfile(path, OUT_DIR / path.name)
    commit = run(["git", "rev-parse", "HEAD"], cwd=REPO).stdout.strip()
    dirty = bool(run(["git", "status", "--porcelain", "--", "firmware/app/main", "firmware/wasm"], cwd=REPO).stdout.strip())
    manifest = {
        "what": "The Host Key display's pages drawn by its own UI code compiled to WebAssembly "
                "(firmware/wasm/build.py). Never edit by hand.",
        "sources_sha256": digest,
        "firmware_commit": commit,
        "firmware_dirty": dirty,
        "emsdk": panel_sources.EMSDK_VERSION,
        "lvgl": panel_sources.lvgl_version(),
        "js_sha256": hashlib.sha256((OUT_DIR / js.name).read_bytes()).hexdigest(),
        "js_bytes": (OUT_DIR / js.name).stat().st_size,
        "wasm_sha256": hashlib.sha256((OUT_DIR / wasm.name).read_bytes()).hexdigest(),
        "wasm_bytes": (OUT_DIR / wasm.name).stat().st_size,
        "checks": [renders_check, done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""],
    }
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {OUT_DIR.relative_to(REPO)}: wasm {manifest['wasm_bytes']} bytes, js {manifest['js_bytes']} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
