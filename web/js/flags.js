// Flags: every flag Hypocenter knows in Flagsmith, on one page. For each: the service that reads it, its experiment's
// latest verdict, Feature Health, the incidents it caused (as Flagsmith remembers them), what the drift audit found,
// and whether its next rollout should ship, wait for a reviewer, or hold. Read-only: nothing here changes a flag.
import { $, $$, api, ago, esc, mountShell, tenant } from "./shell.js";

mountShell();
const T = tenant();
const tapi = (p, o) => api(`/api/${encodeURIComponent(T)}${p}`, o);
const pct = (x) => (x == null ? "–" : `${(100 * x).toFixed(x > 0 && x < 0.01 ? 2 : 1)}%`);
const signed = (x) => (x == null ? "–" : `${x >= 0 ? "+" : "−"}${Math.abs(100 * x).toFixed(0)}%`);
const DECIDE = {
  hold: ["hold", "Hold the next rollout"],
  review: ["review", "Roll out with a reviewer"],
  ship: ["ship", "Safe to roll out"],
  unknown: ["unknown", "Not mapped to a service"],
};
const VERDICT = { worse: ["bad", "its users fail more"], leaning_worse: ["warn", "leans worse, not proven"], better: ["ok", "its users fail less"],
  no_difference: ["ok", "no difference"], too_few: ["", "too few users to judge"] };
let health = null, dashboard = null;

async function load() {
  let board, drift, dog, checks;
  try {
    [board, drift, dog, health] = await Promise.all([tapi("/flagsmith/flags"), tapi("/flagsmith/drift").catch(() => null),
      tapi("/flagsmith/watchdog").catch(() => null), api("/api/health").catch(() => null)]);
  } catch (e) { $("#fl").innerHTML = `<p class="empty">Couldn't read the flags: ${esc(e.message)}</p>`; return; }
  dashboard = health?.flagsmith?.tenant === T ? health.flagsmith.dashboard : null;
  const keys = board.flags.map((f) => f.key);
  try { checks = keys.length ? await tapi("/flagsmith/checks") : { checks: [] }; }
  catch { checks = { checks: [] }; }
  const check = Object.fromEntries(checks.checks.map((c) => [c.flag, c]));
  const found = Object.fromEntries((drift?.findings || []).map((f) => [f.flag, f]));
  const watched = new Set((dog?.watching || []).map((w) => w.flag));
  strip(board, drift, dog);
  // flags with Flagsmith's own numbers first (a simulated seed experiment last), then the most urgent next rollout
  const rank = { hold: 0, review: 1, unknown: 2, ship: 3 };
  const real = (f) => (["flagsmith", "diagnostic"].includes(f.verdict?.source) || (!f.verdict && board.linked) ? 0 : 1);
  const flags = [...board.flags].sort((a, b) => real(a) - real(b) || (rank[check[a.key]?.decision] ?? 2) - (rank[check[b.key]?.decision] ?? 2) || a.key.localeCompare(b.key));
  $("#fl").innerHTML = flags.length
    ? flags.map((f) => card(f, check[f.key], found[f.key], watched.has(f.key))).join("")
    : `<p class="empty">No flags in ${esc(T)} yet. A flag shows up here once Hypocenter has seen it change, run as an experiment, or been mapped in Flagsmith.</p>`;
  $$("[data-live]").forEach((b) => b.onclick = () => liveCheck(b));
}

// the strip across the top: is Flagsmith linked, what the watchdog is watching, the last drift audit
function strip(board, drift, dog) {
  const fs = health?.flagsmith || {};
  const linked = board.linked;
  const row = (cls, label, text) => `<div class="fl-cell"><span class="fl-dot ${cls}"></span><div><b>${label}</b><span>${text}</span></div></div>`;
  $("#fl-strip").innerHTML = [
    row(linked ? "ok" : "", "Flagsmith", linked ? `${board.project ? `<b class="pj">${esc(board.project)}</b> · ` : ""}linked${fs.read_only ? ", read-only" : ""} · changes by ${fs.changes === "webhook" ? "webhook" : "polling every 15 s"}${dashboard ? ` · <a href="${esc(dashboard)}" target="_blank" rel="noopener">open ↗</a>` : ""}` : `not linked for ${esc(T)}`),
    row(dog?.running && dog.watching?.length ? "on" : "", "Guardrail watchdog", !dog?.running ? "off" : dog.watching?.length ? `watching ${dog.watching.length} experiment${dog.watching.length > 1 ? "s" : ""}${dog.raised?.length ? ` · ${dog.raised.length} alert${dog.raised.length > 1 ? "s" : ""} raised` : ""}` : !dog.ticks ? "starting: its first look at Flagsmith is in progress" : "no experiment is serving a variant"),
    row(drift?.ran ? (drift.findings.length ? "hot" : "ok") : "", "Drift audit", drift?.ran ? `${drift.findings.length ? `${drift.findings.length} flag${drift.findings.length > 1 ? "s disagree" : " disagrees"} with what users get` : `all ${drift.flags} flags serve what they say`} · ${ago(drift.at)}${linked ? ` · <button class="lnk" id="drift-now">run now</button>` : ""}` : "hasn't run yet"),
  ].join("");
  $("#drift-now")?.addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "auditing…";
    try { await tapi("/flagsmith/drift", { method: "POST" }); } catch {}
    load();
  });
}

function bars(v) {
  const top = Math.max(v.arm_rate || 0, v.control_rate || 0, 0.0001);
  const w = (x) => `${Math.max(1.5, (100 * (x || 0)) / top)}%`;
  return `<div class="fl-bars">
    <div><span>${esc(v.arm)}</span><i class="${v.verdict === "worse" ? "bad" : ""}" style="width:${w(v.arm_rate)}"></i><b>${pct(v.arm_rate)}</b><small>n ${v.arm_n ?? "–"}</small></div>
    <div><span>without</span><i class="ctl" style="width:${w(v.control_rate)}"></i><b>${pct(v.control_rate)}</b><small>n ${v.control_n ?? "–"}</small></div></div>`;
}

function card(f, c, drift, watched) {
  const [dcls, dword] = DECIDE[c?.decision || "unknown"];
  const v = f.verdict, x = f.experiment, h = f.health;
  const [vcls, vword] = VERDICT[v?.verdict] || ["", v?.verdict || ""];
  const past = c?.past?.length ? c.past : f.incidents.map((p) => ({ incident: p.incident, title: p.title }));
  const last = f.changes[0];
  const hold = (c?.reasons || []).filter((r) => r.level !== "info").slice(0, 2);
  return `<article class="card fl-card ${c ? dcls : ""}">
    <header class="fl-h">
      <img src="/static/img/flagsmith.png" alt="" width="22" height="22">
      <div class="fl-name"><b class="mono">${esc(f.key)}</b><span>${f.service ? `read by <b>${esc(f.service)}</b>` : "not mapped to a service"}${c?.owner?.team ? ` · ${esc(c.owner.team)}` : ""}</span></div>
      ${h ? `<span class="fl-health ${esc(h.health)}" title="${esc(h.title || "")}"><i></i>${h.health === "healthy" ? "Healthy" : "Unhealthy"}</span>` : ""}
    </header>

    ${c ? `<div class="fl-decide ${dcls}"><b>${dword}</b>${c?.first_step && c.decision !== "hold" && c.decision !== "unknown" ? `<span>start at ${c.first_step}% or less</span>` : ""}
      ${hold.length ? `<ul>${hold.map((r) => `<li>${esc(r.text)}</li>`).join("")}</ul>` : c?.headline && c.decision === "unknown" ? `<p>${esc(c.headline)}</p>` : ""}</div>` : ""}

    ${drift ? `<div class="fl-drift"><b>Kill switch check: users don't get what Flagsmith says</b><p>${esc(drift.causes?.[0] || drift.headline)}.</p><p class="fix">Fix: ${esc(drift.fixes?.[0] || "")}.</p></div>` : ""}

    <section class="fl-sec">
      <h4>Experiment ${x?.status ? `<span class="chip">${esc(x.status)}</span>` : ""}${watched ? `<span class="chip ok">watchdog on it</span>` : ""}${v?.source === "diagnostic" ? `<span class="chip warn" title="Hypocenter turned the flag off for a random half of users during an incident and measured the error rate">diagnostic split</span>`
        : v?.source && v.source !== "flagsmith" ? `<span class="chip" title="From the built-in Kestrel Pay demo, not from Flagsmith">simulated · built-in demo</span>` : ""}</h4>
      ${v?.source === "diagnostic" ? `<p class="fl-v ${vcls}">${v.verdict === "worse" ? "convicted" : v.verdict === "no_difference" ? "cleared" : "not proven"} by a diagnostic split: ${esc(v.metric)} ${pct(v.arm_rate)} with it on for everyone, ${pct(v.control_rate)} with it off for a random half</p>${bars(v)}` : v ? `<p class="fl-v ${vcls}">${esc(v.arm)} ${esc(vword)} on <span class="mono">${esc(v.metric)}</span>${v.arm_rate && v.control_rate && v.arm_rate / v.control_rate >= 2 ? ` <span class="faint">· ${Math.round(v.arm_rate / v.control_rate)}× as often</span>` : ""}${v.ci_low != null ? ` <span class="faint">· 95% CI ${signed(v.ci_low)} to ${signed(v.ci_high)}</span>` : ""}</p>${bars(v)}
        ${x?.name ? `<p class="faint small">${esc(x.name)}${x.split ? ` · ${esc(x.split)}` : ""}${v.as_of ? ` · read ${ago(v.as_of)}` : ""}</p>` : ""}`
        : `<p class="faint small">No experiment yet. Without one, a verdict on this flag rests on timing and the call graph alone; <span class="mono">guarded_rollout</span> starts one.</p>`}
    </section>

    <section class="fl-sec">
      <h4>Incidents it caused <span class="chip ${past.length ? "hot" : ""}">${past.length}</span></h4>
      ${past.length ? `<ul class="fl-inc">${past.slice(-2).reverse().map((p) => `<li><b class="mono">${esc(p.incident)}</b><span>${esc(String(p.title || "").replace(/ \(Hypocenter\)$/, ""))}</span></li>`).join("")}</ul>
        ${past.length > 2 ? `<p class="faint small">and ${past.length - 2} earlier: ${past.slice(0, -2).reverse().map((p) => esc(p.incident)).join(", ")}</p>` : ""}`
        : `<p class="faint small">None. Hypocenter tags a flag in Flagsmith when it causes one, and the next rollout reads the tag.</p>`}
    </section>

    <footer class="fl-f">
      ${last ? `<span class="faint small">Last change ${ago(last.at)}: ${esc(last.summary || last.id)}</span>` : `<span class="faint small">No change seen yet</span>`}
      <div class="fl-btns">
        ${health?.flagsmith?.linked && health.flagsmith.tenant === T ? `<button class="btn sm" data-live="${esc(f.key)}">What users get now</button>` : ""}
        ${f.link || dashboard ? `<a class="btn sm" href="${esc(f.link || dashboard)}" target="_blank" rel="noopener">Open in Flagsmith ↗</a>` : ""}
      </div>
    </footer>
    <div class="fl-live" data-out="${esc(f.key)}" hidden></div>
  </article>`;
}

// on demand: ask Flagsmith what a sample of users is served right now, and where the rollout stands
async function liveCheck(btn) {
  const key = btn.dataset.live, out = $(`[data-out="${CSS.escape(key)}"]`);
  btn.disabled = true; btn.textContent = "Asking Flagsmith…";
  out.hidden = false; out.innerHTML = `<p class="faint small">Asking Flagsmith what 100 users are served…</p>`;
  try {
    const r = await tapi(`/flagsmith/rollouts/${encodeURIComponent(key)}`);
    if (!r.linked || r.reason) { out.innerHTML = `<p class="small">${esc(r.reason || "Not linked to Flagsmith.")}</p>`; }
    else {
      const served = Object.entries(r.served || {}).sort((a, b) => b[1] - a[1]);
      const total = served.reduce((a, [, n]) => a + n, 0) || 1;
      out.innerHTML = `<p class="small"><b>Served right now</b> (${total} sampled users): ${served.map(([k, n]) => `<span class="mono">${esc(k)}</span> ${n}`).join(" · ")}</p>
        <div class="fl-split">${served.map(([k, n], i) => `<i class="s${i % 4}" style="width:${(100 * n) / total}%" title="${esc(k)}: ${n}"></i>`).join("")}</div>
        ${r.experiment ? `<p class="faint small">Experiment ${esc(r.experiment.id)} is ${esc(r.experiment.status)}${r.next_step?.next ? ` · next step ${esc(r.next_step.current)}% → ${esc(r.next_step.next)}%${r.next_step.ready ? ", ready" : `: ${esc(r.next_step.why || "not ready")}`}` : ""}</p>` : ""}`;
    }
  } catch (e) { out.innerHTML = `<p class="small bad">${esc(e.message)}</p>`; }
  btn.disabled = false; btn.textContent = "Check again";
}

load();
