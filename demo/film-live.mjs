// Films a live run of `make flagsmith-demo MANUAL=1` (take1) or `make flagsmith-diagnostic MANUAL=1` (take2) for the
// video: Google Chrome driven by playwright-core follows the demo's log, and films each shot as its own short
// recording (<out>/<shot>.webm), clicking Approve (or Run the test) when the log asks for a person. Each shot's
// settled part is marked in <out>/marks.json (seconds into its own recording), so the cut skips page loads.
// One recording per shot, because a long screencast drifts against the wall clock and can't be cut by time.
//
//   FS_TOKEN=<local Flagsmith session> STATE=flagsmith/state.json.cache node demo/film-live.mjs take1 <log> <out-dir>
//
// FS_TOKEN signs the browser into the local self-hosted Flagsmith (the `t` cookie its dashboard reads), from the
// localhost-only test account in flagsmith/local-credentials.env; nothing is typed into a login form.
import { chromium } from "playwright-core";
import fs from "node:fs";
import path from "node:path";

const [take, LOG, OUT] = process.argv.slice(2);
const APP = "http://localhost:8090", FSM = "http://localhost:8000";
const S = JSON.parse(fs.readFileSync(process.env.STATE, "utf8"));
const FEATURES = `${FSM}/project/${S.project}/environment/${S.env_key}/features`;
const W = 1440, H = 810;
fs.mkdirSync(OUT, { recursive: true });
const MARKS = path.join(OUT, "marks.json");
const marks = fs.existsSync(MARKS) ? JSON.parse(fs.readFileSync(MARKS, "utf8")) : {};

const CURSOR = () => {          // a visible cursor: headless video has none
  const put = () => {
    if (document.getElementById("demo-cursor")) return;
    const c = document.createElement("div");
    c.id = "demo-cursor";
    c.style.cssText = "position:fixed;z-index:2147483647;width:22px;height:22px;border-radius:50%;border:2px solid #fff;" +
      "box-shadow:0 0 0 1px rgba(0,0,0,.35);background:rgba(255,122,69,.6);pointer-events:none;" +
      "transform:translate(-50%,-50%);transition:transform .12s;left:-60px;top:-60px";
    document.documentElement.appendChild(c);
    addEventListener("mousemove", (e) => { c.style.left = e.clientX + "px"; c.style.top = e.clientY + "px"; }, true);
    addEventListener("mousedown", () => { c.style.transform = "translate(-50%,-50%) scale(.65)"; }, true);
    addEventListener("mouseup", () => { c.style.transform = "translate(-50%,-50%)"; }, true);
  };
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", put); else put();
};
const browser = await chromium.launch({ channel: "chrome", headless: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let mx = W * 0.62, my = H * 0.55;

const log = () => (fs.existsSync(LOG) ? fs.readFileSync(LOG, "utf8") : "");
async function until(re, n = 1, limitS = 1200) {
  const g = new RegExp(re.source, re.flags.includes("g") ? re.flags : re.flags + "g");
  const end = Date.now() + limitS * 1000;
  while (Date.now() < end) {
    const text = log();
    if ((text.match(g) || []).length >= n) return;
    if (/gave up|Traceback/.test(text)) throw new Error(`the demo stopped: ${text.slice(-400)}`);
    await sleep(500);
  }
  throw new Error(`timed out waiting for ${re}`);
}

// One shot: a fresh recording, the page loaded and settled (and `prepare`d: scrolled), then `act` is what's kept.
async function shot(name, url, { settle = 2500, prepare, act }) {
  const tmp = path.join(OUT, `raw-${name}`);
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, recordVideo: { dir: tmp, size: { width: W, height: H } } });
  await ctx.addCookies([{ name: "t", value: process.env.FS_TOKEN || "", domain: "localhost", path: "/" }]);
  await ctx.addInitScript(CURSOR);
  const page = await ctx.newPage();
  const t0 = Date.now();
  const at = () => +((Date.now() - t0) / 1000).toFixed(2);
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await sleep(settle);
  if (prepare) await prepare(page);
  await page.mouse.move(mx, my);
  await sleep(400);
  const start = at();
  await act(page);
  const end = at();
  const video = page.video();
  await ctx.close();
  fs.renameSync(await video.path(), path.join(OUT, `${name}.webm`));
  fs.rmSync(tmp, { recursive: true, force: true });
  marks[name] = { start, end, take };
  fs.writeFileSync(MARKS, JSON.stringify(marks, null, 1));
  console.log(`shot ${name}: ${start}s to ${end}s`);
}
async function glide(page, x, y, steps = 26) { await page.mouse.move(x, y, { steps }); mx = x; my = y; }
async function wander(page, ms, dx = 50, dy = 20) {        // a slow drift, so a held view doesn't look frozen
  const n = Math.max(1, Math.round(ms / 1600));
  for (let i = 0; i < n; i++) { await glide(page, mx + (i % 2 ? -dx : dx), my + (i % 2 ? -dy : dy), 40); await sleep(Math.max(0, ms / n - 650)); }
}
const scrollTo = (sel) => async (page) => {
  await page.evaluate((s) => {
    const el = document.querySelector(s);
    if (el) { el.style.scrollMarginTop = "14px"; el.scrollIntoView({ block: "start", behavior: "instant" }); }
  }, sel);
  await sleep(900);
};
async function press(page, locator) {                       // moves there and clicks, as a person would
  await locator.scrollIntoViewIfNeeded();
  await sleep(400);
  const b = await locator.boundingBox();
  await glide(page, b.x + Math.min(b.width / 2, 110), b.y + b.height / 2, 30);
  await sleep(500);
  await page.mouse.down(); await sleep(110); await page.mouse.up();
}
const btn = (page, text) => page.locator("#actions button[data-ok='1']", { hasText: text }).first();
const CASE = `${APP}/app?incident=INC-501`;
async function waitClimb() {      // a person still reading: checkout's page reaches Hypocenter, its second look lands
  for (let i = 0; i < 75; i++) {
    const inc = await fetch(`${APP}/api/kestrel/incidents/INC-501`).then((r) => r.json()).catch(() => ({}));
    if (inc.symptom === "checkout" && (inc.investigations || []).length >= 2) { console.log("climbed to checkout"); break; }
    await sleep(2000);
  }
  await sleep(5000);
}

try {
  if (take === "take1") {
    await until(/^\[0\]/m);
    await shot("hook", `${APP}/app`, { act: (p) => wander(p, 11000) });
    await until(/label test starts/);
    await shot("fs_rollout", FEATURES, { settle: 3500, act: async (p) => { await glide(p, 430, 350); await wander(p, 9000, 70, 40); } });
    await until(/INC-501 opened/);
    await shot("incident_opens", CASE, { act: (p) => wander(p, 8000) });
    await until(/>>> MANUAL/);
    await waitClimb();
    await shot("verdict", CASE, { act: (p) => wander(p, 8000, 40, 16) });
    await shot("fs_card", CASE, { prepare: scrollTo("#fs-card"), act: (p) => wander(p, 13000, 50, 20) });
    await shot("gate", CASE, { prepare: scrollTo("#gate-sec"), act: (p) => wander(p, 8000, 40, 16) });
    await shot("obvious", CASE, { settle: 3500, prepare: scrollTo("#obvious-card"), act: (p) => wander(p, 9000, 40, 16) });
    await shot("approve", CASE, { prepare: scrollTo("#actions"), act: async (p) => {
      await sleep(2500);
      await press(p, btn(p, "Approve fix"));
      await sleep(9000);
    } });
    await until(/verified:/);
    await shot("served", CASE, { prepare: scrollTo("#fs-card"), act: (p) => wander(p, 11000, 40, 16) });
    await until(/^\[done\]/m);
    await shot("fs_after", FEATURES, { settle: 4000, act: async (p) => { await glide(p, 560, 470); await wander(p, 9000, 60, 20); } });
    await shot("flags_after", `${APP}/flags`, { settle: 3000, act: async (p) => { await sleep(1500); await p.mouse.wheel(0, 320); await sleep(8500); } });
  } else if (take === "flags") {         // the Flags page on its own, after both takes (re-run the drift audit first)
    await shot("flags_final", `${APP}/flags`, { settle: 3500, act: async (p) => {
      await glide(p, 520, 300); await sleep(2000); await p.mouse.wheel(0, 140); await sleep(4000); await glide(p, 760, 330); await sleep(4000);
    } });
  } else {
    await until(/offered beside the fix/);
    await shot("t2_case", CASE, { act: (p) => wander(p, 7000, 40, 16) });
    await shot("t2_offer", CASE, { prepare: scrollTo("#actions"), act: (p) => wander(p, 8000, 40, 16) });
    await until(/>>> MANUAL/, 1);
    await shot("t2_run", CASE, { prepare: scrollTo("#actions"), act: async (p) => {
      await sleep(1500); await press(p, btn(p, "Run the test")); await sleep(9000);
    } });
    await until(/The flag is the cause|cleared, and the split|not enough traffic/);
    await shot("t2_verdict", CASE, { settle: 3000, act: (p) => wander(p, 7000, 40, 16) });
    await shot("t2_result", CASE, { prepare: scrollTo("#actions"), act: (p) => wander(p, 11000, 40, 16) });
    await until(/>>> MANUAL/, 2);
    await shot("t2_approve", CASE, { prepare: scrollTo("#actions"), act: async (p) => {
      await sleep(1500); await press(p, btn(p, "Approve fix")); await sleep(8000);
    } });
    await until(/^\[done\]/m);
    await shot("t2_fs_after", FEATURES, { settle: 4000, act: async (p) => { await glide(p, 560, 410); await wander(p, 7000, 60, 20); } });
  }
} catch (e) {
  console.error("film:", e.message);
  process.exitCode = 1;
} finally {
  await browser.close();
  console.log("film done");
}
