"""The display's page layout (contracts/hb1/README.md, "Layouts"): HOME pages and their tiles, the info ring and the
owner's own pages.

The layout travels as text (``HKL 1`` and one line each for HOME, RING and every PAGE). This module reads and checks
that text exactly as the display does (state/hk_layout.c runs the same vectors, contracts/hb1/vectors/layout.json),
writes it back in one canonical form, converts it to and from the JSON the Pages editor works with, and builds the
``T=LAYOUT`` frames that carry it over USB.
"""

from __future__ import annotations

import base64
import binascii
import zlib
from dataclasses import dataclass, field

VERSION_LINE = "HKL 1"
TEXT_MAX = 8192
# Every HOME page has the four places round the hub. (A six-place grid was dropped on 5 Dec 2026: too small on this
# display; more tiles go on another HOME page.)
TILES_MAX = {4: 4}
HOMES_MAX = 4
PLACES = {4: ("TL", "TR", "BL", "BR")}
OLD_GRID6_PLACES = ("TL", "TM", "TR", "BL", "BM", "BR")
RING_MAX = 10
PAGES_MAX = 8
METRICS_MAX = 4
NAMES_MAX = 16
NAME_BYTES_MAX = 127
NAMES_POOL_MAX = 2048
TITLE_BYTES_MAX = 32
DATA_CHUNK = 2400

# The built-in pages, in the order the editor lists them; info pages in their default ring order.
INFO_PAGES = ("INFO_1", "INFO_2", "INFO_3", "INFO_4", "INFO_5", "INFO_8", "INFO_7")
BUILTIN_PAGES = INFO_PAGES + ("DOCKER", "VMS", "SETTINGS_1")
PAGE_TITLES = {"INFO_1": "Network", "INFO_2": "System", "INFO_3": "CPU temp", "INFO_4": "Disk temp",
               "INFO_5": "Disk usage", "INFO_8": "Host", "INFO_7": "Uptime", "DOCKER": "Docker",
               "VMS": "Virtual Machines", "SETTINGS_1": "Settings"}
CUSTOM_IDS = tuple(f"P{i}" for i in range(1, PAGES_MAX + 1))
RING_TARGET = "RING"
SETTINGS_PAGE = "SETTINGS_1"
KINDS = ("METRICS", "DOCKER", "VMS")
METRICS = ("CPU", "MEM", "TEMP", "DISKT", "DISKPCT", "RX", "TX", "UP")
ICONS = ("play", "docker", "vms", "info", "settings", "gauge", "chart", "thermometer", "disk", "network", "server",
         "cpu", "memory", "clock", "tv", "database", "shield", "router", "web", "camera", "robot", "download", "puzzle",
         "games")

DEFAULT_TEXT = (
    "HKL 1\n"
    "HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1\n"
    "RING INFO_1 INFO_2 INFO_3 INFO_4 INFO_5 INFO_8 INFO_7\n"
)


class LayoutError(ValueError):
    """A layout the display would refuse: ``code`` is the contract's code, the message says where."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Tile:
    place: str
    icon: str
    page: str


@dataclass
class Page:
    id: str
    kind: str
    title: str
    items: list[str]


@dataclass
class Home:
    """One HOME page: its grid (4 or 6 places) and its tiles in place order."""
    grid: int
    tiles: list[Tile]


@dataclass
class Layout:
    homes: list[Home]
    ring: list[str]
    pages: list[Page] = field(default_factory=list)

    def all_tiles(self) -> list[Tile]:
        return [t for h in self.homes for t in h.tiles]

    def to_dict(self) -> dict:
        return {
            "homes": [{"grid": h.grid, "tiles": [{"place": t.place, "icon": t.icon, "page": t.page} for t in h.tiles]}
                      for h in self.homes],
            "ring": list(self.ring),
            "pages": [{"id": p.id, "kind": p.kind, "title": p.title, "items": list(p.items)} for p in self.pages],
        }


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _unb64(token: str, where: str) -> str:
    try:
        raw = base64.b64decode(token.encode("ascii"), validate=True)
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeError, ValueError):
        raise LayoutError("FORMAT", f"{where}: not base64 UTF-8") from None


def _check_text(value: str, where: str, max_bytes: int) -> None:
    size = len(value.encode("utf-8"))
    if size == 0:
        raise LayoutError("FORMAT", f"{where}: empty")
    if size > max_bytes:
        raise LayoutError("LIMIT", f"{where}: over {max_bytes} bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise LayoutError("FORMAT", f"{where}: control character")


def parse(text: str | bytes) -> Layout:
    """Reads and checks a layout. Raises LayoutError with the contract's code."""
    raw = text if isinstance(text, bytes) else text.encode("utf-8")
    if len(raw) > TEXT_MAX:
        raise LayoutError("LIMIT", f"over {TEXT_MAX} bytes")
    try:
        body = raw.decode("utf-8")
    except UnicodeError:
        raise LayoutError("FORMAT", "not UTF-8") from None
    lines = []
    for number, line in enumerate(body.split("\n"), start=1):
        if line.endswith("\r"):
            line = line[:-1]
        if line != "":
            lines.append((number, line))
    if not lines or lines[0][1] != VERSION_LINE:
        raise LayoutError("VERSION", f"first line is not \"{VERSION_LINE}\"")

    homes: list[Home] = []
    ring = None
    pages: dict[str, Page] = {}
    for number, line in lines[1:]:
        where = f"line {number}"
        tokens = line.split(" ")
        if any(t == "" for t in tokens):
            raise LayoutError("FORMAT", f"{where}: extra spaces")
        word = tokens[0]
        if word == "HOME":
            if len(homes) == HOMES_MAX:
                raise LayoutError("LIMIT", f"{where}: more than {HOMES_MAX} HOME pages")
            homes.append(Home(*_parse_home(tokens[1:], where)))
        elif word == "RING":
            if ring is not None:
                raise LayoutError("FORMAT", f"{where}: a second RING line")
            ring = _parse_ring(tokens[1:], where)
        elif word == "PAGE":
            page = _parse_page(tokens[1:], where)
            if page.id in pages:
                raise LayoutError("FORMAT", f"{where}: page {page.id} given twice")
            pages[page.id] = page
        else:
            raise LayoutError("FORMAT", f"{where}: unknown line \"{word[:16]}\"")
    if not homes:
        raise LayoutError("FORMAT", "no HOME line")
    if ring is None:
        raise LayoutError("FORMAT", "no RING line")
    if sum(len(n.encode("utf-8")) for p in pages.values() if p.kind != "METRICS" for n in p.items) > NAMES_POOL_MAX:
        raise LayoutError("LIMIT", f"over {NAMES_POOL_MAX} bytes of names")

    tiles = [t for h in homes for t in h.tiles]
    for tile in tiles:
        if tile.page.startswith("P") and tile.page not in pages:
            raise LayoutError("REF", f"tile {tile.place} opens {tile.page}, which the layout lacks")
    for ref in ring:
        if ref in INFO_PAGES:
            continue
        if ref not in pages:
            raise LayoutError("REF", f"ring page {ref} is not in the layout")
        if pages[ref].kind != "METRICS":
            raise LayoutError("REF", f"ring page {ref} is a workload list")
    if not any(t.page == SETTINGS_PAGE for t in tiles):
        raise LayoutError("RULE", "no tile opens Settings")
    return Layout(homes, ring, [pages[k] for k in sorted(pages, key=CUSTOM_IDS.index)])


def _parse_home(tokens: list[str], where: str) -> tuple[int, list[Tile]]:
    if len(tokens) < 2 or tokens[0] != "4":
        raise LayoutError("FORMAT", f"{where}: HOME needs a grid of 4 and tiles")
    grid = int(tokens[0])
    if len(tokens) - 1 > TILES_MAX[grid]:
        raise LayoutError("LIMIT", f"{where}: more than {TILES_MAX[grid]} tiles")
    tiles = []
    for token in tokens[1:]:
        parts = token.split(":")
        if len(parts) != 3:
            raise LayoutError("FORMAT", f"{where}: tile \"{token[:24]}\" is not place:icon:page")
        place, icon, page = parts
        if place not in PLACES[grid]:
            raise LayoutError("REF", f"{where}: no place \"{place[:8]}\" on grid {grid}")
        if any(t.place == place for t in tiles):
            raise LayoutError("FORMAT", f"{where}: place {place} used twice")
        if icon not in ICONS:
            raise LayoutError("REF", f"{where}: unknown icon \"{icon[:16]}\"")
        if page not in BUILTIN_PAGES and page not in CUSTOM_IDS and page != RING_TARGET:
            raise LayoutError("REF", f"{where}: unknown page \"{page[:16]}\"")
        tiles.append(Tile(place, icon, page))
    tiles.sort(key=lambda t: PLACES[grid].index(t.place))
    return grid, tiles


def _parse_ring(tokens: list[str], where: str) -> list[str]:
    if not tokens:
        raise LayoutError("FORMAT", f"{where}: RING is empty")
    if len(tokens) > RING_MAX:
        raise LayoutError("LIMIT", f"{where}: more than {RING_MAX} ring pages")
    ring: list[str] = []
    for ref in tokens:
        if ref not in INFO_PAGES and ref not in CUSTOM_IDS:
            raise LayoutError("REF", f"{where}: \"{ref[:16]}\" cannot be in the ring")
        if ref in ring:
            raise LayoutError("FORMAT", f"{where}: {ref} twice in the ring")
        ring.append(ref)
    return ring


def _parse_page(tokens: list[str], where: str) -> Page:
    if len(tokens) != 4:
        raise LayoutError("FORMAT", f"{where}: PAGE needs id, kind, title and items")
    page_id, kind, title_b64, items = tokens
    if page_id not in CUSTOM_IDS:
        raise LayoutError("REF", f"{where}: page id \"{page_id[:8]}\" is not P1-P8")
    if kind not in KINDS:
        raise LayoutError("REF", f"{where}: unknown kind \"{kind[:12]}\"")
    title = _unb64(title_b64, f"{where}: title")
    _check_text(title, f"{where}: title", TITLE_BYTES_MAX)
    parts = items.split(",")
    if any(p == "" for p in parts):
        raise LayoutError("FORMAT", f"{where}: an empty item")
    if kind == "METRICS":
        if len(parts) > METRICS_MAX:
            raise LayoutError("LIMIT", f"{where}: more than {METRICS_MAX} values")
        for key in parts:
            if key not in METRICS:
                raise LayoutError("REF", f"{where}: unknown value \"{key[:12]}\"")
        if len(set(parts)) != len(parts):
            raise LayoutError("FORMAT", f"{where}: a value given twice")
        return Page(page_id, kind, title, parts)
    if len(parts) > NAMES_MAX:
        raise LayoutError("LIMIT", f"{where}: more than {NAMES_MAX} names")
    names = []
    for token in parts:
        name = _unb64(token, f"{where}: name")
        _check_text(name, f"{where}: name", NAME_BYTES_MAX)
        names.append(name)
    if len(set(names)) != len(names):
        raise LayoutError("FORMAT", f"{where}: a name given twice")
    return Page(page_id, kind, title, names)


def format_layout(layout: Layout) -> str:
    """The canonical text: the HOME pages in order, each with its tiles in place order, then RING, then the pages by
    id."""
    lines = [VERSION_LINE]
    for home in layout.homes:
        order = PLACES.get(home.grid, OLD_GRID6_PLACES)
        tiles = sorted(home.tiles, key=lambda t: order.index(t.place) if t.place in order else 99)
        lines.append("HOME " + " ".join([str(home.grid)] + [f"{t.place}:{t.icon}:{t.page}" for t in tiles]))
    lines.append("RING " + " ".join(layout.ring))
    for page in sorted(layout.pages, key=lambda p: CUSTOM_IDS.index(p.id) if p.id in CUSTOM_IDS else 99):
        items = ",".join(page.items if page.kind == "METRICS" else [_b64(n) for n in page.items])
        lines.append(f"PAGE {page.id} {page.kind} {_b64(page.title)} {items}")
    return "\n".join(lines) + "\n"


def from_dict(data: dict) -> Layout:
    """The editor's JSON to a checked layout (it is written as text and read back, so every rule applies)."""
    try:
        # "home" (one page) is how drafts were kept before several HOME pages.
        homes = data["homes"] if "homes" in data else [data["home"]]
        layout = Layout(
            homes=_split_grid6([Home(int(h["grid"]), [Tile(str(t["place"]), str(t["icon"]), str(t["page"]))
                                                       for t in h["tiles"]]) for h in homes]),
            ring=[str(r) for r in data["ring"]],
            pages=[Page(str(p["id"]), str(p["kind"]), str(p["title"]), [str(i) for i in p["items"]])
                   for p in data.get("pages") or []],
        )
    except (KeyError, TypeError, ValueError):
        raise LayoutError("FORMAT", "not a layout") from None
    for page in layout.pages:
        if not page.items:
            raise LayoutError("FORMAT", f"page {page.title or page.id} has nothing chosen")
        if " " in page.id or " " in page.kind:
            raise LayoutError("FORMAT", "a page id or kind with a space")
    for tile in layout.all_tiles():
        if any(c in tile.place + tile.icon + tile.page for c in " :"):
            raise LayoutError("FORMAT", "a tile with a space or colon")
    if not layout.homes or any(h.grid != 4 or not h.tiles for h in layout.homes) or not layout.ring:
        raise LayoutError("FORMAT", "each HOME page needs a grid of 4 and tiles; the ring needs a page")
    return parse(format_layout(layout))


def _split_grid6(homes: list[Home]) -> list[Home]:
    """Drafts kept while HOME pages could have six places: such a page keeps its corner tiles, and its top and bottom
    middle tiles move to a new HOME page right after it (as TL and TR). Tiles that do not fit in four HOME pages are
    left out (they come back to the tray in the editor)."""
    if all(home.grid != 6 for home in homes):
        return homes   # nothing to split; too many HOME pages is the checks' to refuse
    out: list[Home] = []
    for home in homes:
        if home.grid != 6:
            out.append(home)
            continue
        out.append(Home(4, [t for t in home.tiles if t.place in PLACES[4]]))
        middle = [t for t in home.tiles if t.place in ("TM", "BM")]
        if middle:
            out.append(Home(4, [Tile(place, t.icon, t.page) for place, t in zip(("TL", "TR"), middle)]))
    out = [h for h in out if h.tiles] or out[:1]
    return out[:HOMES_MAX]


def default_layout() -> Layout:
    return parse(DEFAULT_TEXT)


def frames(text: str, number: int) -> list[str]:
    """The T=LAYOUT lines that send a layout (without SEQ; the agent adds it like any host frame)."""
    raw = text.encode("utf-8")
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    out = [f"HB1|T=LAYOUT|OP=BEGIN|N={number}|SIZE={len(raw)}|CRC={crc:08x}"]
    for off in range(0, len(raw), DATA_CHUNK):
        out.append(f"HB1|T=LAYOUT|OP=DATA|OFF={off}|D={base64.b64encode(raw[off:off + DATA_CHUNK]).decode('ascii')}")
    out.append("HB1|T=LAYOUT|OP=END")
    return out


def parse_answer(fields: dict[str, str]) -> dict | None:
    """The display's T=LAYOUT answer (fields of an HB1 frame) as {"ok", "number", "code", "message"}."""
    op = fields.get("OP")
    try:
        number = int(fields.get("N", ""))
    except ValueError:
        number = None
    if op == "OK":
        return {"ok": True, "number": number, "code": "", "message": ""}
    if op == "ERR":
        message = ""
        if fields.get("MSG"):
            try:
                message = base64.b64decode(fields["MSG"]).decode("utf-8", "replace")
            except (binascii.Error, ValueError):
                message = ""
        return {"ok": False, "number": number, "code": fields.get("CODE", ""), "message": message}
    return None
