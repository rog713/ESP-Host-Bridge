// The Pages tab: arranges the display's pages by drag and drop on the display's own drawing of them.
//
// The big picture is the display panel (display_panel.js over hk_panel.wasm, the display's own ui/ code) drawing the
// selected page from the draft layout (panel.layout) with the host's live numbers (the same feed the Dashboard's
// Display card replays). The editor draws only its own marks over it: the selection, the ×, drop places, Add tile and
// the lifted tile. Every edit goes through pages_model.js; the draft is kept by Host Bridge (/api/layout) and sent to
// the display only on Send to display.
(function () {
  "use strict";
  const root = document.getElementById("pagesEditor");
  const M = window.HostKeyPagesModel;
  const P = window.HostKeyDisplayPanel;
  if (!root || !M || !P) return;
  const url = (key) => root.dataset[key];
  const W = 456;
  const H = 280;
  const FEED_KEEP = 600;
  const THUMB_W = 68;
  const THUMB_H = 42;
  const PLACE_WORDS = { TL: "top left", TR: "top right", BL: "bottom left", BR: "bottom right" };

  const st = {
    layout: M.clone(M.DEFAULT),
    history: new M.History(M.DEFAULT),
    page: "HOME",                // the page on the big picture: a layout ref, or a HOME page's VIEW (HOME, HOME_2 ...)
    selected: null,              // {tile: place} (on the HOME page shown) or {page: ref} or null
    meta: null,                  // the last GET /api/layout
    status: null,                // {text, tone} for the status line (refusals, notes)
    sending: null,               // {number, at} while a sent layout waits for the display's answer
    noteAt: 0,
    scale: 2,
    panel: null,
    panelLayout: null,           // the text the panel draws from now
    panelHasLayouts: true,
    entries: [],
    nextId: 0,
    thumbsAt: 0,
    loaded: false,
    saveTimer: null,
    kb: null,                    // keyboard lift: {kind: "tile"|"ring", ref|place, at}
  };

  // ---- DOM ----------------------------------------------------------------------------------------------------------

  function el(tag, attrs, children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "dataset") Object.assign(e.dataset, v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const c of [].concat(children || [])) if (c !== null && c !== undefined) e.append(c);
    return e;
  }
  function glyph(icon, cls) {
    const i = M.ICONS.indexOf(icon);
    return el("i", { class: "pe-glyph" + (cls ? " " + cls : ""), "aria-hidden": "true", text: i >= 0 ? String.fromCodePoint(M.ICON_CODES[i]) : "?" });
  }

  const ui = {};
  function build() {
    ui.undo = el("button", { type: "button", class: "secondary", title: "Undo (Ctrl+Z)", onclick: undo, text: "↶ Undo" });
    ui.redo = el("button", { type: "button", class: "secondary", title: "Redo (Ctrl+Shift+Z)", onclick: redo, text: "↷ Redo" });
    ui.pill = el("span", { class: "pe-pill", role: "status" });
    ui.defaults = el("button", { type: "button", class: "secondary", onclick: putDefault, text: "Default layout…" });
    ui.send = el("button", { type: "button", class: "pe-primary", onclick: send, text: "Send to display" });
    ui.status = el("div", { class: "pe-status", role: "alert" });
    ui.nav = el("nav", { class: "pe-nav", "aria-label": "The display's pages" });
    ui.canvas = el("canvas", { width: W, height: H, class: "pe-canvas", "aria-label": "The selected page, drawn by the display's own code" });
    ui.overlay = el("div", { class: "pe-overlay" });
    ui.stage = el("div", { class: "pe-stage" }, [ui.canvas, ui.overlay]);
    ui.caption = el("div", { class: "pe-caption" });
    ui.side = el("aside", { class: "pe-side", "aria-label": "What is selected" });
    ui.tray = el("div", { class: "pe-tray", dataset: { drop: "tray" } });
    ui.live = el("div", { class: "pe-sr", "aria-live": "polite" });
    root.append(
      el("div", { class: "pe-toolbar" }, [ui.undo, ui.redo, ui.pill, el("span", { class: "pe-grow" }), ui.defaults, ui.send]),
      ui.status,
      el("div", { class: "pe-row" }, [ui.nav, el("div", { class: "pe-center" }, [ui.stage, ui.caption]), ui.side]),
      ui.tray, ui.live,
    );
  }

  // The HOME page on the big picture (its index), or -1 when another page is shown.
  function curHome() { return M.homeIndex(st.page); }
  function isHome(ref) { return M.homeIndex(ref) >= 0; }
  function shownHome() { return st.layout.homes[Math.max(0, curHome())]; }
  // After an edit, undo or redo: the page shown and the selection still exist.
  function fixPage() {
    if (isHome(st.page) && curHome() >= st.layout.homes.length) st.page = M.homeView(st.layout.homes.length - 1);
    if (!isHome(st.page) && !pageExists(st.page)) st.page = "HOME";
    if (st.selected && st.selected.tile && !(isHome(st.page) && M.tileAt(st.layout, curHome(), st.selected.tile))) st.selected = null;
  }

  function say(text, tone) {
    st.status = text ? { text, tone: tone || "bad" } : null;
    ui.status.textContent = text || "";
    ui.status.className = "pe-status" + (text ? " is-" + (tone || "bad") : "");
  }
  function announce(text) { ui.live.textContent = text; }

  // ---- Edits --------------------------------------------------------------------------------------------------------

  // Applies a model result: on success it becomes the draft (and an undo step); on refusal the status line says why.
  function apply(result, words) {
    if (!result || result.error) {
      say(result ? result.error : "That cannot be done.");
      render();
      return false;
    }
    st.layout = st.history.push(result.layout);
    say("");
    if (words) announce(words);
    fixPage();
    changed();
    return true;
  }
  function pageExists(ref) {
    return M.INFO_PAGES.includes(ref) || M.OTHER_PAGES.includes(ref) || !!M.pageOf(st.layout, ref);
  }
  function undo() {
    const l = st.history.undo();
    if (!l) return;
    st.layout = M.clone(l);
    fixPage();
    say("");
    changed();
  }
  function redo() {
    const l = st.history.redo();
    if (!l) return;
    st.layout = M.clone(l);
    fixPage();
    say("");
    changed();
  }
  function changed() {
    render();
    clearTimeout(st.saveTimer);
    if (M.check(st.layout)) return;   // only a layout the display would take is kept as the draft
    st.saveTimer = setTimeout(save, 400);
  }
  async function save() {
    try {
      const resp = await fetch(url("layout"), {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ layout: st.layout }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) say(`Host Bridge did not keep the draft: ${body.message || resp.status}`);
    } catch (err) {
      say("Host Bridge did not answer: " + err);
    }
  }

  async function putDefault() {
    if (!window.confirm("Put the built-in layout back (today's HOME and info ring, no pages of your own)? Undo can take it back until you leave the page.")) return;
    apply({ layout: M.clone(M.DEFAULT) }, "Default layout");
    st.page = "HOME";
    st.selected = null;
    render();
  }

  async function send() {
    const problem = M.check(st.layout);
    if (problem) { say(problem.message); return; }
    if (noHomes()) { say(SAY_NO_HOMES); return; }
    clearTimeout(st.saveTimer);
    await save();
    ui.send.disabled = true;
    try {
      const resp = await fetch(url("layoutSend"), { method: "POST" });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        say(body.message || "Not sent");
      } else {
        st.sending = { number: body.number, at: Date.now() };
        say("");
      }
    } catch (err) {
      say("Not sent: " + err);
    }
    await refresh();
  }

  // ---- The display panel ------------------------------------------------------------------------------------------

  function draftText() { return M.check(st.layout) ? null : M.format(st.layout); }
  // What the panel draws from: the draft less any empty HOME page (the display would refuse one; it is drawn once it
  // has a tile).
  function drawText() {
    const d = M.drawable(st.layout);
    return M.check(d.layout) ? null : M.format(d.layout);
  }

  const SAY_NO_HOMES = "The display's firmware takes one HOME page; update it first.";
  // Several HOME pages for a display whose firmware has only one.
  function noHomes() {
    const display = (st.meta && st.meta.display) || {};
    const caps = display.caps || [];
    return !!display.connected && caps.includes("layout") && !caps.includes("homes") && st.layout.homes.length > 1;
  }

  async function ensurePanel(nowMs) {
    if (st.panel) return st.panel;
    st.panel = await P.load(url("js"), url("wasm"), nowMs);
    return st.panel;
  }

  // The panel draws the draft layout. A draft the display would refuse is drawn as the last good one.
  function panelLayout() {
    if (!st.panel) return;
    const text = drawText();
    if (text === null || text === st.panelLayout) return;
    const r = typeof st.panel.layout === "function" ? st.panel.layout(text)
      : { ok: false, code: "NOPANEL", message: "panel has no layout support" };
    st.panelHasLayouts = r.ok || r.code !== "NOPANEL";
    if (!r.ok && r.code !== "NOPANEL") say(`The display's code refuses this layout: ${r.message} (${r.code})`);
    st.panelLayout = text;
  }

  // What the panel takes from the feed: the host's frames, never a layout (the editor draws its own draft).
  function wanted(e) { return P.wantsLine(e) && !e.line.startsWith("HB1|T=LAYOUT|"); }

  async function pollFeed() {
    try {
      const resp = await fetch(url("feed") + "?since=" + st.nextId, { cache: "no-store" });
      if (!resp.ok) return;
      const feed = await resp.json();
      const nowMs = feed.now * 1000;
      await ensurePanel(nowMs);
      const restarted = feed.next < st.nextId || (st.nextId > 0 && feed.first > st.nextId);
      if (restarted) { st.entries = []; st.nextId = 0; return pollFeed(); }
      const fresh = (feed.entries || []).filter(wanted);
      const first = st.entries.length === 0;
      st.entries = st.entries.concat(fresh);
      if (st.entries.length > FEED_KEEP) st.entries = st.entries.slice(st.entries.length - FEED_KEEP);
      st.nextId = feed.next;
      if (first) {
        st.panel.replay(st.entries, nowMs);
        st.panelLayout = null;   // a fresh display: the layout goes in again
      } else {
        for (const e of fresh) { st.panel.advance(e.t * 1000); st.panel.feed(e.line, e.t * 1000); }
        st.panel.advance(nowMs);
      }
      st.nowMs = nowMs;
      draw();
      if (Date.now() - st.thumbsAt > 5000) drawThumbs();
    } catch (err) {
      ui.caption.textContent = "The display panel could not start: " + (err && err.message ? err.message : err);
    }
  }

  // Draws page ref into a canvas (any size) with the panel; false when the panel cannot show it.
  function drawPage(ref, canvas) {
    const p = st.panel;
    if (!p) return false;
    panelLayout();
    // A HOME page by its place among the HOME pages the panel holds (an empty one is not drawn yet).
    const view = isHome(ref) ? M.drawable(st.layout).views[M.homeIndex(ref)] : M.viewOf(st.layout, ref);
    const t = st.nowMs || Date.now();
    const shown = !!view && p.show(view);
    const ctx = canvas.getContext("2d");
    if (!shown) {
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = "#9aa5b2";
      ctx.font = `${Math.max(8, canvas.width / 24)}px sans-serif`;
      ctx.textAlign = "center";
      ctx.fillText(M.title(st.layout, ref) + (isHome(ref) && !view ? ": add a tile" : ""), canvas.width / 2, canvas.height / 2);
      return false;
    }
    const image = p.render(t);
    if (canvas.width === W && canvas.height === H) {
      ctx.putImageData(new ImageData(image.data, W, H), 0, 0);
    } else {
      const full = st.scratch || (st.scratch = el("canvas", { width: W, height: H }));
      full.getContext("2d").putImageData(new ImageData(image.data, W, H), 0, 0);
      ctx.imageSmoothingEnabled = true;
      ctx.drawImage(full, 0, 0, canvas.width, canvas.height);
    }
    return true;
  }

  function draw() {
    if (!st.panel) return;
    if (st.selected && st.selected.tile && ui.preview) {
      const t = M.tileAt(st.layout, curHome(), st.selected.tile);
      if (t) drawPage(t.page, ui.preview);
    }
    const ok = drawPage(st.page, ui.canvas);
    if (!ok && isHome(st.page) && !shownHome().tiles.length) ui.caption.textContent = `${M.homeName(curHome())} is empty: add a tile and it is drawn here.`;
    else if (!ok) ui.caption.textContent = "This Host Bridge's display panel cannot draw pages of your own yet; Send still works.";
    else if (!st.panelHasLayouts) ui.caption.textContent = "This display panel draws only the built-in pages; your changes show on the display after Send.";
    else ui.caption.textContent = "Drawn by the display's own code from this draft and the host's live numbers.";
  }

  function drawThumbs() {
    if (!st.panel) return;
    st.thumbsAt = Date.now();
    for (const c of root.querySelectorAll("canvas[data-thumb]")) drawPage(c.dataset.thumb, c);
    draw();   // the big picture's page last, so the panel is left showing it
  }

  // ---- Rendering the editor ---------------------------------------------------------------------------------------

  function render() {
    renderToolbar();
    renderNav();
    renderOverlay();
    renderSide();
    renderTray();
    drawThumbs();
  }

  function sentText() { return st.meta && st.meta.sent ? st.meta.sent.text : null; }

  function renderToolbar() {
    ui.undo.disabled = !st.history.canUndo();
    ui.redo.disabled = !st.history.canRedo();
    const problem = M.check(st.layout);
    const meta = st.meta || {};
    const display = meta.display || {};
    const caps = display.caps || [];
    const noFirmware = display.connected && !caps.includes("layout");
    const answer = meta.answer;
    const sent = meta.sent;
    const text = draftText();
    let pill = ["", ""];
    if (problem) pill = ["Not ready: " + problem.message, "bad"];
    else if (st.sending && !(answer && answer.number === st.sending.number)) {
      pill = Date.now() - st.sending.at > 20000
        ? [`No answer from the display to layout ${st.sending.number}`, "bad"] : ["Sending to the display…", ""];
    } else if (answer && sent && answer.number === sent.number && !answer.ok) {
      const kept = display.layout !== null && display.layout !== undefined ? display.layout : "?";
      pill = [`The display kept layout ${kept}: ${answer.message || answer.code} (${answer.code})`, "bad"];
    } else if (sent && text !== sent.text) pill = ["Changes not sent", "warn"];
    else if (answer && sent && answer.ok && answer.number === sent.number) {
      const at = answer.at ? new Date(answer.at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
      pill = [`On the display: layout ${sent.number}, checked and saved ${at}`, "ok"];
    } else if (!sent && text !== M.format(M.DEFAULT)) pill = ["Changes not sent", "warn"];
    else if (!sent) pill = ["The built-in layout", ""];
    if (noFirmware && !problem) pill = [`The display's firmware (${display.fw || "this version"}) does not take layouts yet`, "bad"];
    else if (noHomes() && !problem) pill = [SAY_NO_HOMES, "bad"];
    ui.pill.textContent = pill[0];
    ui.pill.className = "pe-pill" + (pill[1] ? " is-" + pill[1] : "");
    ui.pill.hidden = !pill[0];
    ui.send.disabled = !!problem || noFirmware || noHomes() || (st.sending && !(answer && answer.number === st.sending.number) && Date.now() - st.sending.at < 20000);
  }

  function thumb(ref) {
    return el("canvas", { class: "pe-thumb", width: THUMB_W * 2, height: THUMB_H * 2, dataset: { thumb: ref }, "aria-hidden": "true" });
  }

  function navItem(ref, label, opts) {
    const o = opts || {};
    const isNew = /^P[1-8]$/.test(ref);
    const item = el("div", {
      class: "pe-item" + (st.page === ref ? " is-on" : "") + (o.dim ? " is-dim" : ""),
      tabindex: "0", role: "button", "aria-pressed": st.page === ref ? "true" : "false",
      "aria-label": label + (o.ringAt !== undefined ? `, ring page ${o.ringAt + 1} of ${st.layout.ring.length}` : "") +
        (o.homeAt !== undefined && st.layout.homes.length > 1 ? `, HOME page ${o.homeAt + 1} of ${st.layout.homes.length}` : ""),
      dataset: Object.assign({ ref }, o.drag ? { drag: o.drag } : {}, o.drop ? { drop: o.drop } : {}),
      onclick: () => { st.page = ref; st.selected = isHome(ref) ? null : { page: ref }; render(); },
      onkeydown: (e) => navKey(e, ref, o),
    }, [thumb(ref), el("span", { class: "pe-item-name", text: label }), isNew ? el("span", { class: "pe-badge", text: "new" }) : null,
      o.drag ? el("span", { class: "pe-grip", "aria-hidden": "true", text: "⋮⋮" }) : null]);
    return item;
  }

  function renderNav() {
    const l = st.layout;
    const ring = l.ring.map((ref, i) => navItem(ref, M.title(l, ref), { drag: "ring:" + ref, drop: "ring:" + i, ringAt: i }));
    const others = [];
    for (const ref of M.OTHER_PAGES) others.push(navItem(ref, M.BUILTIN_TITLES[ref], { drag: ref === M.SETTINGS ? null : "page:" + ref }));
    for (const p of l.pages) if (!l.ring.includes(p.id)) others.push(navItem(p.id, p.title, { drag: "page:" + p.id }));
    for (const ref of M.INFO_PAGES) if (!l.ring.includes(ref)) others.push(navItem(ref, M.BUILTIN_TITLES[ref], { drag: "page:" + ref, dim: true }));
    // Several HOME pages are dragged to reorder them; a tile dropped on one moves there.
    const homes = l.homes.map((h, i) => navItem(M.homeView(i), M.homeName(i),
      { drag: l.homes.length > 1 ? "home:" + i : null, drop: "home:" + i, homeAt: i }));
    ui.nav.replaceChildren(
      el("div", { class: "pe-group" }, [el("b", {}, ["HOME", l.homes.length > 1 ? el("em", { text: "swipe order" }) : null])].concat(homes, [
        el("button", { type: "button", class: "pe-new pe-new-home", onclick: addHomePage,
          disabled: l.homes.length >= M.LIMITS.homes ? true : null, text: "+ HOME page" }),
      ])),
      el("div", { class: "pe-group", dataset: { drop: "ring:end" } }, [el("b", {}, ["Info ring", el("em", { text: "swipe order" })])].concat(ring)),
      el("div", { class: "pe-group" }, [el("b", { text: "Other pages" })].concat(others)),
    );
  }

  function placeRect(place) {
    const r = M.RECTS[4][place];
    const s = st.scale;
    return { left: r[0] * s, top: r[1] * s, width: (r[2] - r[0]) * s, height: (r[3] - r[1]) * s };
  }
  function boxStyle(r, inset) {
    const i = inset || 0;
    return `left:${r.left + i}px;top:${r.top + i}px;width:${r.width - 2 * i}px;height:${r.height - 2 * i}px`;
  }

  function renderOverlay() {
    ui.stage.style.setProperty("--pe-w", W * st.scale + "px");
    ui.stage.style.setProperty("--pe-h", H * st.scale + "px");
    const parts = [];
    if (isHome(st.page)) {
      const h = curHome();
      for (const place of M.PLACES[4]) {
        const tile = M.tileAt(st.layout, h, place);
        const r = placeRect(place);
        const selected = st.selected && st.selected.tile === place;
        const kbAt = st.kb && st.kb.kind === "tile" && st.kb.at === place;
        if (tile) {
          const box = el("div", {
            class: "pe-place has-tile" + (selected ? " is-selected" : "") + (kbAt ? " is-target" : ""), style: boxStyle(r),
            tabindex: "0", role: "button",
            "aria-label": `Tile at ${PLACE_WORDS[place]}: opens ${M.title(st.layout, tile.page)}`,
            dataset: { drag: "tile:" + place, drop: "place:" + place, place },
            onclick: () => { st.selected = { tile: place }; render(); },
            onkeydown: (e) => tileKey(e, place),
          });
          if (selected) {
            box.append(el("button", {
              // On the bottom row the top corner is next to the hub: the × goes to the bottom corner there.
              type: "button", class: "pe-remove" + (place[0] === "B" ? " is-bottom" : ""), "aria-label": "Remove this tile", text: "×",
              onclick: (e) => { e.stopPropagation(); removeTile(place); },
            }));
          }
          parts.push(box);
        } else {
          parts.push(el("button", {
            type: "button", class: "pe-place pe-add" + (kbAt ? " is-target" : ""), style: boxStyle(r, 8 * st.scale / 2),
            dataset: { drop: "place:" + place }, "aria-label": `Add a tile at ${PLACE_WORDS[place]}`,
            onclick: () => addTileAt(place),
          }, [el("span", { text: "+" }), "Add tile"]));
        }
      }
    }
    ui.overlay.replaceChildren(...parts);
    if (st.focusPlace) {
      const target = ui.overlay.querySelector(`[data-place="${st.focusPlace}"]`);
      if (target) target.focus();
      st.focusPlace = null;
    }
  }

  function addTileAt(place) {
    const h = Math.max(0, curHome());
    const free = M.unused(st.layout).find((u) => u.ref !== M.SETTINGS);
    const ref = free ? free.ref : "INFO_2";
    const before = st.layout.homes[h].tiles;
    const r = M.addTile(st.layout, h, ref, place);
    if (apply(r, `Added a tile opening ${M.title(st.layout, ref)}`)) {
      const added = st.layout.homes[h].tiles.find((t) => !before.some((o) => o.place === t.place && o.page === t.page));
      if (added) st.selected = { tile: added.place };
      render();
    }
  }
  function removeTile(place) {
    const h = curHome();
    const tile = M.tileAt(st.layout, h, place);
    if (apply(M.removeTile(st.layout, h, place), tile ? `Removed the ${M.title(st.layout, tile.page)} tile` : "")) {
      st.selected = null;
      render();
    }
  }

  // ---- The side panel ---------------------------------------------------------------------------------------------

  function renderSide() {
    ui.preview = null;
    const l = st.layout;
    const sel = st.selected;
    if (sel && sel.tile && isHome(st.page)) {
      const tile = M.tileAt(l, curHome(), sel.tile);
      if (tile) return ui.side.replaceChildren(...tilePanel(tile));
    }
    if (isHome(st.page)) return ui.side.replaceChildren(...homePanel());
    ui.side.replaceChildren(...pagePanel(st.page));
  }

  function homePanel() {
    const l = st.layout;
    const h = curHome();
    const home = shownHome();
    const several = l.homes.length > 1;
    const name = M.homeName(h);
    return [
      el("h4", {}, [name, el("span", { class: "pe-badge", text: `${home.tiles.length} of 4 places` })]),
      el("p", { class: "pe-note", text: "Click a tile to choose its icon and the page it opens; drag it to another place to swap the two. Four tiles sit round the hub; for more, + HOME page adds another page of four." }),
      el("p", { class: "pe-note", text: several
        ? "On the display, swipe left and right on HOME to go between its pages; dots at the bottom show which. Swipe up from any page comes back to the HOME page you left. Drag a tile onto another HOME page in the list to move it there; drag HOME pages in the list to change their order."
        : "+ HOME page adds another page of tiles: on the display, swipe left and right on HOME to go between them." }),
      el("div", { class: "pe-btns" }, [
        // Not disabled on a full page: the status line then says to add a HOME page.
        el("button", { type: "button", class: "secondary", onclick: () => addTileAt(null), text: "Add tile" }),
        several ? el("button", { type: "button", class: "secondary", disabled: h === 0 ? true : null, text: "Move earlier",
          onclick: () => moveHomePage(h, h - 1) }) : null,
        several ? el("button", { type: "button", class: "secondary", disabled: h === l.homes.length - 1 ? true : null, text: "Move later",
          onclick: () => moveHomePage(h, h + 1) }) : null,
        several ? el("button", { type: "button", class: "secondary pe-red", text: "Delete " + name, onclick: () => deleteHomePage(h) }) : null,
      ]),
    ];
  }

  function addHomePage() {
    const r = M.addHome(st.layout);
    if (apply(r, "New HOME page")) { st.page = M.homeView(r.index); st.selected = null; render(); }
  }
  function moveHomePage(from, to) {
    if (apply(M.moveHome(st.layout, from, to), `${M.homeName(from)} is now ${M.homeName(to)}`)) {
      // The page shown follows the HOME page it was.
      const h = curHome();
      if (h === from) st.page = M.homeView(to);
      else if (h >= 0 && from < h && to >= h) st.page = M.homeView(h - 1);
      else if (h >= 0 && from > h && to <= h) st.page = M.homeView(h + 1);
      render();
    }
  }
  function deleteHomePage(h) {
    const count = st.layout.homes[h].tiles.length;
    if (count && !window.confirm(`Delete ${M.homeName(h)}? Its ${count} tile${count === 1 ? "" : "s"} go${count === 1 ? "es" : ""} to the tray. Undo can bring it back.`)) return;
    if (apply(M.deleteHome(st.layout, h), `${M.homeName(h)} deleted`)) {
      st.page = M.homeView(Math.min(h, st.layout.homes.length - 1));
      st.selected = null;
      render();
    }
  }

  function tilePanel(tile) {
    const l = st.layout;
    const icons = el("div", { class: "pe-icons", role: "radiogroup", "aria-label": "Icon" }, M.ICONS.map((icon) => el("button", {
      type: "button", class: "pe-icon" + (tile.icon === icon ? " is-on" : ""), title: icon, role: "radio",
      "aria-checked": tile.icon === icon ? "true" : "false", "aria-label": icon,
      onclick: () => apply(M.setTile(l, curHome(), tile.place, { icon }), `Icon ${icon}`),
    }, [glyph(icon)])));
    const select = el("select", {
      onchange: (e) => apply(M.setTile(st.layout, curHome(), tile.place, { page: e.target.value }), `Opens ${M.title(st.layout, e.target.value)}`),
    }, M.tileTargets(l).map(([ref, label]) => el("option", { value: ref, selected: ref === tile.page ? true : null, text: label })));
    ui.preview = el("canvas", {
      width: W, height: H, class: "pe-preview", tabindex: "0", role: "button",
      "aria-label": "Preview of " + M.title(l, tile.page) + "; open it",
      onclick: () => openPage(tile.page), onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openPage(tile.page); } },
    });
    return [
      el("h4", {}, ["Tile", el("span", { class: "pe-badge", text: M.homeName(curHome()) + ", " + PLACE_WORDS[tile.place] })]),
      el("label", {}, ["Icon", icons]),
      el("label", {}, ["Opens", select]),
      el("label", {}, ["Preview of " + M.title(l, tile.page)]),
      ui.preview,
      el("p", { class: "pe-note", text: "Click the preview to show it on the big picture; click HOME in the list to come back." }),
      el("div", { class: "pe-btns" }, [el("button", { type: "button", class: "secondary pe-red", onclick: () => removeTile(tile.place), text: "Remove tile" })]),
    ];
  }

  function openPage(ref) {
    st.page = ref === "RING" ? (st.layout.ring[0] || "HOME") : ref;
    st.selected = isHome(st.page) ? null : { page: st.page };
    render();
  }

  // The tiles that open ref, with the HOME page each is on.
  function openers(ref) {
    const l = st.layout;
    const out = [];
    l.homes.forEach((home, h) => {
      for (const t of home.tiles) if (t.page === ref || (t.page === "RING" && l.ring[0] === ref)) out.push({ t, h });
    });
    return out;
  }

  function ringToggle(ref, inRing) {
    return inRing ? el("label", { class: "pe-check" }, [el("input", {
      type: "checkbox", checked: st.layout.ring.includes(ref) ? true : null,
      onchange: (e) => apply(e.target.checked ? M.ringInsert(st.layout, ref) : M.ringRemove(st.layout, ref),
        e.target.checked ? "Added to the ring" : "Taken out of the ring"),
    }), "In the info ring"]) : null;
  }

  function pagePanel(ref) {
    const l = st.layout;
    const custom = M.pageOf(l, ref);
    const ringAt = l.ring.indexOf(ref);
    const badge = ringAt >= 0 ? `Info ring, ${ringAt + 1} of ${l.ring.length}` : custom ? (custom.kind === "METRICS" ? "metrics page" : "workload list") : "built-in page";
    const by = openers(ref);
    const opened = by.length
      ? "Opened by the " + by.map(({ t, h }) => `${t.page === "RING" ? "Info" : M.title(l, t.page)} tile (${l.homes.length > 1 ? M.homeName(h) + ", " : ""}${PLACE_WORDS[t.place]})`).join(", ") + "."
      : ringAt >= 0 ? "Reached by swiping round the ring." : "No tile opens it and it is not in the ring: it waits in the tray.";
    const head = [el("h4", {}, [custom ? custom.title : M.BUILTIN_TITLES[ref], el("span", { class: "pe-badge", text: badge })])];
    if (!custom) {
      const isInfo = M.INFO_PAGES.includes(ref);
      return head.concat([
        ringToggle(ref, isInfo),
        el("p", { class: "pe-note", text: opened }),
        el("p", { class: "pe-note", text: isInfo ? "Built-in pages can be taken out of the ring, never deleted." : "A built-in page: it stays, and a tile opens it." }),
        isInfo && ringAt >= 0 ? el("div", { class: "pe-btns" }, [
          el("button", { type: "button", class: "secondary", disabled: ringAt === 0 ? true : null, onclick: () => apply(M.ringInsert(l, ref, 0), "Moved to first"), text: "Move to first" }),
          el("button", { type: "button", class: "secondary pe-red", onclick: () => apply(M.ringRemove(l, ref), "Taken out of the ring"), text: "Take out of ring" }),
        ]) : null,
      ]);
    }
    const titleInput = el("input", { type: "text", value: custom.title, maxlength: "32", "aria-label": "Title" });
    titleInput.addEventListener("change", () => apply(M.setPage(st.layout, ref, { title: titleInput.value }), "Title changed"));
    const out = head.concat([el("label", {}, ["Title", titleInput])]);
    if (custom.kind === "METRICS") {
      const list = el("div", { class: "pe-list" }, M.METRICS.map((key) => {
        const at = custom.items.indexOf(key);
        return el("label", { class: "pe-check" + (at < 0 ? " is-dim" : "") }, [
          el("input", { type: "checkbox", checked: at >= 0 ? true : null, onchange: (e) => {
            const items = e.target.checked ? custom.items.concat([key]) : custom.items.filter((k) => k !== key);
            apply(M.setPage(st.layout, ref, { items }), e.target.checked ? `${M.METRIC_NAMES[key]} added` : `${M.METRIC_NAMES[key]} taken off`);
          } }),
          el("span", { class: "pe-grow", text: M.METRIC_NAMES[key] }),
          at > 0 ? el("button", { type: "button", class: "pe-mini", "aria-label": "Earlier", text: "▲", onclick: (e) => {
            e.preventDefault();
            const items = custom.items.slice();
            items.splice(at, 1);
            items.splice(at - 1, 0, key);
            apply(M.setPage(st.layout, ref, { items }), `${M.METRIC_NAMES[key]} moved earlier`);
          } }) : null,
          el("span", { class: "pe-ord", text: at >= 0 ? String(at + 1) : "" }),
        ]);
      }));
      out.push(el("label", {}, ["Values (up to four, in this order)", list]), ringToggle(ref, true));
    } else {
      const host = ((st.meta && st.meta.names) || {})[custom.kind === "VMS" ? "vms" : "docker"] || [];
      const names = host.concat(custom.items.filter((n) => !host.includes(n)));
      const list = el("div", { class: "pe-list" }, names.length ? names.map((name) => {
        const on = custom.items.includes(name);
        return el("label", { class: "pe-check" + (on ? "" : " is-dim") }, [
          el("input", { type: "checkbox", checked: on ? true : null, onchange: (e) => {
            const items = e.target.checked ? custom.items.concat([name]) : custom.items.filter((n) => n !== name);
            apply(M.setPage(st.layout, ref, { items }), e.target.checked ? `${name} added` : `${name} taken off`);
          } }),
          el("span", { class: "pe-grow", text: name }),
          host.includes(name) ? null : el("small", { text: "not on the host now" }),
        ]);
      }) : [el("p", { class: "pe-note", text: "The host has sent no " + (custom.kind === "VMS" ? "VMs" : "containers") + " yet." })]);
      out.push(
        el("label", {}, ["Shows", el("select", {
          onchange: (e) => apply(M.setPage(st.layout, ref, { kind: e.target.value }), "Kind changed"),
        }, [el("option", { value: "DOCKER", selected: custom.kind === "DOCKER" ? true : null, text: "Docker containers" }),
          el("option", { value: "VMS", selected: custom.kind === "VMS" ? true : null, text: "Virtual machines" })])]),
        el("label", {}, [`${custom.kind === "VMS" ? "VMs" : "Containers"} on this host (${custom.items.length} chosen)`, list]),
        el("p", { class: "pe-note", text: "Chosen by name. One that is not on the host is left out; the page says so when none are." }),
      );
    }
    out.push(el("p", { class: "pe-note", text: opened }), el("div", { class: "pe-btns" }, [el("button", {
      type: "button", class: "secondary pe-red", text: "Delete page",
      onclick: () => {
        if (!window.confirm(`Delete the page "${custom.title}"? Tiles that open it go too. Undo can bring it back.`)) return;
        if (apply(M.deletePage(st.layout, ref), "Page deleted")) { st.page = "HOME"; st.selected = null; render(); }
      },
    })]));
    return out;
  }

  // ---- The tray ---------------------------------------------------------------------------------------------------

  function renderTray() {
    const items = M.unused(st.layout).map((u) => el("div", {
      class: "pe-chip", tabindex: "0", role: "button", dataset: { drag: "tray:" + u.ref },
      "aria-label": u.label + (u.tile ? ": press Enter to put it on HOME" : ": press Enter to add it"),
      onkeydown: (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        trayAdd(u.ref);
      },
    }, [u.tile ? glyph(M.defaultIcon(st.layout, u.ref), "pe-chip-icon") : thumb(u.ref), u.label]));
    ui.tray.replaceChildren(el("b", { text: "Not in use" }), ...items,
      el("span", { class: "pe-note pe-tray-note", text: items.length ? "Drag onto HOME, into the ring or onto a page. Removed things wait here." : "Everything is in use. Drag a tile or a ring page here to take it out." }));
  }

  function trayAdd(ref) {
    const p = M.pageOf(st.layout, ref);
    if (M.INFO_PAGES.includes(ref) || (p && p.kind === "METRICS")) apply(M.ringInsert(st.layout, ref), "Added to the ring");
    else apply(M.addTile(st.layout, Math.max(0, curHome()), ref), "Added to " + M.homeName(Math.max(0, curHome())));
  }

  // ---- Drag and drop ----------------------------------------------------------------------------------------------
  // Mouse: drag once the pointer has moved 5 px. Touch and pen: press and hold 300 ms, then drag (a plain swipe still
  // scrolls the page). Drop places are any element with data-drop; Escape puts the thing back.

  const drag = { pending: null, active: null };

  function dropTargetAt(x, y) {
    const hit = document.elementFromPoint(x, y);
    const target = hit && hit.closest("[data-drop]");
    if (!target || !root.contains(target)) return null;
    let drop = target.dataset.drop;
    // Over a ring page: before it in its upper half, after it in its lower half.
    if (drop.startsWith("ring:") && drop !== "ring:end") {
      const r = target.getBoundingClientRect();
      const i = Number(drop.slice(5)) + (y > r.top + r.height / 2 ? 1 : 0);
      drop = "ring:" + i;
    }
    return { el: target, drop };
  }

  function ghostFor(source, el0) {
    const [kind, ref] = source.split(":");
    if (kind === "tile") {
      // The tile's own pixels, lifted off the picture.
      const r = M.RECTS[4][ref];
      const c = el("canvas", { width: (r[2] - r[0]) * st.scale, height: (r[3] - r[1]) * st.scale, class: "pe-ghost pe-ghost-tile" });
      c.getContext("2d").drawImage(ui.canvas, r[0], r[1], r[2] - r[0], r[3] - r[1], 0, 0, c.width, c.height);
      return c;
    }
    const g = el0.cloneNode(true);
    g.className += " pe-ghost";
    g.style.width = el0.getBoundingClientRect().width + "px";
    for (const c of g.querySelectorAll("canvas")) c.remove();
    return g;
  }

  function startDrag(p) {
    drag.active = { source: p.source, el: p.el, ghost: ghostFor(p.source, p.el), dx: p.dx, dy: p.dy, target: null };
    document.body.append(drag.active.ghost);
    p.el.classList.add("is-lifted");
    root.classList.add("is-dragging");
    moveDrag(p.x, p.y);
  }

  function moveDrag(x, y) {
    const a = drag.active;
    a.ghost.style.left = x - a.dx + "px";
    a.ghost.style.top = y - a.dy + "px";
    const t = dropTargetAt(x, y);
    for (const e of root.querySelectorAll(".is-droptarget, .pe-ins-before, .pe-ins-after")) e.classList.remove("is-droptarget", "pe-ins-before", "pe-ins-after");
    a.target = t;
    if (!t) return;
    if (t.drop.startsWith("ring:") && t.el.dataset.drop !== "ring:end") {
      const before = Number(t.drop.slice(5)) === Number(t.el.dataset.drop.slice(5));
      t.el.classList.add(before ? "pe-ins-before" : "pe-ins-after");
    } else {
      t.el.classList.add("is-droptarget");
    }
  }

  function endDrag(cancel) {
    const a = drag.active;
    drag.active = null;
    drag.pending = null;
    if (!a) return;
    a.ghost.remove();
    a.el.classList.remove("is-lifted");
    root.classList.remove("is-dragging");
    for (const e of root.querySelectorAll(".is-droptarget, .pe-ins-before, .pe-ins-after")) e.classList.remove("is-droptarget", "pe-ins-before", "pe-ins-after");
    if (cancel || !a.target) { if (!cancel) say(""); render(); return; }
    drop(a.source, a.target.drop);
  }

  function drop(source, target) {
    const l = st.layout;
    const [kind, ref] = source.split(":");
    const [tkind, tref] = target.split(":");
    const h = Math.max(0, curHome());
    if (kind === "tile") {
      if (tkind === "place") { if (apply(M.moveTile(l, h, ref, tref), `Tile moved to ${PLACE_WORDS[tref]}`)) st.selected = { tile: tref }; }
      else if (tkind === "home") { if (apply(M.moveTileToHome(l, h, ref, Number(tref)), `Tile moved to ${M.homeName(Number(tref))}`)) st.selected = null; }
      else if (tkind === "tray") { removeTile(ref); return; }
      render();
      return;
    }
    if (kind === "home") {
      if (tkind === "home") moveHomePage(Number(ref), Number(tref));
      else render();
      return;
    }
    if (kind === "ring") {
      if (tkind === "ring") apply(M.ringInsert(l, ref, tref === "end" ? l.ring.length : Number(tref)), "Ring order changed");
      else if (tkind === "tray") apply(M.ringRemove(l, ref), "Taken out of the ring");
      else if (tkind === "place") apply(M.addTile(l, h, ref, tref), "Added to " + M.homeName(h));
      else if (tkind === "home") apply(M.addTile(l, Number(tref), ref), "Added to " + M.homeName(Number(tref)));
      render();
      return;
    }
    // From the tray or the list of pages.
    if (tkind === "place") apply(M.addTile(l, h, ref, tref), "Added to " + M.homeName(h));
    else if (tkind === "home") apply(M.addTile(l, Number(tref), ref), "Added to " + M.homeName(Number(tref)));
    else if (tkind === "ring") apply(M.ringInsert(l, ref, tref === "end" ? l.ring.length : Number(tref)), "Added to the ring");
    render();
  }

  root.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const src = e.target.closest("[data-drag]");
    if (!src || !root.contains(src) || e.target.closest(".pe-remove")) return;
    const r = src.getBoundingClientRect();
    const p = { source: src.dataset.drag, el: src, x0: e.clientX, y0: e.clientY, x: e.clientX, y: e.clientY,
      dx: e.clientX - r.left, dy: e.clientY - r.top, touch: e.pointerType !== "mouse", timer: null };
    drag.pending = p;
    if (p.touch) p.timer = setTimeout(() => { if (drag.pending === p) startDrag(p); }, 300);
  });
  document.addEventListener("pointermove", (e) => {
    if (drag.active) { moveDrag(e.clientX, e.clientY); return; }
    const p = drag.pending;
    if (!p) return;
    p.x = e.clientX;
    p.y = e.clientY;
    const moved = Math.max(Math.abs(p.x - p.x0), Math.abs(p.y - p.y0));
    if (p.touch) { if (moved > 8) { clearTimeout(p.timer); drag.pending = null; } return; }
    if (moved > 5) startDrag(p);
  });
  document.addEventListener("pointerup", () => {
    if (drag.pending) { clearTimeout(drag.pending.timer); drag.pending = null; }
    if (drag.active) endDrag(false);
  });
  document.addEventListener("pointercancel", () => {
    if (drag.pending) { clearTimeout(drag.pending.timer); drag.pending = null; }
    if (drag.active) endDrag(true);
  });
  // A drag with a finger must not scroll the page under it.
  document.addEventListener("touchmove", (e) => { if (drag.active) e.preventDefault(); }, { passive: false });
  // A click that ended a drag is not also a click.
  root.addEventListener("click", (e) => { if (root.classList.contains("is-dragging")) e.stopPropagation(); }, true);

  // ---- Keyboard -----------------------------------------------------------------------------------------------------

  function tileKey(e, place) {
    const h = curHome();
    const places = M.PLACES[4];
    const cols = 2;
    if (st.kb && st.kb.kind === "tile") {
      let i = places.indexOf(st.kb.at);
      if (e.key === "ArrowLeft" && i % cols > 0) i--;
      else if (e.key === "ArrowRight" && i % cols < cols - 1) i++;
      else if (e.key === "ArrowUp" && i >= cols) i -= cols;
      else if (e.key === "ArrowDown" && i + cols < places.length) i += cols;
      else if (e.key === " " || e.key === "Enter") {
        e.preventDefault();
        const from = st.kb.place;
        const to = st.kb.at;
        st.kb = null;
        if (apply(M.moveTile(st.layout, h, from, to), `Dropped at ${PLACE_WORDS[to]}`)) st.selected = { tile: to };
        st.focusPlace = to;
        render();
        return;
      } else if (e.key === "Escape") {
        st.kb = null;
        announce("Put back");
        st.focusPlace = place;
        render();
        return;
      } else return;
      e.preventDefault();
      st.kb.at = places[i];
      const there = M.tileAt(st.layout, h, places[i]);
      announce(`${PLACE_WORDS[places[i]]}, place ${i + 1} of ${places.length}${there && places[i] !== st.kb.place ? ", swaps with " + M.title(st.layout, there.page) : ""}`);
      st.focusPlace = place;
      renderOverlay();
      return;
    }
    if (e.key === " ") {
      e.preventDefault();
      st.kb = { kind: "tile", place, at: place };
      st.selected = { tile: place };
      announce(`Lifted the ${M.title(st.layout, M.tileAt(st.layout, h, place).page)} tile. Arrows move it, Space drops it, Escape puts it back.`);
      st.focusPlace = place;
      render();
    } else if (e.key === "Enter") {
      e.preventDefault();
      st.selected = { tile: place };
      st.focusPlace = place;
      render();
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      removeTile(place);
    }
  }

  function navKey(e, ref, o) {
    const ring = st.layout.ring;
    if (o.ringAt === undefined) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.currentTarget.click(); }
      return;
    }
    if (st.kb && st.kb.kind === "ring" && st.kb.ref === ref) {
      if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        const at = ring.indexOf(ref);
        const to = e.key === "ArrowUp" ? at - 1 : at + 1;
        if (to < 0 || to >= ring.length) return;
        const r = M.ringMove(st.layout, at, to);
        if (r.error) return say(r.error);
        st.layout = r.layout;   // moved live; one undo step when it is dropped
        announce(`${M.title(st.layout, ref)}, ring page ${to + 1} of ${ring.length}`);
        renderNav();
        drawThumbs();
        const item = ui.nav.querySelector(`[data-ref="${ref}"]`);
        if (item) item.focus();
      } else if (e.key === " " || e.key === "Enter") {
        e.preventDefault();
        const moved = st.layout;
        st.layout = M.clone(st.history.now);
        st.kb = null;
        apply({ layout: moved }, "Dropped");
      } else if (e.key === "Escape") {
        st.layout = M.clone(st.history.now);
        st.kb = null;
        announce("Put back");
        render();
      }
      return;
    }
    if (e.key === " ") {
      e.preventDefault();
      st.kb = { kind: "ring", ref };
      announce(`Lifted ${M.title(st.layout, ref)}. Up and down arrows move it, Space drops it, Escape puts it back.`);
    } else if (e.key === "Enter") {
      e.preventDefault();
      e.currentTarget.click();
    }
  }

  document.addEventListener("keydown", (e) => {
    if (!document.body.classList.contains("view-pages")) return;
    if (drag.active && e.key === "Escape") { e.preventDefault(); endDrag(true); return; }
    const typing = e.target && (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || e.target.tagName === "TEXTAREA");
    if (typing) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && (e.key === "z" || e.key === "Z")) { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
    else if (mod && (e.key === "y" || e.key === "Y")) { e.preventDefault(); redo(); }
  });

  // ---- Talking to Host Bridge -------------------------------------------------------------------------------------

  async function refresh() {
    try {
      const resp = await fetch(url("layout"), { cache: "no-store" });
      if (!resp.ok) return;
      st.meta = await resp.json();
      if (!st.loaded) {
        st.loaded = true;
        st.layout = M.upgrade(st.meta.draft);
        st.history.reset(st.layout);
        if (st.meta.draft_error) say(`The saved draft breaks a rule: ${st.meta.draft_error.message}`);
        render();
      } else {
        const answer = st.meta.answer;
        if (st.sending && answer && answer.number === st.sending.number) st.sending = null;
        const note = st.meta.display && st.meta.display.note;
        if (note && note.at > st.noteAt) {
          st.noteAt = note.at;
          if (!/^Sent layout/.test(note.text)) say(note.text);
        }
        renderToolbar();
      }
    } catch (err) {
      say("Host Bridge did not answer: " + err);
    }
  }

  function fit() {
    const center = ui.stage.parentElement;
    const room = center ? center.clientWidth : W * 2;
    const scale = Math.max(0.6, Math.min(2, room / W));
    if (Math.abs(scale - st.scale) > 0.01) { st.scale = scale; renderOverlay(); }
  }

  function visible() { return document.body.classList.contains("view-pages"); }
  let timers = null;
  function tick() {
    if (!visible()) return;
    if (!st.loaded) { refresh().then(() => pollFeed()); return; }
    fit();
    pollFeed();
  }
  function slowTick() { if (visible()) refresh(); }

  build();
  render();
  // Polls only while the tab is shown (the Dashboard's Display card keeps its own panel).
  timers = [setInterval(tick, 2000), setInterval(slowTick, 1500)];
  window.addEventListener("resize", () => { if (visible()) fit(); });
  new MutationObserver(() => { if (visible()) { fit(); tick(); } }).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  window.__pagesEditor = { st, render, drop };   // for checks in a browser console
  void timers;
})();
