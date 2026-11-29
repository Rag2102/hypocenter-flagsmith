// The video's cards and terminal panels: the title, the end card, and the demo's own log lines (the terminal isn't in
// the browser recording), typed out line by line with the run's real clock. One short recording each.
//   node demo/film-panels.mjs <take1.log> <take2.log> <out-dir>
import { chromium } from "playwright-core";
import fs from "node:fs";
import path from "node:path";

const [LOG1, LOG2, OUT] = process.argv.slice(2);
const W = 1440, H = 810;
fs.mkdirSync(OUT, { recursive: true });
const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
const lines = (f) => fs.readFileSync(f, "utf8").split("\n").map((l) => l.replace(/\s+$/, ""));
const L1 = lines(LOG1), L2 = lines(LOG2);
const first = (L, re) => L.find((l) => re.test(l));
const all = (L, re) => L.filter((l) => re.test(l));
const cut = (s, n = 118) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

const BASE = `<!doctype html><meta charset="utf-8"><style>
  html,body{margin:0;height:100%;}
  body{font-family:-apple-system,"SF Pro Text","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
  .card{height:100%;display:grid;place-content:center;background:#faf9f6;color:#111;padding:0 120px;box-sizing:border-box}
  .brand{display:flex;align-items:center;gap:16px;font-weight:700;font-size:30px;letter-spacing:-.01em;color:#111}
  .brand i{width:14px;height:14px;border-radius:50%;background:#e8590c;display:inline-block}
  h1{font-size:60px;line-height:1.08;letter-spacing:-.03em;margin:26px 0 22px;max-width:1100px;font-weight:750}
  h1 span{color:#8a8a8a}
  .meta{font-size:22px;color:#555}
  .pill{display:inline-block;border:1px solid #e8590c;color:#c2410c;border-radius:999px;padding:6px 16px;font-size:18px;margin-top:30px}
  pre.cmd{font:500 19px/1.5 Menlo,"SF Mono",monospace;background:#111;color:#f1f1f1;border-radius:12px;padding:22px 26px;margin:22px 0;white-space:pre-wrap;max-width:1150px}
  .row{font-size:22px;margin:8px 0;color:#333} .row b{color:#111}
  .fade{opacity:0;transform:translateY(8px);animation:in .7s ease forwards}
  @keyframes in{to{opacity:1;transform:none}}
  .term{height:100%;background:#0b0e13;display:grid;place-items:center}
  .win{width:1280px;border-radius:14px;background:#11161e;box-shadow:0 30px 80px rgba(0,0,0,.5);overflow:hidden;border:1px solid #1f2733}
  .bar{height:44px;display:flex;align-items:center;gap:9px;padding:0 18px;background:#161c26;border-bottom:1px solid #1f2733}
  .bar i{width:13px;height:13px;border-radius:50%;display:inline-block}
  .bar span{margin-left:14px;color:#8b98a9;font:500 16px Menlo,monospace}
  .body{padding:26px 30px 30px;font:400 19px/1.62 Menlo,"SF Mono",monospace;color:#d6dde6;min-height:470px}
  .ln{opacity:0;white-space:pre-wrap;word-break:break-word}
  .ln.on{opacity:1;transition:opacity .25s}
  .k{color:#ffb86b} .g{color:#7ee787} .r{color:#ff7b72} .d{color:#7d8896} .w{color:#fff;font-weight:600}
</style>`;

function terminal(title, rows, gapMs = 850) {
  const body = rows.map((r) => `<div class="ln">${r}</div>`).join("");
  return `${BASE}<div class="term"><div class="win"><div class="bar"><i style="background:#ff5f57"></i><i style="background:#febc2e"></i>
    <i style="background:#28c840"></i><span>${esc(title)}</span></div><div class="body">${body}</div></div></div>
    <script>document.querySelectorAll('.ln').forEach((l,i)=>setTimeout(()=>l.classList.add('on'),400+i*${gapMs}))</script>`;
}
// A log line, coloured: the step and clock dim, the rest by what it says.
function row(l, cls = "") {
  if (!l) return "";
  const m = l.match(/^\[(\w+)\]\s+(\d+s)\s+(.*)$/);
  if (m) return `<span class="k">[${esc(m[1])}]</span> <span class="d">${esc(m[2].padStart(5))}</span>  <span class="${cls || "w"}">${esc(cut(m[3], 100))}</span>`;
  return `<span class="${cls}">${esc(cut(l.trim()))}</span>`;
}
const rates = (L) => {          // three error-rate readings as they climb
  const rs = all(L, /error rates \{/).map((l) => ({ l, v: Math.max(...[...l.matchAll(/: (0\.\d+)/g)].map((x) => +x[1]), 0) }));
  const up = [rs.find((r) => r.v > 0.01), rs.find((r) => r.v > 0.08), rs.find((r) => r.v > 0.15)].filter(Boolean);
  return up.map((r) => row(r.l.trim().replace(/, (monitoring firing|watchdog raised).*$/, ""), "d"));
};

const panels = {
  title: [`${BASE}<div class="card"><div class="brand fade"><i></i>Hypocenter</div>
    <h1 class="fade" style="animation-delay:.25s">Every percentage rollout is a randomised experiment you're already running. <span>Hypocenter uses it as proof.</span></h1>
    <div class="meta fade" style="animation-delay:.6s">An on-call agent for Flagsmith · names the flag that broke production, proves it, fixes it after a person approves</div>
    <div><span class="pill fade" style="animation-delay:.9s">Toggle Wars · Track 02: AI Agents and Feature Flags</span></div></div>`, 5500],
  term_rollout: [terminal("make flagsmith-demo MANUAL=1   · live, on self-hosted Flagsmith", [
    row(first(L1, /^\[1\].*new_payment_flow v2 goes to 20%/)),
    row(first(L1, /^\[1\].*label test starts/)),
    row(first(L1, /^\[2\]/), "d"),
    ...rates(L1),
    row(first(L1, /INC-501 opened/), "r"),
  ]), 9000],
  term_done: [terminal("make flagsmith-demo MANUAL=1   · after the approval", [
    row(first(L1, /served now/), "g"),
    row(first(L1, /verified:/), "g"),
    row(first(L1, /what it cost:/), "w"),
    row(first(L1, /now remembers in Flagsmith:/), "d"),
  ], 1000), 8000],
  term_t2: [terminal("make flagsmith-diagnostic MANUAL=1   · a plain on/off flag, no experiment", [
    row(first(L2, /^\[1\]/)),
    row(first(L2, /INC-501: checkout/), "r"),
    row(first(L2, /offered beside the fix:/), "k"),
    row(first(L2, /served \{'on'/), "d"),
    row(first(L2, /went from .* to .*requests/), "w"),
    row(first(L2, /^\[done\]/), "g"),
  ], 1000), 9000],
  end: [`${BASE}<div class="card"><div class="brand fade"><i></i>Hypocenter</div>
    <h1 class="fade" style="animation-delay:.2s;font-size:46px">Run it with one command. <span>Watch a recorded run with nothing to install.</span></h1>
    <pre class="cmd fade" style="animation-delay:.5s">curl -O https://raw.githubusercontent.com/Rag2102/hypocenter-flagsmith/main/docker-compose.quickstart.yml
docker compose -f docker-compose.quickstart.yml up -d      # http://localhost:8090</pre>
    <div class="row fade" style="animation-delay:.8s"><b>In your browser:</b> rag2102.github.io/hypocenter-flagsmith/replay</div>
    <div class="row fade" style="animation-delay:1s"><b>Code:</b> github.com/Rag2102/hypocenter-flagsmith · works on Flagsmith cloud and self-hosted</div>
    <div><span class="pill fade" style="animation-delay:1.2s">Toggle Wars · Track 02: AI Agents and Feature Flags</span></div></div>`, 9000],
};

const browser = await chromium.launch({ channel: "chrome", headless: true });
const only = process.env.ONLY ? process.env.ONLY.split(",") : Object.keys(panels);
for (const name of only) {
  const [html, ms] = panels[name];
  const dir = path.join(OUT, `raw-${name}`);
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, recordVideo: { dir, size: { width: W, height: H } } });
  const page = await ctx.newPage();
  const file = path.join(OUT, `${name}.html`);          // loaded as a page: setContent's frames come out short
  fs.writeFileSync(file, html);
  await page.goto(`file://${path.resolve(file)}`);
  await page.waitForTimeout(ms);
  const v = page.video();
  await ctx.close();
  fs.renameSync(await v.path(), path.join(OUT, `${name}.webm`));
  fs.rmSync(dir, { recursive: true, force: true });
  console.log("panel", name, ms / 1000, "s");
}
await browser.close();
