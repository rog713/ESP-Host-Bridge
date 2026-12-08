// The display panel's API for the Host Bridge web page: the display's own UI code (hk_panel.wasm, built by
// firmware/wasm/build.py) behind a small class, and the comparison of two pictures. Nothing here knows the page it
// sits in: the page (host_ui.js) feeds it lines and puts its pictures on canvases, and a page editor can later draw
// over it with the boxes hits() reports.
//
//   const panel = await HostKeyDisplayPanel.load(jsUrl, wasmUrl);
//   panel.reset(t); panel.feed(line, t); panel.advance(t); panel.show("DOCKER");
//   const image = panel.render(t);          // ImageData-shaped {width, height, data}, RGBA
//   panel.frame565();                        // the display's own pixels, RGB565
//   panel.hits();                            // {page, layers, hits: [{layer, depth, kind, x, y, w, h, tap, text}]}
//   panel.layout(text);                      // draw from a page layout ("" = built-in): {ok, code, message}
//   HostKeyDisplayPanel.compare(a565, b565, w, h)
//
// Times are milliseconds on one clock that never goes back (the feed's Unix times in ms).
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.HostKeyDisplayPanel = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const CELL = 8;   // the comparison's grid, in pixels

  function loadScript(url) {
    if (typeof document === "undefined") return Promise.resolve();
    if (typeof self !== "undefined" && self.HostKeyPanel) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const el = document.createElement("script");
      el.src = url;
      el.onload = () => resolve();
      el.onerror = () => reject(new Error("could not load " + url));
      document.head.appendChild(el);
    });
  }

  class Panel {
    constructor(module) {
      this.m = module;
      this.width = module._hkp_width();
      this.height = module._hkp_height();
    }

    // Loads the module (in a page: hk_panel.js by URL, the wasm beside it at wasmUrl). In node, factory is the module
    // factory itself (require of hk_panel.js).
    static async load(jsUrlOrFactory, wasmUrl, startMs) {
      let factory = jsUrlOrFactory;
      if (typeof jsUrlOrFactory === "string") {
        await loadScript(jsUrlOrFactory);
        factory = self.HostKeyPanel;
      }
      const opts = wasmUrl ? { locateFile: (name) => (name.endsWith(".wasm") ? wasmUrl : name) } : {};
      const module = await factory(opts);
      module._hkp_init(startMs || Date.now());
      return new Panel(module);
    }

    _withString(text, fn) {
      const ptr = this.m.stringToNewUTF8(String(text));
      try { return fn(ptr); } finally { this.m._free(ptr); }
    }

    // A display that has heard nothing, at time t.
    reset(t) { this.m._hkp_reset(t); }
    // One line as the display would receive it at t (frames sent to the display, or its own CFG). Returns change bits.
    feed(line, t) { return this._withString(line, (p) => this.m._hkp_feed(p, t)); }
    // The display's 100 ms control ticks up to t (histories, host offline).
    advance(t) { this.m._hkp_advance(t); }
    // Shows a page by its VIEW name; false for an unknown name.
    show(view) { return this._withString(view, (p) => this.m._hkp_show(p)) === 1; }
    view() { return this.m.UTF8ToString(this.m._hkp_view()); }
    // {page, layers}: as a screenshot from the display reports them.
    describe() {
      const [page, layers] = this.m.UTF8ToString(this.m._hkp_describe()).split("\t");
      return { page, layers: layers ? layers.split(",") : [] };
    }
    // Draws the model at t; returns {width, height, data} with data RGBA (a copy, safe to keep).
    render(t) {
      const ptr = this.m._hkp_render(t);
      const data = new Uint8ClampedArray(this.m.HEAPU8.buffer, ptr, this.width * this.height * 4).slice();
      return { width: this.width, height: this.height, data };
    }
    frame565() {
      return new Uint16Array(this.m.HEAPU16.buffer, this.m._hkp_frame565(), this.width * this.height).slice();
    }
    hits() { return JSON.parse(this.m.UTF8ToString(this.m._hkp_hits())); }
    // Draws from a page layout (contracts/hb1/README.md, "Layouts"); "" puts the built-in default back. Returns
    // {ok, code, message}: the display's own checks, so a refusal here is the one the display would give.
    layout(text) {
      if (typeof this.m._hkp_layout !== "function") return { ok: false, code: "NOPANEL", message: "panel has no layout support" };
      const answer = this._withString(text || "", (p) => this.m.UTF8ToString(this.m._hkp_layout(p)));
      if (!answer) return { ok: true, code: "", message: "" };
      const [code, message] = answer.split("\t");
      return { ok: false, code, message: message || "" };
    }

    // Replays feed entries ({t (s), dir, line}) up to and including until (ms), from a fresh display. Returns the
    // number of lines fed.
    replay(entries, untilMs) {
      const list = entries.filter((e) => e.t * 1000 <= untilMs);
      this.reset(list.length ? list[0].t * 1000 : untilMs);
      for (const e of list) {
        const t = e.t * 1000;
        this.advance(t);
        if (wantsLine(e)) this.feed(e.line, t);
      }
      this.advance(untilMs);
      return list.length;
    }
  }

  // What the display itself takes in: the frames sent to it, and its own CFG (its settings change what it draws).
  function wantsLine(entry) {
    return (entry.dir === "tx" && entry.line.startsWith("HB1|")) || (entry.dir === "rx" && entry.line.startsWith("HB1|T=CFG|"));
  }

  // RGB565 to RGBA, each channel scaled as the firmware's renders do.
  function rgbaOf565(px, width, height) {
    const data = new Uint8ClampedArray(width * height * 4);
    for (let i = 0; i < width * height; i++) {
      const c = px[i];
      data[i * 4] = Math.floor(((c >> 11) & 0x1f) * 255 / 31);
      data[i * 4 + 1] = Math.floor(((c >> 5) & 0x3f) * 255 / 63);
      data[i * 4 + 2] = Math.floor((c & 0x1f) * 255 / 31);
      data[i * 4 + 3] = 255;
    }
    return { width, height, data };
  }

  // Base64 of little-endian RGB565 (a screenshot's rgb565) to a Uint16Array.
  function pixelsOfBase64(b64, count) {
    const bin = typeof atob === "function" ? atob(b64) : Buffer.from(b64, "base64").toString("binary");
    const px = new Uint16Array(count);
    for (let i = 0; i < count && i * 2 + 1 < bin.length; i++) px[i] = bin.charCodeAt(i * 2) | (bin.charCodeAt(i * 2 + 1) << 8);
    return px;
  }

  // Compares two pictures pixel by pixel. Returns {pixels, share (0..1), cells: [{x, y, w, h}], boxes}, where cells
  // are the CELL-sized squares holding a difference and boxes are those cells merged into rectangles (row runs joined
  // with the run below when they line up), for drawing a few marks instead of hundreds.
  function compare(a, b, width, height) {
    const cols = Math.ceil(width / CELL);
    const rows = Math.ceil(height / CELL);
    const hot = new Uint8Array(cols * rows);
    let pixels = 0;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const i = y * width + x;
        if (a[i] !== b[i]) {
          pixels++;
          hot[Math.floor(y / CELL) * cols + Math.floor(x / CELL)] = 1;
        }
      }
    }
    const cells = [];
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) if (hot[r * cols + c]) cells.push({ x: c * CELL, y: r * CELL, w: CELL, h: CELL });
    }
    // Merge: runs of hot cells in a row, then a run joins the box above it when they span the same columns.
    const boxes = [];
    let open = [];
    for (let r = 0; r < rows; r++) {
      const runs = [];
      for (let c = 0; c < cols; c++) {
        if (!hot[r * cols + c]) continue;
        const start = c;
        while (c + 1 < cols && hot[r * cols + c + 1]) c++;
        runs.push([start, c]);
      }
      const next = [];
      for (const [c0, c1] of runs) {
        const above = open.find((b) => b.c0 === c0 && b.c1 === c1);
        if (above) { above.r1 = r; next.push(above); } else { const box = { c0, c1, r0: r, r1: r }; boxes.push(box); next.push(box); }
      }
      open = next;
    }
    return {
      pixels,
      share: pixels / (width * height),
      cells,
      boxes: boxes.map((b) => ({
        x: b.c0 * CELL, y: b.r0 * CELL,
        w: Math.min(width, (b.c1 + 1) * CELL) - b.c0 * CELL, h: Math.min(height, (b.r1 + 1) * CELL) - b.r0 * CELL,
      })),
    };
  }

  // The marker's words for a screenshot against the panel's own drawing of the same moment.
  function verdict(shot, panelDescribe, diff) {
    const layers = shot.layers || [];
    if (shot.page !== panelDescribe.page) {
      return { ok: false, text: `Different page: the display shows ${shot.page}, the panel ${panelDescribe.page}` };
    }
    const extra = layers.filter((l) => !(panelDescribe.layers || []).includes(l));
    if (extra.length) {
      return { ok: false, text: `The display shows ${extra.map(layerName).join(", ")} over ${shot.page}` };
    }
    if (!diff || diff.pixels === 0) return { ok: true, text: "Matches the display exactly" };
    const pct = diff.share * 100;
    return {
      ok: false,
      text: `Differs from the display in ${diff.pixels} pixels (${pct < 0.1 ? "under 0.1" : pct.toFixed(1)} % of the screen), marked in red`,
    };
  }

  const LAYER_NAMES = {
    BOOT: "the boot screen", SAVER: "the screensaver", DARK: "a dark panel (asleep)", OFFLINE: "the host offline screen",
    CARD: "a detail card", TOAST: "a command's answer", UPDATE: "an update",
  };
  function layerName(l) { return LAYER_NAMES[l] || l; }

  return { load: Panel.load, Panel, compare, verdict, rgbaOf565, pixelsOfBase64, wantsLine, CELL };
});
