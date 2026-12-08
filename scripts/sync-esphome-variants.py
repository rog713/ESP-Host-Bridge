#!/usr/bin/env python3
"""Generate device-specific ESPHome YAMLs from the canonical Host-Key config.

Every generated variant is byte-for-byte identical to ``host-key.yaml`` except
for ``esphome.name`` and ``esphome.friendly_name``. Separate names keep ESPHome
build directories and network identities isolated when the same firmware is
installed on multiple displays.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
ESPHOME_DIR = ROOT / "esphome"
SOURCE = ESPHOME_DIR / "host-key.yaml"
VARIANTS = {
    "host-key.yaml": ("host-key", "Host-Key"),
    "ubuntu-key.yaml": ("ubuntu-key", "Ubuntu-Key"),
    "ha-key.yaml": ("ha-key", "HA-Key"),
    "unraid-key.yaml": ("unraid-key", "Unraid-Key"),
    "zima-key.yaml": ("zima-key", "Zima-Key"),
}


def replace_identity(source: str, name: str, friendly_name: str) -> str:
    lines = source.splitlines(keepends=True)
    in_esphome = False
    replaced: set[str] = set()

    for index, line in enumerate(lines):
        if not in_esphome:
            if line.strip() == "esphome:":
                in_esphome = True
            continue

        if line and not line.startswith((" ", "\t")):
            break

        if line.startswith("  name:") and "name" not in replaced:
            lines[index] = f"  name: {name}\n"
            replaced.add("name")
        elif line.startswith("  friendly_name:") and "friendly_name" not in replaced:
            lines[index] = f"  friendly_name: {friendly_name}\n"
            replaced.add("friendly_name")

        if len(replaced) == 2:
            return "".join(lines)

    missing = {"name", "friendly_name"} - replaced
    raise ValueError(f"canonical YAML is missing esphome keys: {', '.join(sorted(missing))}")


def sync(*, check: bool) -> int:
    if not SOURCE.is_file():
        print(f"Missing canonical YAML: {SOURCE}", file=sys.stderr)
        return 1

    source = SOURCE.read_text(encoding="utf-8")
    failures = 0
    changed = 0

    for filename, (name, friendly_name) in VARIANTS.items():
        path = ESPHOME_DIR / filename
        expected = replace_identity(source, name, friendly_name)
        actual = path.read_text(encoding="utf-8") if path.exists() else None

        if check:
            if actual == expected:
                print(f"OK {path.relative_to(ROOT)}")
            else:
                print(f"DIFF {path.relative_to(ROOT)}", file=sys.stderr)
                failures += 1
            continue

        if actual != expected:
            path.write_text(expected, encoding="utf-8")
            print(f"Updated {path.relative_to(ROOT)}")
            changed += 1
        else:
            print(f"No change {path.relative_to(ROOT)}")

    if check:
        if failures:
            print(f"ESPHome variant sync check failed: {failures} file(s) differ.", file=sys.stderr)
            return 1
        print("ESPHome variant sync check passed.")
    else:
        print(f"Done. {changed} file(s) updated.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync ESPHome device variants.")
    parser.add_argument("--check", action="store_true", help="verify without writing files")
    return sync(check=parser.parse_args().check)


if __name__ == "__main__":
    raise SystemExit(main())
