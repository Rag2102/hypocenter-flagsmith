// Browser smoke test: every page opens with the shared header and no script errors, the guided tour steps and
// stops, Replay steps, and Flags shows its cards. Run by `make smoke` inside Playwright's own image, against the
// running app; read-only (it never approves, resets or writes anything).
//   APP=http://app:8090 node scripts/smoke.mjs
import { chromium } from "playwright-core";

const APP = process.env.APP || "http://localhost:8090";
const results = [];
const ok = (name, pass, detail = "") => { results.push(pass); console.log(`${pass ? "PASS" : "FAIL"}  ${name}${detail ? `: ${detail}` : ""}`); };
// noise that isn't ours: a font or CDN that didn't load in the container, a page change aborting a cross-fade
const BENIGN = /Failed to load resource|Transition was aborted|net::ERR_|fonts\.g/;

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });

async function open(path, wait = 2500) {
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(`uncaught: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error" && !BENIGN.test(m.text())) errors.push(m.text()); });
  page.on("response", (r) => { if (r.url().includes("/api/") && r.status() >= 500) errors.push(`HTTP ${r.status()} ${new URL(r.url()).pathname}`); });
  await page.goto(APP + path, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(wait);
  return { page, errors };
}

for (const path of ["/app?focus=on", "/app?focus=off", "/flags", "/replay", "/results", "/explore", "/hypocenter"]) {
  const { page, errors } = await open(path);
  const nav = await page.$$eval(".sh-nav a", (as) => as.map((a) => a.textContent.trim()));
  ok(`${path} opens`, nav.join(",") === "Incidents,Flags,Replay,Results" && !errors.length,
    errors.length ? errors.slice(0, 3).join(" | ") : `nav ${nav.join(" · ")}`);
  await page.close();
}

{ // the guided tour: starts, steps with the arrow key, stops with Esc
  const { page, errors } = await open("/app?focus=off");
  await page.click("#tour-btn");
  await page.waitForSelector(".tr-card", { timeout: 5000 });
  await page.keyboard.press("ArrowRight");
  await page.waitForTimeout(1500);
  const n = await page.textContent("#tr-n");
  const focused = await page.evaluate(() => !!document.activeElement?.closest(".tr-card"));
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  const gone = !(await page.$(".tr"));
  ok("guided tour", n.startsWith("2 of") && focused && gone && !errors.length, `${n}; focus in card: ${focused}; stops: ${gone}${errors.length ? `; ${errors[0]}` : ""}`);
  await page.close();
}

{ // Replay: the recorded run loads and steps
  const { page, errors } = await open("/replay");
  const steps = await page.$$eval("#tl li", (l) => l.length);
  await page.click("#next");
  const count = await page.textContent("#rp-count");
  ok("replay", steps > 5 && count.startsWith("2 /") && !errors.length, `${steps} steps, at ${count}${errors.length ? `; ${errors[0]}` : ""}`);
  await page.close();
}

{ // Flags: a card per flag
  const { page, errors } = await open("/flags", 6000);
  const cards = await page.$$eval(".fl-card", (c) => c.length);
  ok("flags", cards > 0 && !errors.length, `${cards} flag cards${errors.length ? `; ${errors[0]}` : ""}`);
  await page.close();
}

await browser.close();
const failed = results.filter((r) => !r).length;
console.log(`\n${results.length - failed} of ${results.length} browser checks passed`);
process.exit(failed ? 1 : 0);
