// Runs the web page's display panel (display_panel.js over hk_panel.wasm) under node for test_display_panel.py.
//   node display_panel_node.mjs <display_panel dir> <request.json>
// request: {entries: [{t, dir, line}], view, at_ms, shot?: {page, layers, w, h, rgb565}}
// Answers JSON: the panel's frame (rgb565 base64), describe(), a few hits, and, with a shot, compare() and verdict().
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const [dir, requestPath] = process.argv.slice(2);
const require = createRequire(import.meta.url);
const api = require(path.join(dir, "display_panel.js"));
const factory = require(path.join(dir, "hk_panel.js"));
const req = JSON.parse(fs.readFileSync(requestPath, "utf8"));

const panel = await api.load(factory, null, req.at_ms);
const fed = panel.replay(req.entries, req.at_ms);
const shown = panel.show(req.view);
panel.render(req.at_ms);
const image = panel.render(req.at_ms);
const frame = panel.frame565();
const out = {
  fed, shown, view: panel.view(), describe: panel.describe(),
  rgba_ok: image.data.length === panel.width * panel.height * 4,
  frame: Buffer.from(frame.buffer).toString("base64"),
  labels: panel.hits().hits.filter((h) => h.kind === "label").map((h) => h.text),
};
if (req.shot) {
  const px = api.pixelsOfBase64(req.shot.rgb565, req.shot.w * req.shot.h);
  const diff = api.compare(frame, px, req.shot.w, req.shot.h);
  out.diff = { pixels: diff.pixels, boxes: diff.boxes, cells: diff.cells.length };
  out.verdict = api.verdict(req.shot, out.describe, diff);
}
console.log(JSON.stringify(out));
