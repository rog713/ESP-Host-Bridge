// Runs the Pages editor's model (pages_editor/pages_model.js) under node for test_pages_editor.py.
//   node pages_model_node.mjs <pages_editor dir> <layout vectors json>
// Prints JSON: {format: [{name, text}] for the good vectors' layouts, checks: [{name, code}] , cases: {name: result}}.
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const [dir, vectorsPath, layoutsPath] = process.argv.slice(2);
const require = createRequire(import.meta.url);
const M = require(path.join(dir, "pages_model.js"));
const layouts = JSON.parse(fs.readFileSync(layoutsPath, "utf8"));   // {name: layout dict} made by layout.py
const out = { format: {}, check: {}, cases: {} };
for (const [name, l] of Object.entries(layouts)) {
  out.format[name] = M.format(l);
  const c = M.check(l);
  out.check[name] = c ? c.code : "";
}

const tiles = (l, h = 0) => l.homes[h].grid + ":" + l.homes[h].tiles.map((t) => `${t.place}=${t.page}`).join(",");
const D = M.DEFAULT;
const r = {};
// Moving onto a used place swaps; onto a free one moves.
r.swap = tiles(M.moveTile(D, 0, "TR", "BL").layout);
// A HOME page holds four tiles: a fifth is refused, on a free place or on a used one.
r.fifth = M.addTile(D, 0, "INFO_2").error || "";
r.dropOnFull = M.addTile(D, 0, "INFO_3", "TR").error || "";
// A tile dropped on a used place of a page with room: the old tile moves to the first free place.
r.dropOnUsed = tiles(M.addTile(M.removeTile(D, 0, "TL").layout, 0, "INFO_3", "TR").layout);
r.removeSettings = M.removeTile(D, 0, "BR").error || "";
r.retargetSettings = M.setTile(D, 0, "BR", { page: "DOCKER" }).error || "";
// Ring.
r.ringMove = M.ringMove(D, 0, 2).layout.ring.join(",");
r.ringMoveBack = M.ringMove(D, 3, 0).layout.ring.join(",");
const withPage = M.addPage(D, "METRICS");
r.newId = withPage.id;
r.ringAdd = M.ringInsert(withPage.layout, withPage.id, 1).layout.ring.join(",");
const list = M.addPage(D, "DOCKER");
r.ringKind = M.ringInsert(list.layout, list.id, 0).error || "";
r.listInvalid = (M.check(list.layout) || {}).code || "";
let ten = M.clone(D);
const p3 = M.addPage(ten, "METRICS"); ten = p3.layout;
const p4 = M.addPage(ten, "METRICS"); ten = p4.layout;
const p5 = M.addPage(ten, "METRICS"); ten = p5.layout;
ten = M.ringInsert(ten, p3.id).layout; ten = M.ringInsert(ten, p4.id).layout; ten = M.ringInsert(ten, p5.id).layout;
r.ringTen = ten.ring.length;
const p6 = M.addPage(ten, "METRICS");
r.ringFull = M.ringInsert(p6.layout, p6.id).error || "";
let one = M.clone(D); one.ring = ["INFO_1"];
r.ringEmpty = M.ringRemove(one, "INFO_1").error || "";
// Pages.
let eight = M.clone(D);
for (let i = 0; i < 8; i++) eight = M.addPage(eight, "METRICS").layout;
r.pagesFull = M.addPage(eight, "METRICS").error || "";
const del = M.deletePage(M.addTile(M.removeTile(M.ringInsert(withPage.layout, withPage.id).layout, 0, "TL").layout, 0, withPage.id).layout, withPage.id).layout;
r.deleted = tiles(del) + "|" + del.ring.join(",") + "|" + del.pages.length;
r.title33 = M.setPage(withPage.layout, withPage.id, { title: "A".repeat(33) }).error || "";
r.metrics5 = M.setPage(withPage.layout, withPage.id, { items: ["CPU", "MEM", "TEMP", "DISKT", "UP"] }).error || "";
r.unused = M.unused(M.removeTile(D, 0, "TL").layout).map((u) => u.ref).join(",");
// Undo and redo.
const h = new M.History(D);
h.push(M.moveTile(D, 0, "TR", "BL").layout);
h.push(M.removeTile(h.now, 0, "TL").layout);
const u1 = tiles(h.undo()); const u2 = tiles(h.undo()); const u3 = h.undo(); const r1 = tiles(h.redo());
r.undo = [u1, u2, u3 === null ? "none" : "?", r1].join(" ; ");
// Views.
r.views = [M.viewOf(D, "RING"), M.viewOf(D, "P3"), M.refOfView("PAGE_3"), M.refOfView("DOCKER")].join(",");
// HOME pages.
const two = M.addHome(D);
r.addHome = two.index + "|" + ((M.check(two.layout) || {}).message || "");
const moved = M.moveTileToHome(two.layout, 0, "BR", 1).layout;   // Settings to HOME 2
r.moveToHome = tiles(moved, 0) + " / " + tiles(moved, 1) + " / " + ((M.check(moved) || {}).code || "ok");
r.format2 = M.format(moved).split("\n").filter((x) => x.startsWith("HOME")).join(" | ");
r.deleteSettingsHome = M.deleteHome(moved, 1).error || "";
r.deleteLastHome = M.deleteHome(D, 0).error || "";
const withBack = M.moveTileToHome(moved, 1, "TL", 0).layout;      // Settings back; HOME 2 empty
r.deleteEmpty = M.deleteHome(withBack, 1).layout.homes.length;
r.reorder = M.moveHome(moved, 1, 0).layout.homes.map((x) => x.tiles.length).join(",");
let full = moved;
for (const ref of ["INFO_2", "INFO_3", "INFO_4"]) full = M.addTile(full, 1, ref).layout;
r.homeFull = M.moveTileToHome(full, 0, "TL", 1).error || "";
r.addOnFull = M.addTile(full, 1, "INFO_5").error || "";
r.toFreePlace = tiles(M.moveTileToHome(M.addTile(moved, 1, "INFO_2").layout, 0, "TL", 1).layout, 1);
let sixGrid = M.clone(D); sixGrid.homes[0].grid = 6;
r.gridSix = (M.check(sixGrid) || {}).code || "";
let four = D;
for (let i = 0; i < 3; i++) four = M.addHome(four).layout;
r.homesFull = M.addHome(four).error || "";
r.drawable = M.drawable(two.layout).views.join(",") + "|" + M.drawable(two.layout).layout.homes.length;
r.homeViews = [M.homeView(0), M.homeView(2), M.homeIndex("HOME_3"), M.homeIndex("PAGE_1"), M.title(D, "HOME_2")].join(",");
r.upgrade = tiles(M.upgrade({ home: D.homes[0], ring: D.ring, pages: [] }));
r.removeSettingsTwo = M.removeTile(M.addTile(moved, 0, "SETTINGS_1").layout, 1, "TL").error || "removed";
out.cases = r;
process.stdout.write(JSON.stringify(out));
