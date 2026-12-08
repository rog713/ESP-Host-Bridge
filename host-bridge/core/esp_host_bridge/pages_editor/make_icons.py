#!/usr/bin/env python3
"""Cuts Material Design Icons down to the 24 tile icons of the display's layouts (layout.ICONS, in that order) for the
Pages editor's icon picker: pages_icons.ttf. The display draws the same code points (firmware/app/tools/make_ui_fonts.py).

  python3 esp_host_bridge/pages_editor/make_icons.py     # from host-bridge/core; needs fontTools and the repo's esphome/fonts
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[3] / "esphome" / "fonts" / "materialdesignicons-webfont.ttf"
# The code point of each icon, in layout.ICONS order (pages_model.js holds the same list).
CODEPOINTS = [0xF040C, 0xF0868, 0xF037A, 0xF1C6A, 0xF08BB, 0xF029A, 0xF012A, 0xF050F, 0xF02CA, 0xF0317, 0xF048B, 0xF0EE0,
              0xF035B, 0xF0150, 0xF0502, 0xF01BC, 0xF0565, 0xF0469, 0xF059F, 0xF07AE, 0xF06A9, 0xF01DA, 0xF0431, 0xF0297]


def main() -> int:
    options = subset.Options()
    options.hinting = False
    options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]   # keep the copyright and licence (Apache 2.0)
    options.notdef_outline = True
    font = TTFont(str(SOURCE))
    sub = subset.Subsetter(options)
    sub.populate(unicodes=CODEPOINTS)
    sub.subset(font)
    font["head"].modified = font["head"].created
    out = io.BytesIO()
    font.save(out, reorderTables=True)
    (HERE / "pages_icons.ttf").write_bytes(out.getvalue())
    print(f"wrote pages_icons.ttf ({len(out.getvalue())} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
