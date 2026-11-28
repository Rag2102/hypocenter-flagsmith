// Boot: header, tabs, wiring. The other modules talk to each other through `act`, filled in here.
import { $, $$, act, api, esc, state, tapi } from "./util.js";
import * as graph from "./graph.js";
import { loadBoard, markBoard, wireBoard } from "./board.js";
import { loadMemory, wireMemory } from "./memory.js";
import { loadCompany, showService, wireCompany } from "./company.js";
import { openIncident, runAgents } from "./casefile.js";
import { dismiss, run, samples } from "./ask.js";
import { play } from "./tour.js";
import { applyFocus, focusStart, live } from "./focus.js";

const TABS = ["board", "memory", "company"];

Object.assign(act, {
  openIncident: async (id, o) => { setTab("board"); return openIncident(id, o); },
  runAgents: async (inc) => {
    if (state.selected !== inc.id) await openIncident(inc.id);
    return runAgents(await tapi(`/incidents/${inc.id}`));
  },
  showService,
  setTab,
  switchTenant,
  markBoard,
  refreshBoard: () => loadBoard(),
  refreshMemory: () => loadMemory(),
  restoreGraph: () => { if (state.last?.ranking) graph.showCase(state.last.ranking, state.last.timeline); else graph.showSystem(); },
});

function setTab(tab) {
  state.tab = tab;
  $$(".tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === tab)));
  TABS.forEach((t) => { $(`#tab-${t}`).hidden = t !== tab; });
}

/* ---------- header ---------- */
async function health() {
  try {
    state.health = await api("/api/health");
    const wasDown = $("#db").classList.contains("down");
    $("#offline").hidden = true;
    $("#db").classList.remove("down");
    if (wasDown) loadTenants().catch(() => {});
  } catch {
    $("#offline").hidden = false;
    $("#db").classList.add("down");
    $("#db-stats").textContent = "FalkorDB offline";
  }
}

// The status pill opens onto what is actually loaded: the engine, every graph, and what the numbers rest on.
async function dbDetails() {
  const box = $("#db-drop");
  let e = null;
  try { e = await api("/api/engine"); } catch {}
  const h = state.health || {}, p = h.proof || {};
  box.innerHTML = e ? `
    <h4>Engine</h4>
    <dl><dt>Database</dt><dd>${esc(e.engine)} ${esc(e.version || "")}</dd><dt>Ping</dt><dd>${e.ping_ms} ms</dd>
        <dt>Nodes</dt><dd>${e.nodes.toLocaleString()}</dd><dt>Edges</dt><dd>${e.edges.toLocaleString()}</dd>
        <dt>Agent</dt><dd>${h.claude ? esc(h.model) : "offline playbook"}</dd></dl>
    <h4>Graphs · one per tenant</h4>
    <table>${e.graphs.map((g) => `<tr class="${g.tenant === state.tenant ? "cur" : ""}"><td>${esc(g.tenant)}</td><td>${g.nodes.toLocaleString()} n</td><td>${g.edges.toLocaleString()} e</td></tr>`).join("")}</table>
    <h4>Measured</h4>
    <p>${p.tests} tests · ${esc(p.planted || "")} planted faults · ${esc(p.real || "")} RCAEval · <a href="/results">results</a></p>`
    : `<h4>Engine</h4><p>FalkorDB isn't answering. Every answer here is a graph query, so nothing is shown until it is back.</p>`;
}

async function loadTenants() {
  state.tenants = await api("/api/tenants");
  const group = (name, ts) => ts.length ? `<optgroup label="${name}">${ts.map((t) =>
    `<option value="${esc(t.id)}"${t.id === state.tenant ? " selected" : ""}>${esc(t.title.replace(" · RCAEval", ""))}</option>`).join("")}</optgroup>` : "";
  const real = (t) => /RCAEval/.test(t.title);
  $("#tenant-sel").innerHTML = group("Your services", state.tenants.filter((t) => t.kind === "connected"))
    + group("Demo companies", state.tenants.filter((t) => t.kind === "demo" && !real(t)))
    + group("Real failures (RCAEval)", state.tenants.filter((t) => t.kind === "demo" && real(t)))
    + group("Your uploads", state.tenants.filter((t) => t.kind === "uploaded"));
  const cur = state.tenants.find((t) => t.id === state.tenant);
  const n = Object.values(cur?.nodes || {}).reduce((a, b) => a + b, 0);
  const e = Object.values(cur?.edges || {}).reduce((a, b) => a + b, 0);
  $("#db-stats").innerHTML = `<b>FalkorDB</b> <span class="wide">· ${n.toLocaleString()} nodes · ${e.toLocaleString()} edges</span><span class="narrow">ready</span>`;
}

async function switchTenant(t) {
  state.tenant = t;
  state.selected = null;
  state.last = null;
  state.service = null;
  state.board = [];
  state.view++;
  try { localStorage.setItem("faultline.tenant", t); } catch {}
  dismiss();
  start();
  await Promise.all([loadTenants(), graph.loadGraph()]);
  await Promise.all([loadBoard(), loadMemory(), loadCompany()]);
  start();
}

/* ---------- right panel when no case is open ---------- */
function start() {
  if (state.focus) { focusStart(); graph.showSystem(); return; }
  const box = $("#case");
  const cur = state.tenants.find((t) => t.id === state.tenant);
  const blurb = {
    kestrel: "A synthetic payments company with planted faults: the place to watch the whole story.",
    boutique: "Real failures from the public RCAEval benchmark (Online Boutique): real call graph, real metrics, real root causes, and owners from the project's own CODEOWNERS and commit history.",
    harbor: "A tiny second company. Its own graph: nothing leaks between tenants.",
    sockshop: "Every Sock Shop failure in RCAEval RE2 and RE3 (120 cases, code-level faults included): real metrics and logs, the call graph from the project's own code, real root causes.",
    trainticket: "Every Train Ticket failure in RCAEval RE2 and RE3 (120 cases): 68 services, an operation-level call graph from real traces with traffic and latency on each call, error log patterns, real root causes.",
  }[state.tenant] || "";
  box.innerHTML = `<div class="start fade-in">
    <span class="label">Start here</span>
    <h1 class="serif">What broke, why we think so, and will the fix work?</h1>
    <ol class="loop">
      <li><b>Trace.</b> Follow the failure from the symptom down the call graph to the change, service or node it started at.</li>
      <li><b>Argue.</b> Every suspect becomes a hypothesis with evidence for and against it, stored in the graph; the alerts are linked by <span class="mono">CAUSED_BY</span>.</li>
      <li><b>Prove.</b> Before you approve, the fix is tried on a copy of the graph: which alerts it clears, which it leaves, and why.</li>
      <li><b>Verify and remember.</b> After you approve, the alerts are checked against the proof, and what happened is learned from.</li>
    </ol>
    <p class="faint small"><span class="label data-kind">${esc(cur?.data || "")}</span> ${esc(blurb)}</p>
    <button class="btn solid" id="start-tour">Play the guided demo</button>
    <section class="sec"><div class="label-row"><h3 class="label">Try one</h3></div>
      <ul class="try">${samples().map((s) => `<li><button data-q="${esc(s.q)}"><span>${esc(s.label)}</span><span class="mono faint">${esc(s.q)}</span></button></li>`).join("")}</ul></section>
    <section class="sec"><div class="label-row"><h3 class="label">Bring your own incident</h3></div>
      <p class="small faint">A JSON file in Hypocenter's incident format (services, calls or spans, owners, changes, alerts), or one case zipped in RCAEval's layout (inject_time.txt, metrics and traces as parquet or CSV). It becomes its own graph and the judge reads it at once.</p>
      <div class="up-row"><label class="btn"><input type="file" id="upfile" accept=".json,.zip,application/json,application/zip" hidden>Choose a file</label>
        <button class="btn quiet" id="up-example">Try the example</button>
        <a class="link" href="static/examples/incident.json" download>example JSON</a></div>
      <div id="up-out"></div></section>
    <section class="sec"><div class="label-row"><h3 class="label">How to read the graph</h3></div>
      <dl class="legend-dl">
        <dt><i class="k sym"></i></dt><dd>The symptom: where the incident was reported.</dd>
        <dt><i class="k sus"></i></dt><dd>The root cause the judge leads with.</dd>
        <dt><i class="k alr"></i></dt><dd>A service alerting in the incident's window.</dd>
        <dt><i class="k path"></i></dt><dd>The failure path, drawn hop by hop from symptom to cause.</dd>
        <dt><i class="k reach"></i></dt><dd>The blast radius: callers the failure reaches.</dd>
        <dt><i class="k ds"></i></dt><dd>A double border is a datastore; node size is PageRank.</dd>
      </dl></section>
  </div>`;
  $("#start-tour").addEventListener("click", play);
  $("#upfile").addEventListener("change", (e) => e.target.files[0] && sendUpload(e.target.files[0], e.target.files[0].name));
  $("#up-example").addEventListener("click", async () => sendUpload(await (await fetch("static/examples/incident.json")).blob(), "incident.json"));
  $$("#case .try button").forEach((b) => b.addEventListener("click", () => run(b.dataset.q)));
  graph.showSystem();
}

async function sendUpload(blob, name) {
  const out = $("#up-out");
  if (blob.size > 40e6) { out.innerHTML = `<p class="small bad">That file is over 40 MB.</p>`; return; }
  out.innerHTML = `<p class="small"><span class="spinner"></span> building a graph from ${esc(name)}…</p>`;
  try {
    const r = await api(`/api/upload?filename=${encodeURIComponent(name)}`, { method: "POST", body: blob,
      headers: { "content-type": name.endsWith(".zip") ? "application/zip" : "application/json" } });
    await switchTenant(r.tenant);
    act.openIncident(r.incident);
  } catch (e) {
    out.innerHTML = `<p class="small bad">${esc(e.message)}</p>`;
  }
}

/* ---------- theme: the OS decides unless the toggle picked one ---------- */
const THEMES = ["auto", "light", "dark"];
function applyTheme(t) {
  if (t === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  const b = $("#theme");
  b.textContent = { auto: "◐", light: "○", dark: "●" }[t];
  b.title = `Theme: ${t}${t === "auto" ? " (follows your system)" : ""}`;
  graph.restyle();
}

function wire() {
  let theme = "auto";
  try { theme = localStorage.getItem("faultline.theme") || "auto"; } catch {}
  applyTheme(theme);
  $("#theme").addEventListener("click", () => {
    theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
    try { localStorage.setItem("faultline.theme", theme); } catch {}
    applyTheme(theme);
  });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => graph.restyle());
  $("#scrub-t").addEventListener("input", (e) => { state.view++; graph.replayAt(e.target.value / 1000); });
  $("#scrub-play").addEventListener("click", () => graph.playReplay(++state.view));
  $("#tenant-sel").addEventListener("change", (e) => { if (e.target.value !== state.tenant) switchTenant(e.target.value); });
  $("#db").addEventListener("click", (e) => {
    e.stopPropagation();
    const d = $("#db-drop");
    d.hidden = !d.hidden;
    $("#db").setAttribute("aria-expanded", String(!d.hidden));
    if (!d.hidden) dbDetails();
  });
  document.addEventListener("click", (e) => { if (!$("#db-drop").contains(e.target)) { $("#db-drop").hidden = true; $("#db").setAttribute("aria-expanded", "false"); } });
  $$(".tab").forEach((t) => t.addEventListener("click", () => setTab(t.dataset.tab)));
  $("#cmd").addEventListener("submit", (e) => { e.preventDefault(); run($("#q").value); });
  $("#tour-btn").addEventListener("click", play);
  $("#tour-stop").addEventListener("click", play);
  $("#home").addEventListener("click", (e) => {
    // back to where the room starts: the risk board, no case open, a clean address
    e.preventDefault();
    history.replaceState(null, "", "./index.html");
    state.selected = null; state.last = null; state.view++;
    setTab("board"); markBoard(null); dismiss(); start();
  });
  $$("#scope button").forEach((b) => b.addEventListener("click", () => graph.setScope(b.dataset.scope)));
  $("#reset").addEventListener("click", async () => {
    if (!confirm("Rebuild the demo graphs? Actions, investigations and resolutions you made are discarded.")) return;
    await api("/api/reset", { method: "POST" });
    await switchTenant(state.tenant);
  });
  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#q").focus(); }
    if (e.key === "Escape") { $("#q").blur(); dismiss(); }
  });
  let t;
  new ResizeObserver(() => { clearTimeout(t); t = setTimeout(() => graph.fit(), 120); }).observe($("#cy"));
  wireBoard();
  wireMemory();
  wireCompany();
}

(async function boot() {
  wire();
  const q = new URLSearchParams(location.search);   // links from the landing page: ?tenant=…&incident=…, ?demo=1
  try { state.tenant = localStorage.getItem("faultline.tenant") || "kestrel"; } catch {}
  if (q.get("tenant")) state.tenant = q.get("tenant");
  await health();
  setInterval(health, 5000);
  applyFocus();                                   // may pin the tenant to the one linked to Flagsmith
  try { await switchTenant(state.tenant); } catch { await switchTenant("kestrel"); }
  if (q.get("incident")) await act.openIncident(q.get("incident")).catch(() => {});
  if (state.focus) {
    // live incidents arrive from Flagsmith and monitoring while the room is open: keep the board current
    setInterval(async () => {
      if (document.hidden) return;
      try { await loadBoard({ quiet: true }); if (!state.selected) live(); } catch {}
    }, 8000);
    return;
  }
  if (["memory", "company"].includes(q.get("tab"))) setTab(q.get("tab"));
  if (q.get("demo") === "1") setTimeout(play, 1200);
})();
