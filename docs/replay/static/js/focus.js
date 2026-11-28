// Focus mode (Toggle Wars): one room. The nav shows only the incidents, the board shows the live incidents of the
// tenant linked to Flagsmith (the built-in history folded away), and the start panel tells one story: a flag rollout
// caught from Flagsmith's own numbers. The server turns it on when Flagsmith is linked (HYPOCENTER_FOCUS); a viewer
// can leave it with /app?focus=off and come back with /app?focus=on.
import { $, act, esc, state, tapi } from "./util.js";

const KEY = "faultline.focus";

// Decide focus from the server's setting and the viewer's choice, then dress the header for it.
export function applyFocus() {
  const q = new URLSearchParams(location.search).get("focus");
  if (q === "on" || q === "off") { try { localStorage.setItem(KEY, q); } catch {} }
  let pref = q;
  if (!pref) { try { pref = localStorage.getItem(KEY); } catch {} }
  const server = state.health?.focus || null;
  state.focus = pref === "off" ? null : server || (pref === "on" ? "flagsmith" : null);
  document.body.classList.toggle("focus", !!state.focus);
  const nav = $(".sitenav");
  if (state.focus) {
    $(".brand").insertAdjacentHTML("beforeend", `<span class="focus-tag mono">× Flagsmith</span>`);
    nav.insertAdjacentHTML("beforeend", `<a href="./index.html?focus=off" class="focus-out" title="Replays, the benchmark on real outages, the company graph, on-call">Everything else</a>`);
    if (state.health?.flagsmith?.tenant) state.tenant = state.health.flagsmith.tenant;
  } else if (server) {
    nav.insertAdjacentHTML("afterbegin", `<a href="./index.html?focus=on" class="focus-in">Flagsmith view</a>`);
  }
  return state.focus;
}

export const isLive = (i) => i.source === "alertmanager";
// A project someone connected with `make connect` (tenant my_...), not the built-in demo.
export const isOwn = () => String(state.tenant || "").startsWith("my_");

function ownStart() {
  const fs = state.health?.flagsmith || {};
  $("#case").innerHTML = `<div class="start fade-in focus-start">
    <span class="label">Hypocenter × your Flagsmith</span>
    <h1 class="serif">Your Flagsmith project is connected. When something breaks, Hypocenter says which flag did it, and whether it's safe to turn off.</h1>
    <div id="fs-live" class="fs-live"></div>
    <section class="sec"><div class="label-row"><h3 class="label">What happens next</h3></div>
      <ol class="loop">
        <li><b>A flag changes in Flagsmith.</b> Hypocenter ${fs.changes === "webhook" ? "hears about it from Flagsmith's webhook" : "sees it within 15 s (it reads your flags; no public URL needed)"}.</li>
        <li><b>An alert arrives</b> from Alertmanager, at <span class="mono">/api/${esc(state.tenant)}/alerts/alertmanager</span>. Hypocenter opens an incident,
          names the flag (with Flagsmith's numbers when the flag has an experiment), and proves the fix on a copy of the graph.</li>
        <li><b>You approve.</b> ${fs.read_only ? "Read-only: Hypocenter tells you exactly what to change in Flagsmith, sees you change it, and checks it landed"
          : "Hypocenter turns the flag off in Flagsmith and checks what users are actually served"}. When the alerts clear, the fix is verified.</li>
      </ol></section>
    <section class="sec"><div class="label-row"><h3 class="label">Try it now</h3></div>
      <p class="small">Turn a mapped flag on in Flagsmith, wait 20 s, then send one test alert:
        <span class="mono">docs/try-it.md</span>, step 4. The incident appears on the left by itself.</p></section>
    <p class="small faint">The built-in demo and the rest of Hypocenter are under <a class="link" href="./index.html?focus=off">Everything else</a>.</p>
  </div>`;
  return live();
}

export function focusStart() {
  if (isOwn()) return ownStart();
  $("#case").innerHTML = `<div class="start fade-in focus-start">
    <span class="label">Hypocenter × Flagsmith</span>
    <h1 class="serif">Checkout just broke. Two flags changed in the last minute. Which one did it, and is it safe to turn off?</h1>
    <p>Hypocenter is an on-call agent. It reads Flagsmith's own experiment results as evidence, names the flag that hurts
      users, and asks a person before turning it off. Then it checks what Flagsmith really serves.</p>
    <div id="fs-live" class="fs-live"></div>
    <section class="sec"><div class="label-row"><h3 class="label">The story in three beats</h3></div>
      <ol class="loop">
        <li><b>Roll out from a prompt.</b> Ask Claude Code to ship a flag to 5% of users. <span class="mono">guarded_rollout</span>
          checks the service first, then starts a Flagsmith experiment with an error metric that must not go up.</li>
        <li><b>Caught at 5%, before anyone pages.</b> Too small for monitoring to notice. The watchdog reads Flagsmith's
          verdict on that metric and raises the alert itself.</li>
        <li><b>Two flags, one guilty.</b> Timing can't tell them apart; each flag's experiment can. The fix turns off only
          the guilty variant, and Hypocenter checks what users are served afterwards.</li>
      </ol></section>
    <section class="sec"><div class="label-row"><h3 class="label">Run it</h3></div>
      <pre class="run mono">make flagsmith-demo     # two flags, one guilty
make flagsmith-canary   # a 5% canary, caught from Flagsmith's numbers</pre>
      <p class="small faint">Docker only: self-hosted Flagsmith, a small real shop with a real bug behind a flag, Prometheus
        and Alertmanager. New incidents appear on the left by themselves.</p></section>
    <p class="small faint">The rest of Hypocenter (replays, the benchmark on real outages, the company graph) is under
      <a class="link" href="./index.html?focus=off">Everything else</a>.</p>
  </div>`;
  return live();
}

// The live strip: is Flagsmith linked, what the watchdog is watching, its last alert, the latest live incident.
export async function live() {
  const el = $("#fs-live");
  if (!el) return;
  const fs = state.health?.flagsmith || {};
  if (!fs.linked || fs.tenant !== state.tenant) {
    el.innerHTML = `<div class="fl-status"><div class="fl-row"><i class="dot"></i><b>Flagsmith isn't linked yet.</b></div>
      <p class="small faint"><span class="mono">make flagsmith-up</span> starts a self-hosted Flagsmith and links it;
      <span class="mono">make flagsmith-demo</span> runs the whole story.</p></div>`;
    return;
  }
  let w = null, d = null;
  try { [w, d] = await Promise.all([tapi("/flagsmith/watchdog"), tapi("/flagsmith/drift")]); } catch {}
  if (!$("#fs-live")) return;       // a case opened meanwhile
  const latest = state.board.filter(isLive).sort((a, b) => b.started - a.started)[0];
  const last = w?.raised?.at(-1);
  const watching = w?.watching || [];
  el.innerHTML = `<div class="fl-status">
    <div class="fl-row"><i class="dot ok"></i><b>Flagsmith linked</b>${fs.dashboard ? ` <a class="link" href="${esc(fs.dashboard)}" target="_blank" rel="noopener">open Flagsmith ↗</a>` : ""}</div>
    <div class="fl-row"><i class="dot ${w?.running && watching.length ? "on" : ""}"></i><b>Watchdog</b>
      <span>${!w?.running ? "off" : watching.length ? `watching ${watching.map((x) => `<span class="mono">${esc(x.flag)}</span>`).join(", ")}` : "no experiment is serving a variant right now"}</span></div>
    ${last ? `<div class="fl-row"><i class="dot hot"></i><b>Last guardrail alert</b> <span class="small">${esc(last.summary)}</span></div>` : ""}
    ${d?.ran ? `<div class="fl-row"><i class="dot ${d.findings.length ? "hot" : "ok"}"></i><b>Drift audit</b>
      <span>${d.findings.length ? `${d.findings.length} flag${d.findings.length > 1 ? "s" : ""} where the configuration and what users get disagree`
        : `all ${d.flags} flags serve what their configuration says (${d.sample} users sampled)`}</span></div>
      ${d.findings.map((f) => `<div class="fl-drift small"><b>${esc(f.headline)}</b><br>${esc(f.causes[0])}.<br><span class="faint">Fix: ${esc(f.fixes[0])}.</span></div>`).join("")}` : ""}
    ${fs.read_only ? `<div class="fl-row"><i class="dot ok"></i><b>Read-only</b> <span>Hypocenter never writes to Flagsmith</span></div>` : ""}
    ${latest ? `<button class="btn solid" id="fs-latest">Open the latest live incident · ${esc(latest.id)}</button>`
      : `<p class="small faint">No live incident yet.</p>`}
  </div>`;
  $("#fs-latest")?.addEventListener("click", () => act.openIncident(latest.id));
}
