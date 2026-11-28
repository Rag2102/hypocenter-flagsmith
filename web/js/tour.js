// The guided demo: a spotlight tour of the live app. Each step dims the page, rings the part it talks about with a
// pointer, and explains it in a card beside it. It plays by itself (pause any time) or step by step with the buttons
// or the arrow keys; Esc stops. It never resets the graphs: it works on whatever state the app is in.
//   /app?demo=1 starts it on load.
// Two stories: the Flagsmith room (focus mode) and the full demo on Kestrel Pay (Everything else).
import { $, act, esc, sleep, state } from "./util.js";
import { run as ask } from "./ask.js";
import { isLive } from "./focus.js";

let tour = null;          // the running tour: { steps, i, playing, timer, ... }

const words = (s) => String(s).split(/\s+/).length;
const readMs = (s) => Math.min(14000, Math.max(5500, words(s) * 290));

// wait for an element (and, optionally, for it to have content), up to ms
async function waitFor(sel, { ms = 4000, filled = false } = {}) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const el = document.querySelector(sel);
    if (el && el.getClientRects().length && (!filled || el.textContent.trim())) return el;
    await sleep(80);
  }
  return null;
}

async function open(id) {
  if (state.selected !== id || !$("#case .cf .vstamp, #case .cf .verdict-word")) await act.openIncident(id);
  await waitFor("#case .verdict-word", { ms: 6000 });
}

async function onKestrel() {
  if (state.tenant !== "kestrel") { await act.switchTenant("kestrel"); }
}

/* ---------------------------------------------------------------- the stories */

function kestrelStory() {
  let agents = null;      // the agents' run, started on one step and awaited on the next
  return [
    { title: "Hypocenter in two minutes",
      text: "An on-call agent whose reasoning lives in a FalkorDB graph. This tour follows one incident from the first alert to an approved fix, then shows what else the room can do. It plays by itself; use the buttons or the arrow keys to go at your own pace.",
      before: async () => { await onKestrel(); } },
    { target: "#tab-board", title: "The risk board",
      text: "Every incident at Kestrel Pay, a synthetic payments company with 24 services. Open ones come first, worst first, each with the suspect the judge leads with right now, so you can see what's wrong before opening anything.",
      before: async () => { await onKestrel(); act.setTab("board"); } },
    { target: "#incident-list button[data-id='INC-301']", title: "Checkout is slow",
      text: "INC-301: checkout p99 at 8 s with 12% errors. Opening it…",
      ms: 3200, before: async () => { await onKestrel(); } },
    { target: ".canvas", title: "From the symptom to the cause", place: "inside",
      text: "The call graph for this case. Checkout is the symptom (outlined). The red line is the failure path the alerts climbed, in time order, down to payments-db, where a change landed. Dashed amber is the blast radius: everyone the failure reaches.",
      before: () => open("INC-301") },
    { target: "#case .vstamp", title: "The verdict comes first",
      text: "C-5101 cut payments-db's connection pool from 400 to 60. The case file opens with the answer: the judge reads the graph directly, so it's on screen at once and no model is needed to reach it.",
      before: () => open("INC-301") },
    { target: "#gate-sec", title: "Nine checks before \"proven\"",
      text: "The leader has to pass named checks: it's on a call path to the symptom, it happened first, the alerts climb the path in order, it explains every alert, no rival survives. Each check carries the Cypher query that decided it.",
      before: () => open("INC-301") },
    { target: "#case .go-row", title: "Four agents, handing off through the graph",
      text: "Triage, investigator, skeptic and responder re-derive the verdict step by step. They talk only through Episode nodes in the graph, and every step shows its query and how long FalkorDB took.",
      ms: 9000,
      before: async () => {
        await open("INC-301");
        if (!agents) agents = act.runAgents({ id: "INC-301" }).catch(() => {});
      } },
    { target: "#actions .action", title: "Proved before anyone approves",
      text: "The responder proposes the fix: revert the pool limit. It was already tried on a copy of the graph (GRAPH.COPY): which alerts it clears and which it leaves. Nothing changes until a person approves; then Hypocenter checks the alerts really cleared.",
      cta: () => document.querySelector("#actions button[data-a][data-ok='1']") && { label: "Approve the fix", run: () => document.querySelector("#actions button[data-a][data-ok='1']")?.click() },
      before: async () => { await open("INC-301"); if (agents) await agents; await waitFor("#actions .action, #actions .sec", { ms: 4000 }); } },
    { target: ".canvas", title: "Seven services alerting, three problems", place: "inside",
      text: "INC-302: mobile logins failing. Weakly connected components split the alerting services into separate groups. The auth deploy D-5201 explains its own group; the others get their own causes instead of being blamed on it.",
      before: () => open("INC-302") },
    { target: "#case .vstamp", title: "Nothing changed",
      text: "INC-303: search is degraded, and no change explains it. catalog-es went red first, so Hypocenter says infrastructure and pages its owner, instead of blaming whatever deployed last.",
      before: () => open("INC-303") },
    { target: "#answer", title: "Ask the graph",
      text: "Questions are graph traversals too: what breaks if ledger-db goes down, who owns it, why a change was made (from the team's chat). Follow-ups remember what \"it\" refers to.",
      before: async () => { await ask("what breaks if ledger-db goes down?"); await waitFor("#answer", { ms: 4000 }); } },
    { target: ".sh-nav", title: "Around the room",
      text: "Flags lists every flag in Flagsmith with its experiment's verdict, Feature Health, the incidents it caused, and whether its next rollout should ship or hold. Replay plays back a real recorded run of the Flagsmith demo, ready to screen-record. Results has all 360 real RCAEval failures against the published baselines.",
      before: async () => { act.dismissAnswer?.(); } },
    { target: "#sh-mode", title: "The Flagsmith view", optional: true,
      text: "Switch here for the Toggle Wars story: live incidents on a real shop, where a flag is blamed only when Flagsmith's own experiment shows its users fail more." },
  ];
}

function focusStory() {
  const live = state.board.filter(isLive).filter((i) => i.status !== "resolved").sort((a, b) => b.started - a.started)[0]
    || state.board.filter(isLive).sort((a, b) => b.started - a.started)[0];
  const id = live?.id || "INC-301";
  const steps = [
    { title: "The Flagsmith room",
      text: "Checkout just broke and two flags changed in the last minute. Which one did it, and is it safe to turn off? This tour shows where Hypocenter puts each part of that answer." },
    { target: "#tab-board", title: "Live incidents",
      text: "Incidents open here by themselves: from Alertmanager paging on the shop's real errors, or from the guardrail watchdog reading Flagsmith's experiments, often before monitoring notices. Kestrel's built-in history is folded underneath.",
      before: async () => { act.setTab("board"); } },
    { target: "#fs-live", title: "Flagsmith, watched", optional: true,
      text: "Linked to Flagsmith. The watchdog reads every running experiment's guardrail metric; the drift audit compares each flag's configuration with what 100 sampled users are actually served, and flags where the two disagree.",
      before: async () => { if (state.selected) act.goHome?.(); await waitFor("#fs-live", { ms: 3000, filled: true }); } },
  ];
  if (!live) steps.push({ title: "No live incident yet",
    text: "make flagsmith-demo rolls out a buggy payment flow next to a harmless label test and lets the shop fail. Until then, here's the case file anatomy on a built-in incident." });
  steps.push(
    { target: ".canvas", title: "From the flag to what broke", place: "inside",
      text: live ? "The call graph for this incident: the symptom outlined, the failure path in red down to the service whose flag changed. A suspect needs a path; no path, no blame."
        : "The symptom outlined, the failure path in red down to where the change landed. A suspect needs a call path to the symptom: no path, no blame.",
      before: () => open(id) },
    { target: "#case .vstamp", title: "One stamp",
      text: "The verdict in one line. For a flag it says FLAG GUILTY only when Flagsmith's randomised experiment shows the flag's users fail more; on timing alone it says so and stays cautious.",
      before: () => open(id) },
    { target: "#fs-card", title: "Flagsmith's own numbers", optional: true,
      text: "Every flag that changed in the window, with its experiment as two bars: users who got the variant against those who didn't. The guilty one fails far more; a decoy that merely changed last is cleared by its own experiment.",
      before: async () => { await open(id); await waitFor("#fs-card", { ms: 3000, filled: true }); } },
    { target: "#gate-sec", title: "Nine checks, and G9 is Flagsmith's",
      text: "G1 to G8 are the graph's: on a call path, there first, the alerts climb in order, nothing unexplained. G9 is the flag's own experiment. All must pass before the verdict is called proven.",
      before: () => open(id) },
    { target: "#actions .action, #actions .sec", title: "A person approves, then it's checked twice",
      text: "The fix turns off only the guilty variant. After approval Hypocenter asks Flagsmith what 200 users are actually served, reads the flag through Flagsmith's MCP server, and calls it fixed only when the alerts clear too.",
      before: async () => { await open(id); await waitFor("#actions .sec, #actions .action", { ms: 3000 }); } },
    { target: "#sh-mode", title: "Everything else", optional: true,
      text: "The rest of Hypocenter: five companies, the full guided demo on Kestrel Pay, real RCAEval failures, and your own uploads." },
  );
  return steps;
}

/* ---------------------------------------------------------------- the overlay */

function build() {
  const root = document.createElement("div");
  root.className = "tr";
  root.innerHTML = `
    <div class="tr-dim"></div>
    <div class="tr-ring" aria-hidden="true"><span class="tr-beacon"></span></div>
    <div class="tr-card" role="dialog" aria-modal="false" aria-labelledby="tr-title" aria-describedby="tr-text">
      <i class="tr-arrow" aria-hidden="true"></i>
      <div class="tr-top"><span class="tr-n" id="tr-n"></span><button class="tr-x" id="tr-x" aria-label="Stop the tour">×</button></div>
      <h3 id="tr-title"></h3>
      <p id="tr-text"></p>
      <div class="tr-cta" id="tr-cta" hidden></div>
      <div class="tr-bar"><i id="tr-bar"></i></div>
      <div class="tr-btns">
        <button class="tr-b" id="tr-back">Back</button>
        <button class="tr-b" id="tr-play" aria-label="Pause"></button>
        <span class="tr-sp"></span>
        <button class="tr-b solid" id="tr-next">Next</button>
      </div>
    </div>`;
  document.body.append(root);
  $("#tr-x").onclick = () => end();
  $("#tr-back").onclick = () => go(tour.i - 1);
  $("#tr-next").onclick = () => (tour.i >= tour.steps.length - 1 ? end() : go(tour.i + 1));
  $("#tr-play").onclick = () => setPlaying(!tour.playing);
  return root;
}

function setPlaying(on) {
  tour.playing = on;
  const b = $("#tr-play");
  b.textContent = on ? "❚❚ Pause" : "▶ Play";
  b.setAttribute("aria-label", on ? "Pause" : "Play");
  schedule();
}

// auto-advance: the bar fills over the step's reading time
function schedule() {
  clearTimeout(tour.timer);
  const bar = $("#tr-bar");
  bar.style.transition = "none";
  bar.style.width = "0";
  if (!tour.playing || tour.busy) return;
  const ms = tour.ms;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    bar.style.transition = `width ${ms}ms linear`;
    bar.style.width = "100%";
  }));
  tour.timer = setTimeout(() => (tour.i >= tour.steps.length - 1 ? setPlaying(false) : go(tour.i + 1)), ms);
}

async function go(i) {
  if (!tour || i < 0 || i >= tour.steps.length) return;
  const token = ++tour.token;
  clearTimeout(tour.timer);
  tour.i = i;
  const s = tour.steps[i];
  tour.busy = true;
  tour.target = null;
  tour.sel = null;
  paint(s, i, true);
  try { await s.before?.(); } catch { /* a step that can't set up still explains */ }
  if (!tour || token !== tour.token) return;
  let el = null;
  if (s.target) {
    el = await waitFor(s.target, { ms: 2500 });
    if (!tour || token !== tour.token) return;
    if (!el && s.optional) { tour.busy = false; return go(i + (tour.back ? -1 : 1)); }
    el?.scrollIntoView({ block: s.place === "inside" ? "nearest" : "center", behavior: "smooth" });
  }
  tour.target = el;
  tour.sel = s.target || null;
  tour.busy = false;
  tour.ms = s.ms || readMs(s.text);
  paint(s, i, false);
  // keyboard and screen-reader users land in the card: entering the dialog reads its title and text
  const cta = $("#tr-cta button");
  (cta && !$("#tr-cta").hidden ? cta : $("#tr-next")).focus({ preventScroll: true });
  schedule();
}

function paint(s, i, busy) {
  const n = tour.steps.length;
  $("#tr-n").textContent = `${i + 1} of ${n}`;
  $("#tr-title").textContent = s.title;
  $("#tr-text").textContent = s.text;
  tour.root.classList.toggle("busy", busy);
  $("#tr-back").disabled = i === 0;
  $("#tr-next").textContent = i === n - 1 ? "Finish" : "Next";
  const cta = !busy && s.cta?.();
  const box = $("#tr-cta");
  box.hidden = !cta;
  if (cta) {
    box.innerHTML = `<button class="tr-b hot">${esc(cta.label)}</button>`;
    box.firstChild.onclick = async () => { box.firstChild.disabled = true; await cta.run(); await sleep(900); go(i + 1); };
  }
}

// keep the ring on its target and the card beside it, every frame (the page scrolls, panels load, the graph moves)
function frame() {
  if (!tour) return;
  const ring = tour.root.querySelector(".tr-ring"), card = tour.root.querySelector(".tr-card"), arrow = card.querySelector(".tr-arrow");
  const vw = innerWidth, vh = innerHeight, pad = 8, gap = 16;
  // a panel that re-rendered replaces its elements: find the target again by its selector
  if (tour.target && !tour.target.isConnected && tour.sel && !tour.busy) tour.target = document.querySelector(tour.sel);
  const el = tour.target;
  const r = el?.isConnected ? el.getBoundingClientRect() : null;
  const cw = card.offsetWidth, ch = card.offsetHeight;
  if (!r || !r.width) {
    tour.root.classList.add("center");
    ring.style.cssText = `left:${vw / 2}px;top:${vh / 2}px;width:0;height:0`;
    card.style.left = `${Math.round((vw - cw) / 2)}px`;
    card.style.top = `${Math.round((vh - ch) / 2)}px`;
    arrow.hidden = true;
  } else {
    tour.root.classList.remove("center");
    // the ring, clipped to the viewport
    const L = Math.max(4, r.left - pad), T = Math.max(4, r.top - pad);
    const R = Math.min(vw - 4, r.right + pad), B = Math.min(vh - 4, r.bottom + pad);
    ring.style.cssText = `left:${L}px;top:${T}px;width:${Math.max(0, R - L)}px;height:${Math.max(0, B - T)}px`;
    // the card: beside the target if there's room, else below or above, else inside its corner
    const s = tour.steps[tour.i];
    let x, y, side;
    const room = { right: vw - R, left: L, below: vh - B, above: T };
    if (s.place !== "inside" && room.right >= cw + gap + 8) { side = "left"; x = R + gap; y = (T + B) / 2 - ch / 2; }
    else if (s.place !== "inside" && room.left >= cw + gap + 8) { side = "right"; x = L - gap - cw; y = (T + B) / 2 - ch / 2; }
    else if (s.place !== "inside" && room.below >= ch + gap + 8) { side = "top"; y = B + gap; x = (L + R) / 2 - cw / 2; }
    else if (s.place !== "inside" && room.above >= ch + gap + 8) { side = "bottom"; y = T - gap - ch; x = (L + R) / 2 - cw / 2; }
    else { side = null; x = L + 18; y = B - ch - 18; }
    x = Math.min(Math.max(12, x), vw - cw - 12);
    y = Math.min(Math.max(68, y), vh - ch - 12);
    card.style.left = `${Math.round(x)}px`;
    card.style.top = `${Math.round(y)}px`;
    arrow.hidden = !side;
    if (side) {
      arrow.dataset.side = side;
      if (side === "left" || side === "right") arrow.style.cssText = `top:${Math.round(Math.min(Math.max(18, (T + B) / 2 - y), ch - 18))}px`;
      else arrow.style.cssText = `left:${Math.round(Math.min(Math.max(18, (L + R) / 2 - x), cw - 18))}px`;
    }
  }
  tour.raf = requestAnimationFrame(frame);
}

function onKey(e) {
  if (!tour) return;
  if (e.key === "Escape") { e.stopPropagation(); end(); }
  else if (e.key === "ArrowRight" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName)) { tour.back = false; go(tour.i + 1); }
  else if (e.key === "ArrowLeft" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName)) { tour.back = true; go(tour.i - 1); }
}

export async function play() {
  if (tour) { end(); return; }
  const steps = state.focus ? focusStory() : kestrelStory();
  tour = { steps, i: 0, playing: true, timer: 0, token: 0, busy: false, target: null, ms: 6000, from: document.activeElement };
  tour.root = build();
  document.body.classList.add("touring");
  const btn = $("#tour-btn");
  if (btn) { btn.textContent = "Stop demo"; btn.classList.add("on"); }
  document.addEventListener("keydown", onKey, true);
  $("#tr-back").addEventListener("click", () => { tour && (tour.back = true); }, true);
  $("#tr-next").addEventListener("click", () => { tour && (tour.back = false); }, true);
  setPlaying(true);
  frame();
  go(0);
}

export function end() {
  if (!tour) return;
  clearTimeout(tour.timer);
  cancelAnimationFrame(tour.raf);
  tour.root.remove();
  const from = tour.from;
  tour = null;
  document.body.classList.remove("touring");
  document.removeEventListener("keydown", onKey, true);
  const btn = $("#tour-btn");
  if (btn) { btn.textContent = "Guided demo"; btn.classList.remove("on"); }
  (from?.isConnected && from !== document.body ? from : btn)?.focus({ preventScroll: true });
}

export const stopTour = end;
