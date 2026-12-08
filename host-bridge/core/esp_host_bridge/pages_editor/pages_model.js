// The Pages editor's model: a display layout (the shape of layout.py's Layout.to_dict) and every edit the editor makes
// to it, as pure functions. Each edit returns {layout} (a new object) or {error} (the words for the status line) and
// never changes its input. The rules are contracts/hb1/README.md "Layouts", checked again by Host Bridge (layout.py)
// and by the display (state/hk_layout.c); check() here runs the same rules so the editor can say why before sending.
//
// A layout holds 1 to 4 HOME pages (layout.homes, in swipe order), each with the four places round the hub; tile edits
// name the HOME page by its index.
//
//   const M = HostKeyPagesModel;  const r = M.moveTile(layout, 0, "TR", "BL");  if (r.error) say(r.error); else layout = r.layout;
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.HostKeyPagesModel = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // A HOME page's four places round the hub (the text keeps "HOME 4"; the owner found six too small for this display).
  const PLACES = { 4: ["TL", "TR", "BL", "BR"] };
  // Where each place is on the 456 x 280 display, in display pixels [x0, y0, x1, y1].
  const RECTS = {
    4: { TL: [0, 0, 226, 138], TR: [230, 0, 456, 138], BL: [0, 142, 226, 280], BR: [230, 142, 456, 280] },
  };
  const ICONS = ["play", "docker", "vms", "info", "settings", "gauge", "chart", "thermometer", "disk", "network", "server",
    "cpu", "memory", "clock", "tv", "database", "shield", "router", "web", "camera", "robot", "download", "puzzle", "games"];
  // Material Design Icons code points, in ICONS order (the display draws the same ones; pages_icons.ttf holds them).
  const ICON_CODES = [0xF040C, 0xF0868, 0xF037A, 0xF1C6A, 0xF08BB, 0xF029A, 0xF012A, 0xF050F, 0xF02CA, 0xF0317, 0xF048B,
    0xF0EE0, 0xF035B, 0xF0150, 0xF0502, 0xF01BC, 0xF0565, 0xF0469, 0xF059F, 0xF07AE, 0xF06A9, 0xF01DA, 0xF0431, 0xF0297];
  const METRICS = ["CPU", "MEM", "TEMP", "DISKT", "DISKPCT", "RX", "TX", "UP"];
  const METRIC_NAMES = {
    CPU: "CPU", MEM: "Memory", TEMP: "CPU temperature", DISKT: "Disk temperature", DISKPCT: "Disk usage",
    RX: "Network receive", TX: "Network send", UP: "Uptime",
  };
  const INFO_PAGES = ["INFO_1", "INFO_2", "INFO_3", "INFO_4", "INFO_5", "INFO_8", "INFO_7"];
  const BUILTIN_TITLES = {
    INFO_1: "Network", INFO_2: "System", INFO_3: "CPU temp", INFO_4: "Disk temp", INFO_5: "Disk usage", INFO_8: "Host",
    INFO_7: "Uptime", DOCKER: "Docker", VMS: "Virtual Machines", SETTINGS_1: "Settings",
  };
  const OTHER_PAGES = ["DOCKER", "VMS", "SETTINGS_1"];
  const CUSTOM_IDS = ["P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8"];
  const LIMITS = { homes: 4, tiles: 4, ring: 10, pages: 8, metrics: 4, names: 16, nameBytes: 127, namesBytes: 2048, titleBytes: 32 };
  const SETTINGS = "SETTINGS_1";

  // The status line's words for a refused edit (the mock-ups' wording).
  const SAY = {
    settings: "Settings stays on HOME: it is the only way to brightness, Shutdown and Restart.",
    homesFull: "Four HOME pages at most.",
    lastHome: "The display needs at least one HOME page.",
    settingsHome: "Settings stays on HOME: move it to another HOME page first.",
    ringFull: "The info ring holds ten pages at most.",
    ringEmpty: "The info ring needs at least one page.",
    ringKind: "A workload list cannot be in the info ring; open it from a tile.",
    pagesFull: "Eight new pages at most.",
    metricsFull: "A metrics page shows four values at most.",
    namesFull: "A workload list holds 16 names at most.",
    title: "A title is 1 to 32 bytes, with no control characters.",
  };

  const DEFAULT = {
    homes: [{
      grid: 4,
      tiles: [
        { place: "TL", icon: "vms", page: "VMS" }, { place: "TR", icon: "docker", page: "DOCKER" },
        { place: "BL", icon: "info", page: "RING" }, { place: "BR", icon: "settings", page: SETTINGS },
      ],
    }],
    ring: INFO_PAGES.slice(),
    pages: [],
  };

  function clone(layout) { return JSON.parse(JSON.stringify(layout)); }
  // A draft kept before several HOME pages holds one "home": it reads as the first and only HOME page.
  function upgrade(layout) {
    const l = clone(layout || DEFAULT);
    if (!Array.isArray(l.homes)) l.homes = l.home ? [l.home] : [];
    delete l.home;
    if (!Array.isArray(l.ring)) l.ring = [];
    if (!Array.isArray(l.pages)) l.pages = [];
    return l;
  }
  // HOME pages: their names on the editor and their VIEW names on the display.
  function homeName(h) { return h === 0 ? "HOME" : "HOME " + (h + 1); }
  function homeView(h) { return h === 0 ? "HOME" : "HOME_" + (h + 1); }
  // The HOME page a ref names ("HOME", "HOME_2" ...), or -1.
  function homeIndex(ref) {
    if (ref === "HOME") return 0;
    const m = /^HOME_([2-4])$/.exec(ref || "");
    return m ? Number(m[1]) - 1 : -1;
  }
  function allTiles(layout) { return [].concat(...layout.homes.map((h) => h.tiles)); }
  function settingsCount(layout) { return allTiles(layout).filter((t) => t.page === SETTINGS).length; }
  function utf8Bytes(text) {
    if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(String(text));
    return Buffer.from(String(text), "utf8");
  }
  function b64(text) {
    const bytes = utf8Bytes(text);
    if (typeof btoa === "function") {
      let bin = "";
      for (const b of bytes) bin += String.fromCharCode(b);
      return btoa(bin);
    }
    return Buffer.from(bytes).toString("base64");
  }
  function ok(layout) { return { layout }; }
  function no(error) { return { error }; }

  function pageOf(layout, id) { return (layout.pages || []).find((p) => p.id === id) || null; }
  function homeOf(layout, h) { return layout.homes[h] || null; }
  function tileAt(layout, h, place) {
    const home = homeOf(layout, h);
    return home ? home.tiles.find((t) => t.place === place) || null : null;
  }
  function sortHome(home) {
    home.tiles.sort((a, b) => PLACES[4].indexOf(a.place) - PLACES[4].indexOf(b.place));
  }
  function freePlaces(layout, h) {
    const home = homeOf(layout, h);
    return home ? PLACES[4].filter((p) => !home.tiles.some((t) => t.place === p)) : [];
  }
  // Every HOME page's tiles in place order.
  function normalizeGrid(layout) {
    for (const home of layout.homes) sortHome(home);
    return layout;
  }
  function fullWords(h) { return homeName(h) + " is full: add a HOME page."; }
  // Puts a tile on HOME page h at place (or its first free place); a tile already there moves to a free place.
  function placeTile(l, h, tile, place) {
    const home = homeOf(l, h);
    if (home.tiles.length >= LIMITS.tiles) return fullWords(h);
    const target = place && PLACES[4].includes(place) ? place : freePlaces(l, h)[0];
    const displaced = tileAt(l, h, target);
    if (displaced) displaced.place = freePlaces(l, h)[0];
    tile.place = target;
    home.tiles.push(tile);
    return null;
  }

  function title(layout, ref) {
    if (homeIndex(ref) >= 0) return homeName(homeIndex(ref));
    if (ref === "RING") return "Info ring";
    if (BUILTIN_TITLES[ref]) return BUILTIN_TITLES[ref];
    const p = pageOf(layout, ref);
    return p ? p.title : ref;
  }
  // The VIEW name the display gives a page (a tile's RING opens the ring's first page).
  function viewOf(layout, ref) {
    if (homeIndex(ref) >= 0) return ref;
    if (ref === "RING") return layout.ring.length ? viewOf(layout, layout.ring[0]) : "HOME";
    if (/^P[1-8]$/.test(ref)) return "PAGE_" + ref.slice(1);
    return ref;
  }
  function refOfView(view) {
    const m = /^PAGE_([1-8])$/.exec(view || "");
    return m ? "P" + m[1] : view;
  }
  function defaultIcon(layout, ref) {
    if (ref === "VMS") return "vms";
    if (ref === "DOCKER") return "docker";
    if (ref === "RING" || INFO_PAGES.includes(ref)) return "info";
    if (ref === SETTINGS) return "settings";
    const p = pageOf(layout, ref);
    if (p && p.kind === "METRICS") return "gauge";
    if (p && p.kind === "VMS") return "vms";
    return "play";
  }
  // Every page a tile can open, as [ref, label].
  function tileTargets(layout) {
    const out = [["RING", "Info ring (its first page)"]];
    for (const r of INFO_PAGES) out.push([r, BUILTIN_TITLES[r]]);
    for (const r of OTHER_PAGES) out.push([r, BUILTIN_TITLES[r]]);
    for (const p of layout.pages || []) out.push([p.id, p.title + (p.kind === "METRICS" ? " (metrics)" : " (list)")]);
    return out;
  }

  // ---- HOME pages and their tiles ----

  function moveTile(layout, h, from, to) {
    if (from === to) return ok(clone(layout));
    const l = clone(layout);
    const a = tileAt(l, h, from);
    if (!a) return no("No tile there.");
    if (!PLACES[4].includes(to)) return no("No such place on " + homeName(h) + ".");
    const b = tileAt(l, h, to);
    a.place = to;
    if (b) b.place = from;   // a used place: the two swap
    return ok(normalizeGrid(l));
  }

  // Adds a tile opening ref to HOME page h. At a place when given: a used place's tile moves to the first free place.
  // With no place: the first free place. A full page refuses it (+ HOME page makes room).
  function addTile(layout, h, ref, place, icon) {
    const l = clone(layout);
    if (!homeOf(l, h)) return no("No such HOME page.");
    const err = placeTile(l, h, { place: "", icon: icon || defaultIcon(l, ref), page: ref }, place);
    return err ? no(err) : ok(normalizeGrid(l));
  }

  // Moves the tile at place on HOME page h to HOME page to, into its first free place.
  function moveTileToHome(layout, h, place, to) {
    if (h === to) return ok(clone(layout));
    const l = clone(layout);
    const t = tileAt(l, h, place);
    if (!t) return no("No tile there.");
    if (!homeOf(l, to)) return no("No such HOME page.");
    if (homeOf(l, to).tiles.length >= LIMITS.tiles) return no(fullWords(to));
    homeOf(l, h).tiles = homeOf(l, h).tiles.filter((x) => x !== t);
    placeTile(l, to, t, null);
    return ok(normalizeGrid(l));
  }

  function removeTile(layout, h, place) {
    const l = clone(layout);
    const t = tileAt(l, h, place);
    if (!t) return no("No tile there.");
    if (t.page === SETTINGS && settingsCount(l) === 1) return no(SAY.settings);
    homeOf(l, h).tiles = homeOf(l, h).tiles.filter((x) => x !== t);
    return ok(normalizeGrid(l));
  }

  // A new HOME page, last, empty (four places to fill). Returns {layout, index}.
  function addHome(layout) {
    const l = clone(layout);
    if (l.homes.length >= LIMITS.homes) return no(SAY.homesFull);
    l.homes.push({ grid: 4, tiles: [] });
    return { layout: l, index: l.homes.length - 1 };
  }

  // Deletes HOME page h; its tiles' pages wait in the tray.
  function deleteHome(layout, h) {
    const l = clone(layout);
    const home = homeOf(l, h);
    if (!home) return no("No such HOME page.");
    if (l.homes.length <= 1) return no(SAY.lastHome);
    const here = home.tiles.filter((t) => t.page === SETTINGS).length;
    if (here > 0 && here === settingsCount(l)) return no(SAY.settingsHome);
    l.homes.splice(h, 1);
    return ok(l);
  }

  // Moves HOME page from to index to (the swipe order; the first is where the display starts).
  function moveHome(layout, from, to) {
    const l = clone(layout);
    if (!homeOf(l, from) || to < 0 || to >= l.homes.length) return no("No such HOME page.");
    const [home] = l.homes.splice(from, 1);
    l.homes.splice(to, 0, home);
    return ok(l);
  }

  function setTile(layout, h, place, patch) {
    const l = clone(layout);
    const t = tileAt(l, h, place);
    if (!t) return no("No tile there.");
    if (patch.page !== undefined && t.page === SETTINGS && patch.page !== SETTINGS && settingsCount(l) === 1) return no(SAY.settings);
    if (patch.icon !== undefined) {
      if (!ICONS.includes(patch.icon)) return no("Unknown icon.");
      t.icon = patch.icon;
    }
    if (patch.page !== undefined) t.page = patch.page;
    return ok(l);
  }

  // ---- The info ring ----

  function ringInsert(layout, ref, index) {
    const l = clone(layout);
    const p = pageOf(l, ref);
    if (!INFO_PAGES.includes(ref) && !(p && p.kind === "METRICS")) return no(p ? SAY.ringKind : "That page cannot be in the info ring.");
    const at = l.ring.indexOf(ref);
    if (at < 0 && l.ring.length >= LIMITS.ring) return no(SAY.ringFull);
    let i = Math.max(0, Math.min(index === undefined ? l.ring.length : index, l.ring.length));
    if (at >= 0) {
      l.ring.splice(at, 1);
      if (at < i) i--;
    }
    l.ring.splice(i, 0, ref);
    return ok(l);
  }

  function ringMove(layout, from, to) {
    const ref = layout.ring[from];
    if (ref === undefined) return no("No such ring page.");
    return ringInsert(layout, ref, to > from ? to + 1 : to);
  }

  function ringRemove(layout, ref) {
    const l = clone(layout);
    if (!l.ring.includes(ref)) return ok(l);
    if (l.ring.length <= 1) return no(SAY.ringEmpty);
    l.ring = l.ring.filter((r) => r !== ref);
    return ok(l);
  }

  // ---- The layout's own pages ----

  function addPage(layout, kind) {
    const l = clone(layout);
    const id = CUSTOM_IDS.find((i) => !pageOf(l, i));
    if (!id) return no(SAY.pagesFull);
    const metrics = kind === "METRICS";
    l.pages.push({ id, kind: metrics ? "METRICS" : kind === "VMS" ? "VMS" : "DOCKER",
      title: metrics ? "NEW PAGE" : "New list", items: metrics ? ["CPU", "MEM"] : [] });
    l.pages.sort((a, b) => CUSTOM_IDS.indexOf(a.id) - CUSTOM_IDS.indexOf(b.id));
    return { layout: l, id };
  }

  function deletePage(layout, id) {
    let l = clone(layout);
    if (!pageOf(l, id)) return no("No such page.");
    if (l.ring.includes(id)) {
      const r = ringRemove(l, id);
      if (r.error) return r;
      l = r.layout;
    }
    for (const home of l.homes) home.tiles = home.tiles.filter((t) => t.page !== id);
    l.pages = l.pages.filter((p) => p.id !== id);
    return ok(normalizeGrid(l));
  }

  function setPage(layout, id, patch) {
    const l = clone(layout);
    const p = pageOf(l, id);
    if (!p) return no("No such page.");
    if (patch.title !== undefined) {
      const bytes = utf8Bytes(patch.title).length;
      // eslint-disable-next-line no-control-regex
      if (bytes < 1 || bytes > LIMITS.titleBytes || /[\u0000-\u001f\u007f]/.test(patch.title)) return no(SAY.title);
      p.title = patch.title;
    }
    if (patch.kind !== undefined && patch.kind !== p.kind) {
      if (p.kind === "METRICS" || patch.kind === "METRICS") return no("A page's kind is chosen when it is made.");
      p.kind = patch.kind;
      p.items = [];
    }
    if (patch.items !== undefined) {
      const items = patch.items.slice();
      if (p.kind === "METRICS" && items.length > LIMITS.metrics) return no(SAY.metricsFull);
      if (p.kind !== "METRICS" && items.length > LIMITS.names) return no(SAY.namesFull);
      p.items = items;
    }
    return ok(l);
  }

  // What the layout does not use: pages no tile opens and the ring does not hold (the Info tile when no tile opens the
  // ring). Settings is never unused.
  function unused(layout) {
    const opened = new Set(allTiles(layout).map((t) => t.page));
    const out = [];
    if (!opened.has("RING")) out.push({ ref: "RING", label: "Info tile", tile: true });
    for (const r of INFO_PAGES) if (!layout.ring.includes(r) && !opened.has(r)) out.push({ ref: r, label: BUILTIN_TITLES[r] });
    for (const r of ["VMS", "DOCKER"]) {
      if (!opened.has(r)) out.push({ ref: r, label: (r === "VMS" ? "VMs" : "Docker") + " tile", tile: true });
    }
    for (const p of layout.pages || []) if (!layout.ring.includes(p.id) && !opened.has(p.id)) out.push({ ref: p.id, label: p.title });
    return out;
  }

  // ---- Checks and text ----

  // The first rule the layout breaks, as {code, message}, or null. The same rules as layout.py's parse.
  function check(layout) {
    const homes = layout && layout.homes;
    if (!Array.isArray(homes) || !homes.length) return { code: "FORMAT", message: "The display needs a HOME page." };
    if (homes.length > LIMITS.homes) return { code: "LIMIT", message: SAY.homesFull };
    for (let h = 0; h < homes.length; h++) {
      const home = homes[h];
      if (home.grid !== 4) return { code: "FORMAT", message: homeName(h) + " has four places." };
      if (!home.tiles || !home.tiles.length) return { code: "FORMAT", message: homeName(h) + " needs a tile." };
      if (home.tiles.length > LIMITS.tiles) return { code: "LIMIT", message: fullWords(h) };
      const seen = new Set();
      for (const t of home.tiles) {
        if (!PLACES[4].includes(t.place)) return { code: "REF", message: `A tile is off ${homeName(h)}'s places.` };
        if (seen.has(t.place)) return { code: "FORMAT", message: "Two tiles in one place." };
        seen.add(t.place);
        if (!ICONS.includes(t.icon)) return { code: "REF", message: "Unknown icon." };
        const known = t.page === "RING" || BUILTIN_TITLES[t.page] || pageOf(layout, t.page);
        if (!known) return { code: "REF", message: "A tile opens a page the layout lacks." };
      }
    }
    if (!layout.ring || !layout.ring.length) return { code: "FORMAT", message: SAY.ringEmpty };
    if (layout.ring.length > LIMITS.ring) return { code: "LIMIT", message: SAY.ringFull };
    if (new Set(layout.ring).size !== layout.ring.length) return { code: "FORMAT", message: "A page twice in the ring." };
    for (const r of layout.ring) {
      const p = pageOf(layout, r);
      if (!INFO_PAGES.includes(r) && !(p && p.kind === "METRICS")) return { code: "REF", message: p ? SAY.ringKind : "A ring page the layout lacks." };
    }
    if ((layout.pages || []).length > LIMITS.pages) return { code: "LIMIT", message: SAY.pagesFull };
    let nameBytes = 0;
    for (const p of layout.pages || []) {
      const tb = utf8Bytes(p.title).length;
      // eslint-disable-next-line no-control-regex
      if (tb < 1 || tb > LIMITS.titleBytes || /[\u0000-\u001f\u007f]/.test(p.title)) return { code: tb > LIMITS.titleBytes ? "LIMIT" : "FORMAT", message: SAY.title };
      if (!p.items.length) return { code: "FORMAT", message: `${p.title}: nothing chosen yet.` };
      if (p.kind === "METRICS") {
        if (p.items.length > LIMITS.metrics) return { code: "LIMIT", message: SAY.metricsFull };
        if (p.items.some((m) => !METRICS.includes(m))) return { code: "REF", message: "Unknown value." };
      } else {
        if (p.items.length > LIMITS.names) return { code: "LIMIT", message: SAY.namesFull };
        for (const n of p.items) {
          const nb = utf8Bytes(n).length;
          if (nb < 1 || nb > LIMITS.nameBytes) return { code: "LIMIT", message: `${p.title}: a name over 127 bytes.` };
          nameBytes += nb;
        }
      }
      if (new Set(p.items).size !== p.items.length) return { code: "FORMAT", message: `${p.title}: chosen twice.` };
    }
    if (nameBytes > LIMITS.namesBytes) return { code: "LIMIT", message: "Over 2048 bytes of names in all." };
    if (!settingsCount(layout)) return { code: "RULE", message: SAY.settings };
    return null;
  }

  // What the display panel can draw while the draft still has an empty HOME page (which the display would refuse):
  // the draft without its empty HOME pages, and for each HOME page the VIEW it has there (null for an empty one).
  function drawable(layout) {
    const l = clone(layout);
    const views = [];
    let n = 0;
    for (const home of l.homes) views.push(home.tiles.length ? homeView(n++) : null);
    l.homes = l.homes.filter((home) => home.tiles.length);
    return { layout: l, views };
  }

  // The layout text, in layout.py's canonical form.
  function format(layout) {
    const l = normalizeSorted(clone(layout));
    const lines = ["HKL 1"];
    for (const home of l.homes) lines.push("HOME " + [String(home.grid)].concat(home.tiles.map((t) => `${t.place}:${t.icon}:${t.page}`)).join(" "));
    lines.push("RING " + l.ring.join(" "));
    const pages = (l.pages || []).slice().sort((a, b) => CUSTOM_IDS.indexOf(a.id) - CUSTOM_IDS.indexOf(b.id));
    for (const p of pages) {
      const items = p.kind === "METRICS" ? p.items.join(",") : p.items.map(b64).join(",");
      lines.push(`PAGE ${p.id} ${p.kind} ${b64(p.title)} ${items}`);
    }
    return lines.join("\n") + "\n";
  }

  function normalizeSorted(l) {
    for (const home of l.homes) sortHome(home);
    return l;
  }

  // ---- Undo ----

  class History {
    constructor(layout) { this.past = []; this.future = []; this.now = clone(layout); }
    push(layout) {
      this.past.push(this.now);
      if (this.past.length > 200) this.past.shift();
      this.now = clone(layout);
      this.future = [];
      return this.now;
    }
    undo() { if (!this.past.length) return null; this.future.push(this.now); this.now = this.past.pop(); return this.now; }
    redo() { if (!this.future.length) return null; this.past.push(this.now); this.now = this.future.pop(); return this.now; }
    canUndo() { return this.past.length > 0; }
    canRedo() { return this.future.length > 0; }
    reset(layout) { this.past = []; this.future = []; this.now = clone(layout); }
  }

  return {
    PLACES, RECTS, ICONS, ICON_CODES, METRICS, METRIC_NAMES, INFO_PAGES, OTHER_PAGES, BUILTIN_TITLES, CUSTOM_IDS, LIMITS,
    SAY, DEFAULT, SETTINGS,
    clone, upgrade, b64, pageOf, tileAt, freePlaces, normalizeGrid, title, viewOf, refOfView, defaultIcon, tileTargets,
    homeName, homeView, homeIndex, allTiles, settingsCount,
    moveTile, addTile, moveTileToHome, removeTile, setTile, addHome, deleteHome, moveHome,
    ringInsert, ringMove, ringRemove, addPage, deletePage, setPage, unused, check, format, drawable, History,
  };
});
