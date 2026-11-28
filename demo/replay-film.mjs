// Films the Replay page's clean view (the recorded make flagsmith-demo run) for the README: a short clip for the GIF
// (the decoy cleared by Flagsmith's numbers, then the fix and its checks) and the whole run as a silent video.
// Read-only. `make replay-film` runs it in Playwright's image, then ffmpeg makes docs/img/replay.gif and
// docs/video/replay-run.mp4.
import { chromium } from "playwright-core";

const APP = process.env.APP || "http://localhost:8090";
const OUT = process.argv[2] || "/out";
const browser = await chromium.launch();

async function film(name, size, run) {
  const ctx = await browser.newContext({ viewport: size, recordVideo: { dir: `${OUT}/raw-${name}`, size } });
  const p = await ctx.newPage();
  await p.goto(`${APP}/replay`);
  await p.waitForSelector("#tl li");
  await p.keyboard.press("c");                      // clean view: no header, no controls
  await p.waitForTimeout(600);
  const t0 = Date.now();
  await run(p);
  const video = p.video();
  await ctx.close();
  await video.saveAs(`${OUT}/${name}.webm`);
  console.log(`${name}: ${Math.round((Date.now() - t0) / 1000)} s`);
}

// the GIF: the steps that tell the story, each held long enough to read its headline
const titles = await (async () => {
  const c = await browser.newContext(); const p = await c.newPage();
  await p.goto(`${APP}/replay`); await p.waitForSelector("#tl li");
  const t = await p.$$eval("#tl li", (l) => l.map((li) => li.querySelector(".h").textContent));
  await c.close(); return t;
})();
const want = [/rolls out/, /starts, \d+ s later/, /checkout alerts/, /timing alone/, /settle it/, /checks pass/, /approves/, /users served/, /Every alert clears/, /rollout to fix/];
const steps = want.map((re) => titles.findIndex((t) => re.test(t))).filter((k) => k >= 0);
await film("gif", { width: 1280, height: 760 }, async (p) => {
  for (const k of steps) {
    await p.evaluate((n) => document.querySelectorAll("#tl li")[n].querySelector("button").click(), k);
    await p.waitForTimeout(k === steps[4] ? 3600 : 2700);
  }
});

// the video: the whole run at its own pace, as the Play button plays it
await film("full", { width: 1440, height: 900 }, async (p) => {
  await p.keyboard.press("c");                      // the controls back for a moment, to press Play
  await p.click("#play");
  await p.keyboard.press("c");
  await p.waitForFunction(() => /again/i.test(document.querySelector("#play").textContent), null, { timeout: 240000, polling: 500 });
  await p.waitForTimeout(2500);
});

await browser.close();
console.log("steps in the GIF:", steps.map((k) => titles[k]).join(" | "));
