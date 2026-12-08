// Checks the panel module (build.py step 4): each replayable scene of the Mac renders, fed to the module as host lines
// through its API, must draw exactly the Mac's picture; hkp_hits must describe the page; the live path (hkp_advance)
// must bring up the host offline screen once the host goes quiet.
//
//   node check.mjs <hk_panel.js> <scenes.txt from "render_pages lines"> <Mac PPM folder>
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const [jsPath, scenesPath, ppmDir] = process.argv.slice(2);
const require = createRequire(import.meta.url);
const M = await require(path.resolve(jsPath))();

const W = M._hkp_width();
const H = M._hkp_height();
function withString(text, fn) {
  const ptr = M.stringToNewUTF8(text);
  try { return fn(ptr); } finally { M._free(ptr); }
}
const feed = (line, t) => withString(line, (p) => M._hkp_feed(p, t));
const show = (view) => withString(view, (p) => M._hkp_show(p));
const describe = () => M.UTF8ToString(M._hkp_describe());

function readPpm(file) {
  const data = fs.readFileSync(file);
  let at = 0;
  const fields = [];
  while (fields.length < 4) {
    let end = at;
    while (data[end] !== 0x0a && data[end] !== 0x20) end++;
    fields.push(data.subarray(at, end).toString());
    at = end + 1;
  }
  if (fields[0] !== "P6" || +fields[1] !== W || +fields[2] !== H) throw new Error(`${file}: not a ${W}x${H} PPM`);
  return data.subarray(at);
}

// RGB565 to 8 bits a channel, as render_pages.c write_ppm.
function frameRgb() {
  const px = new Uint16Array(M.HEAPU16.buffer, M._hkp_frame565(), W * H);
  const rgb = Buffer.alloc(W * H * 3);
  for (let i = 0; i < W * H; i++) {
    const c = px[i];
    rgb[i * 3] = Math.floor(((c >> 11) & 0x1f) * 255 / 31);
    rgb[i * 3 + 1] = Math.floor(((c >> 5) & 0x3f) * 255 / 63);
    rgb[i * 3 + 2] = Math.floor((c & 0x1f) * 255 / 31);
  }
  return rgb;
}

const scenes = [];
for (const raw of fs.readFileSync(scenesPath, "utf8").split("\n")) {
  if (!raw) continue;
  const [kind, a, ...rest] = raw.split("\t");
  if (kind === "S") scenes.push({ name: a, steps: [] });
  else scenes.at(-1).steps.push({ kind, a, b: rest.join("\t") });
}

M._hkp_init(100000);
let failures = 0;
let compared = 0;
for (const scene of scenes) {
  const first = scene.steps.find((s) => s.kind === "F");
  M._hkp_reset(first ? +first.a : 100000);
  withString("", (p) => M._hkp_layout(p));
  let end = 0;
  for (const s of scene.steps) {
    if (s.kind === "F") feed(s.b, +s.a);
    else if (s.kind === "L") {
      const answer = M.UTF8ToString(withString(s.a.replaceAll("|", "\n"), (p) => M._hkp_layout(p)));
      if (answer !== "") { console.error(`${scene.name}: layout refused: ${answer}`); failures++; }
    }
    else if (s.kind === "T") M._hkp_tick_1s(+s.a);
    else if (s.kind === "V") {
      if (!show(s.a)) { console.error(`${scene.name}: no page ${s.a}`); failures++; }
    } else if (s.kind === "E") end = +s.a;
  }
  M._hkp_render(end);
  // Render twice, as the Mac's advance() lets LVGL settle before the picture is taken.
  M._hkp_render(end);
  const want = readPpm(path.join(ppmDir, `${scene.name}.ppm`));
  const got = frameRgb();
  if (!got.equals(want)) {
    let n = 0;
    for (let i = 0; i < got.length; i += 3) if (got[i] !== want[i] || got[i + 1] !== want[i + 1] || got[i + 2] !== want[i + 2]) n++;
    console.error(`${scene.name}: ${n} pixels differ from the Mac render`);
    failures++;
  }
  compared++;
}

// A layout the display would refuse is refused with the contract's code, and changes nothing.
{
  withString("", (p) => M._hkp_layout(p));
  const answer = M.UTF8ToString(withString("HKL 1\nHOME 4 TL:info:RING\nRING INFO_1\n", (p) => M._hkp_layout(p)));
  if (!answer.startsWith("RULE\t") || show("PAGE_1")) {
    console.error(`layout: a refused layout answered "${answer}"`);
    failures++;
  }
}

// Layout lines in the feed are taken as the display takes them: a whole good layout is drawn, a damaged one is not.
{
  const vec = JSON.parse(fs.readFileSync(new URL("../../contracts/hb1/vectors/layout.json", import.meta.url), "utf8"));
  withString("", (p) => M._hkp_layout(p));
  const bad = vec.frames.bad_transport.find((c) => c.code === "CRC");
  for (const line of bad.lines) feed(line, 700000);
  const before = show("PAGE_1");
  vec.frames.lines.forEach((line, i) => feed(line, 700100 + i));
  const after = show("PAGE_1");
  if (before || !after) {
    console.error(`feed: a damaged layout drawn ${before}, a good one drawn ${after}`);
    failures++;
  }
  withString("", (p) => M._hkp_layout(p));
}

// What was drawn where, on HOME of the first scene's model.
M._hkp_reset(100000);
let last = 100000;
for (const s of scenes[0].steps) if (s.kind === "F") { feed(s.b, +s.a); last = +s.a; }
show("DOCKER");
M._hkp_render(last);
const hits = JSON.parse(M.UTF8ToString(M._hkp_hits()));
const labels = hits.hits.filter((h) => h.kind === "label").map((h) => h.text);
const inside = hits.hits.every((h) => h.x < W && h.y < H && h.w > 0 && h.h > 0);
if (hits.page !== "DOCKER" || !labels.includes("nginx") || !hits.hits.some((h) => h.tap) || !inside) {
  console.error(`hits: page ${hits.page}, ${hits.hits.length} hits, labels ${labels.slice(0, 12).join(" | ")}`);
  failures++;
}

// The live path: a host that goes quiet brings up HOST OFFLINE, as on the display.
M._hkp_reset(500000);
feed("HB1|T=HELLO|SEQ=1|SESSION=C1|HOSTNAME=host-a|PWR=RUNNING|PROTO=2|TIME=1796400000|TZ=-360", 500000);
M._hkp_advance(501000);
M._hkp_render(501000);
const before = describe();
M._hkp_advance(600000);
M._hkp_render(600000);
const after = describe();
if (before !== "HOME\t" || after !== "HOME\tOFFLINE") {
  console.error(`live: "${before}" then "${after}"`);
  failures++;
}

if (failures) {
  console.log(`FAIL: ${failures} problems`);
  process.exit(1);
}
console.log(`${compared} scenes fed as host lines through the panel equal the Mac renders; hits and the live path check out`);
