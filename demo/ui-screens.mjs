// The README's screens of the Toggle Wars UI, from the running app, light mode, 1440x900 (and one at phone width).
// Read-only: no reset, no approval, so run it right after `make flagsmith-demo` while its incident is still live.
//   make ui-screens        (Playwright's image, writes docs/img/ui-*.png)
import { chromium } from "playwright-core";

const APP = process.env.APP || "http://localhost:8090";
const OUT = process.argv[2] || "docs/img";
const browser = await chromium.launch();
const desk = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
const p = await desk.newPage();
const shot = (page, name) => page.screenshot({ path: `${OUT}/${name}.png` });

// the Flagsmith room on the run's live incident, or the room as it opens when nothing is live
const board = await (await fetch(`${APP}/api/kestrel/board`)).json();
const live = board.filter((i) => i.source === "alertmanager").sort((a, b) => b.started - a.started)[0];
await p.goto(`${APP}/app?focus=on${live ? `&incident=${live.id}` : ""}`);
await p.waitForTimeout(live ? 5500 : 3000);
await shot(p, "ui-room");

// the guided tour, a few steps in: the spotlight on the case file
await p.goto(`${APP}/app?focus=on`); await p.waitForTimeout(2500);
await p.click("#tour-btn"); await p.waitForSelector(".tr-card");
for (let k = 0; k < (live ? 4 : 5); k++) { await p.keyboard.press("ArrowRight"); await p.waitForTimeout(1600); }
await p.click("#tr-play").catch(() => {});        // pause, so the card holds still
await p.waitForTimeout(800);
await shot(p, "ui-tour");
await p.keyboard.press("Escape");

await p.goto(`${APP}/flags`); await p.waitForTimeout(6000); await shot(p, "ui-flags");

await p.goto(`${APP}/replay`); await p.waitForTimeout(1500);
await p.evaluate(() => document.querySelectorAll("#tl li")[6]?.querySelector("button").click());
await p.waitForTimeout(1200); await shot(p, "ui-replay");

const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
const m = await phone.newPage();
await m.goto(`${APP}/replay`); await m.waitForTimeout(1500);
await m.evaluate(() => document.querySelectorAll("#tl li")[6]?.querySelector("button").click());
await m.waitForTimeout(1000); await shot(m, "ui-phone-replay");

await browser.close();
console.log(`wrote 5 screens to ${OUT}`);
