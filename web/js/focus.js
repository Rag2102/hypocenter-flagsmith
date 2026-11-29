// Focus mode (Toggle Wars): one room. The nav shows only the incidents, the board shows the live incidents of the
// tenant linked to Flagsmith (the built-in history folded away), and the start panel tells one story: a flag rollout
// caught from Flagsmith's own numbers. The server turns it on when Flagsmith is linked (HYPOCENTER_FOCUS); a viewer
// can leave it with /app?focus=off and come back with /app?focus=on.
import { $, act, esc, state, tapi } from "./util.js";
import { markMode, modePref } from "./header.js";

// Decide focus from the server's setting and the viewer's choice, then mark the header's room switch.
export function applyFocus() {
  const server = state.health?.focus || null;
  const locked = !!(server && state.health?.public);       // the public live demo is the Flagsmith room only
  const pref = locked ? "on" : modePref();
  state.focus = pref === "off" ? null : server || (pref === "on" ? "flagsmith" : null);
  document.body.classList.toggle("focus", !!state.focus);
  markMode(!!server && !locked, !!state.focus);
  if (state.focus && state.health?.flagsmith?.tenant) state.tenant = state.health.flagsmith.tenant;
  return state.focus;
}

export const isLive = (i) => i.source === "alertmanager";
// A project someone connected with `make connect` (tenant my_...), not the built-in demo.
export const isOwn = () => String(state.tenant || "").startsWith("my_");

function ownStart() {
  const fs = state.health?.flagsmith || {};
  $("#case").innerHTML = `<div class="start fade-in focus-start">
    <h1 class="serif">Your Flagsmith project is connected. When something breaks, Hypocenter says which flag did it, and whether it's safe to turn off.</h1>
    <div id="fs-live" class="fs-live"></div>
    <section class="sec"><div class="label-row"><h3 class="label">What happens next</h3></div>
      <ol class="loop">
        <li><b>A flag changes in Flagsmith.</b> Hypocenter ${fs.changes === "webhook" ? "hears about it from Flagsmith's webhook" : "sees it within 15 s (it reads your flags; no public URL needed)"}.</li>
        <li><b>An alert arrives</b> from Alertmanager or Grafana at <span class="mono">/api/${esc(state.tenant)}/alerts/alertmanager</span>,
          or from any monitoring tool as simple JSON at <span class="mono">/api/${esc(state.tenant)}/alerts</span>. Hypocenter opens an incident,
          names the flag (with Flagsmith's numbers when the flag has an experiment), and proves the fix on a copy of the graph.</li>
        <li><b>You approve.</b> ${fs.read_only ? "Read-only: Hypocenter tells you exactly what to change in Flagsmith, sees you change it, and checks it landed"
          : "Hypocenter turns the flag off in Flagsmith and checks what users are actually served"}. When the alerts clear, the fix is verified.</li>
      </ol></section>
    <section class="sec"><div class="label-row"><h3 class="label">Try it now</h3></div>
      <p class="small">Turn a mapped flag on in Flagsmith, wait 20 s, then send one test alert:
        <span class="mono">docs/try-it.md</span>, step 4. The incident appears on the left by itself.</p></section>
  </div>`;
  return live();
}

export function focusStart() {
  if (isOwn()) return ownStart();
  $("#case").innerHTML = `<div class="start fade-in focus-start">
    <h1 class="serif">Checkout just broke. Two flags changed in the last minute. Which one did it, and is it safe to turn off?</h1>
    <p>Hypocenter is an on-call agent. It reads Flagsmith's own experiment results as evidence, names the flag that hurts
      users, and asks a person before turning it off. Then it checks what Flagsmith really serves.</p>
    <button class="btn" id="fs-tour">Take the guided tour</button>
    <div id="fs-live" class="fs-live"></div>
  </div>`;
  $("#fs-tour").addEventListener("click", () => act.playTour?.());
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
      <span>${!w?.running ? "off" : watching.length ? `watching ${watching.map((x) => `<span class="mono">${esc(x.flag)}</span>`).join(", ")}` : !w.ticks ? "starting: its first look at Flagsmith is in progress" : "no experiment is serving a variant right now"}</span></div>
    ${last ? `<div class="fl-row"><i class="dot hot"></i><b>Last guardrail alert</b> <span class="small">${esc(last.summary)}</span></div>` : ""}
    ${d?.ran ? `<div class="fl-row"><i class="dot ${d.findings.length ? "hot" : "ok"}"></i><b>Drift audit</b>
      <span>${d.findings.length ? `${d.findings.length} flag${d.findings.length > 1 ? "s" : ""} where the configuration and what users get disagree`
        : `all ${d.flags} flags serve what their configuration says (${d.sample} users sampled)`}</span></div>
      ${d.findings.map((f) => `<div class="fl-drift small"><b>${esc(f.headline)}</b><br>${esc(f.causes[0])}.<br><span class="faint">Fix: ${esc(f.fixes[0])}.</span></div>`).join("")}` : ""}
    ${fs.read_only ? `<div class="fl-row"><i class="dot ok"></i><b>Read-only</b> <span>Hypocenter never writes to Flagsmith</span></div>` : ""}
    ${latest ? `<button class="btn solid" id="fs-latest">Open the latest live incident · ${esc(latest.id)}</button>`
      : `<div class="fl-empty"><b>Nothing is broken right now.</b>
          <p class="small">See a whole incident anyway: a real run of <span class="mono">make flagsmith-demo</span>, played back step by step,
            or a guided tour of this room. <span class="mono">make flagsmith-demo</span> starts a live one here.</p>
          <div class="btns"><a class="btn solid" href="/replay">Watch the recorded run</a><button class="btn" id="fs-tour2">Take the guided tour</button></div></div>`}
  </div>`;
  $("#fs-latest")?.addEventListener("click", () => act.openIncident(latest.id));
  $("#fs-tour2")?.addEventListener("click", () => act.playTour?.());
}
