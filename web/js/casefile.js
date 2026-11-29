// The right panel: the case file for an incident. It opens with the judge's read of the graph (no agents run
// yet, so the answer is on screen at once); running the four agents re-derives it step by step, records the
// handoffs in the graph and proposes a fix for a person to approve.
import { $, $$, act, ago, api, esc, hhmm, on, plural, sleep, state, tapi } from "./util.js";
import { chain, checkNames, conf, empty, label, loading, plainIds, queries, section, sev, spark, status, stepRow } from "./parts.js";
import * as graph from "./graph.js";

const ROLE_NOTE = {
  triage: "what is failing, what changed, what is alerting",
  investigator: "scores suspects and simulates each one's footprint",
  skeptic: "tries to knock the leader over before anyone acts",
  responder: "owner, runbook, and the fix to approve",
};

export async function openIncident(id, { run = false } = {}) {
  const v = ++state.view;
  document.body.classList.remove("nocase");
  state.selected = id;
  state.last = null;
  act.markBoard?.(id);
  const box = $("#case");
  box.innerHTML = `<article class="cf">${label(`Case file · ${esc(id)}`)}${loading("Reading the graph")}</article>`;
  box.scrollTo({ top: 0 });
  let inc, out;
  try {
    [inc, out] = await Promise.all([tapi(`/incidents/${id}`), tapi(`/incidents/${id}/case`)]);
  } catch (e) {
    if (v === state.view) box.innerHTML = `<article class="cf">${empty(`Could not open ${id}`, e.message)}</article>`;
    return;
  }
  if (v !== state.view) return;
  state.last = out;
  render(inc, out);
  graph.showCase(out.ranking, out.timeline);
  if (run) await runAgents(inc);
}

export async function runAgents(inc) {
  const v = ++state.view;
  const btn = $("#go");
  if (btn) { btn.disabled = true; btn.textContent = "Agents working…"; }
  $("#go-note").innerHTML = `<span class="spinner"></span> ${state.health?.claude ? "Claude is walking the graph" : "triage → investigator → skeptic → responder"}`;
  let out;
  try {
    out = await streamAgents(inc, v);
  } catch (e) {
    if (v === state.view) { $("#go-note").textContent = e.message; if (btn) { btn.disabled = false; btn.textContent = "Run the four agents"; } }
    return;
  }
  if (v !== state.view) return;
  const fresh = await tapi(`/incidents/${inc.id}`);
  if (v !== state.view) return;
  state.last = out;
  render(fresh, out);
  graph.showCase(out.ranking, out.timeline, { animate: true });
  act.refreshBoard?.();
  await graph.animate(out.ranking, out.timeline, v);
}

/** Run the agents over server-sent events: each tool call shows up as it happens, then the full result. The
 *  offline playbook is fast, so the server spaces the steps out (pace_ms) for watching; it waits, it doesn't fake. */
function streamAgents(inc, v) {
  if (!window.EventSource) return tapi(`/incidents/${inc.id}/investigate`, { method: "POST" });
  const live = document.createElement("ol");
  live.className = "live-steps";
  $("#go-note").after(live);
  return new Promise((resolve, reject) => {
    const es = new EventSource(`/api/${state.tenant}/incidents/${encodeURIComponent(inc.id)}/investigate/stream?pace_ms=${state.health?.claude ? 0 : 220}`);
    let n = 0;
    es.addEventListener("step", (e) => {
      if (v !== state.view) return;
      const st = JSON.parse(e.data);
      n += 1;
      live.insertAdjacentHTML("beforeend", `<li class="fade-in"><span class="label">${esc(st.role || "")}</span> <b class="mono">${esc(st.tool)}</b>
        <span class="faint small">${esc(st.note)}</span> <span class="num faint tiny">${st.queries} queries · ${st.ms} ms</span>
        ${st.error ? `<span class="small bad">${esc(st.error)}</span>` : ""}</li>`);
      live.lastElementChild.scrollIntoView({ block: "nearest" });
      $("#go-note").innerHTML = `<span class="spinner"></span> ${plural(n, "step")} so far · ${esc(st.role || "")} is working`;
    });
    es.addEventListener("done", (e) => { es.close(); resolve(JSON.parse(e.data)); });
    es.addEventListener("error", (e) => {
      es.close();
      try { reject(new Error(JSON.parse(e.data).detail)); } catch { reject(new Error("The stream was cut off")); }
    });
  });
}

function publicHtml(r) {
  const p = r?.public;
  if (!p?.available || !p.matches?.length) return "";
  return section(`Public post-mortems like this one${p.class ? ` · ${esc(p.class)}` : ""}`, p.matches.map((m) => `<div class="prec">
      <div class="prec-head"><a class="mono" href="${esc(m.url)}" target="_blank" rel="noopener noreferrer">${esc(m.company)}</a> <span class="label faint">${esc(m.class)}</span>
        ${m.shared.length ? `<span class="faint small">shares ${m.shared.map(esc).join(", ")}</span>` : `<span class="faint small">same failure class</span>`}</div>
      <div class="small">${esc(m.text)}</div></div>`).join("")
    + `<p class="faint small">From <a class="link" href="${esc(p.source)}" target="_blank" rel="noopener noreferrer">Dan Luu's list of public post-mortems</a>, fetched on this machine (it has no licence, so none of it ships with Hypocenter). Shown as precedent, never scored.</p>`);
}

function render(inc, out) {
  const f = out.findings || {};
  const r = out.ranking;
  const top = r?.suspects?.[0];
  const ran = out.mode !== "preview";
  const cc = out.claim_check;
  const ok = cc && cc.supported === cc.total && cc.verdict_consistent;
  const word = (top?.change?.kind === "flag" && top.change.key) || f.change_id || f.root_cause_service || "No cause found";
  const shared = top?.change && (!f.change_id || f.change_id === top.change.id) ? (top.also_explains || []) : [];
  const steps = out.steps || [];
  const graphMs = steps.reduce((a, s) => a + (s.cypher || []).reduce((b, q) => b + q.ms, 0), 0);

  $("#case").innerHTML = `
  <article class="cf fade-in">
    <div class="cf-top">${label(`Case file · ${esc(inc.id)}`)}</div>
    ${stampHtml(out, top)}
    <h2 class="verdict-word ${f.change_id ? "" : f.root_cause_service ? "infra" : "none"}">${esc(word)}</h2>
    <div class="chips-row">${sev(inc.severity)} ${status(inc.status)} ${conf(r?.confidence || f.confidence, r?.confidence_p)}
      ${out.gate ? `<a class="label ${GATE_CLS[out.gate.verdict]}" href="#gate-sec" title="${esc(out.gate.headline)}">${out.gate.passed} of ${out.gate.total} checks passed</a>` : ""}
      ${cc && !ok ? `<span class="label bad" title="Every id, service and time in the verdict is looked up in the graph">${cc.total - cc.supported} claims not in the graph</span>` : ""}</div>
    <p class="headline">${esc(f.summary || out.answer || "")}</p>
    <p class="cf-sub">${esc(inc.title)} · symptom on <b>${esc(inc.symptom)}</b> (${esc(inc.team)}) · started ${hhmm(inc.started)}, ${ago(inc.started)}</p>
    ${out.fallback_reason ? `<div class="banner">Claude was unavailable (${esc(out.fallback_reason)}); the offline playbook answered.</div>` : ""}
    ${shared.length ? `<div class="shared"><b>Shared root cause.</b> ${esc(top.change.id)} also explains ${shared.map((o) => `<button class="linkbtn" data-inc="${esc(o.id)}">${esc(o.id)}</button> ${esc(o.title)}`).join(", ")}. One fix covers ${shared.length === 1 ? "both" : "all of them"}.</div>` : ""}

    <div class="go-row">
      <button id="go" class="btn solid">${ran ? "Run the agents again" : "Run the four agents"}</button>
      <span id="go-note" class="faint">${ran
        ? `${plural(steps.length, "step")} · ${graphMs.toFixed(0)} ms in the graph · ${esc(out.mode === "claude" ? out.model : "offline playbook")}`
        : ""}</span>
    </div>

    <div id="fs-card"></div>
    ${actionsShell()}
    <div id="obvious-card"></div>
    ${gateHtml(out)}
    <details class="more"><summary>More about this incident: the root cause, who got it, the timeline, the agents' work</summary>
    ${top ? section("Root cause", facts(r, top)) : ""}
    ${chainHtml(r, out)}
    ${impactHtml(r)}
    <div id="affected-card"></div>
    ${timelineHtml(out.timeline, r)}
    ${r?.skeptic ? section("Skeptic · tried to knock the leader over", skeptic(r.skeptic), `<span class="label ${r.skeptic.verdict === "upheld" ? "ok" : "warn"}">${esc(r.skeptic.verdict)}</span>`, "skeptic") : ""}
    ${argumentHtml(r, out)}
    ${groupsHtml(r)}
    ${othersHtml(r)}
    ${precedentHtml(r, top)}
    ${publicHtml(r)}
    ${dropped(out)}
    ${f.evidence?.length ? section("Evidence", `<ul class="evidence">${f.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>`) : ""}
    ${r?.suspects?.length ? section("Suspects · scored by the graph", suspects(r)) : ""}
    ${section("Agent handoffs", ran ? `<details id="handoffs" class="handoffs"><summary>How the agents got there · ${plural(steps.length, "step")}</summary>${stepsHtml(steps)}</details>`
      : `<p class="faint small">Not run yet. Everything above is the judge reading the graph directly. Run the agents to see each tool call and its Cypher, written to the graph as Episode handoffs.</p>`,
      ran ? `<span class="num faint">${graphMs.toFixed(0)} ms in graph</span>` : "")}
    </details>
    <div class="cf-foot"><a class="link" id="export" href="/api/${esc(state.tenant)}/incidents/${esc(inc.id)}/postmortem.md" download>${inc.status === "resolved" ? "Export the postmortem" : "Export a draft postmortem"}</a>
      <button class="link" id="replay">Replay the traversal on the graph</button>${ran && out.run_id ? `<span class="faint small">run ${esc(out.run_id)}</span>` : ""}</div>
  </article>`;

  $("#go").addEventListener("click", () => runAgents(inc));
  $("#replay").addEventListener("click", () => { const v = ++state.view; graph.showCase(r, out.timeline, { animate: true }); graph.animate(r, out.timeline, v); });
  $$("#case .linkbtn[data-inc]").forEach((b) => b.addEventListener("click", () => openIncident(b.dataset.inc)));
  $$("#case [data-svc]").forEach((b) => b.addEventListener("click", () => act.showService(b.dataset.svc)));
  $("#ask-why")?.addEventListener("click", (e) => askWhy(e.target.dataset.alert));
  $$("#case [data-fb]").forEach((b) => b.addEventListener("click", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const note = b.dataset.fb === "not_cause" ? (prompt(`Why is ${b.dataset.target} not the cause? (optional)`) ?? null) : "";
    if (note === null) return;
    await tapi(`/incidents/${inc.id}/feedback`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ target: b.dataset.target, verdict: b.dataset.fb, who: "you", note }) });
    act.refreshBoard?.();
    openIncident(inc.id);
  }));
  renderActions(inc);
  loadFlagsmithCard(inc.id);
  loadAffected(inc.id);
  loadObvious(inc.id);
}

/** Who got the guilty variant, from Flagsmith's identities: a sample read when the verdict landed, counted by trait,
 * with the segment monitoring says is failing marked. The CSV lists the identities, for support or a status page. */
async function loadAffected(id) {
  const box = $("#affected-card");
  if (!box) return;
  let a;
  try { a = await tapi(`/incidents/${encodeURIComponent(id)}/affected`); } catch { return; }
  if ($("#affected-card") !== box || !a) return;
  if (!a.available) {
    if (a.flag) box.innerHTML = section("Who got it", `<p class="faint small">${esc(a.why)}</p>`, "", "affected");
    return;
  }
  const fail = Object.entries(a.failing || {}).map(([k, v]) => `${esc(k)} = ${esc(v)}`).join(", ");
  const table = (t) => {
    const top = Math.max(...t.values.map((v) => v.got), 1);
    return `<div class="aff-trait"><div class="aff-k mono">${esc(t.trait)}</div>${t.values.map((v) => `<div class="aff-row${v.failing ? " failing" : ""}">
        <span class="aff-v">${esc(v.value)}${v.failing ? ' <span class="label bad">failing</span>' : ""}</span>
        <span class="aff-bar"><i style="width:${Math.max(2, Math.round(100 * v.got / top))}%"></i></span>
        <span class="num">${v.got}</span><span class="faint small">of ${v.users}</span></div>`).join("")}</div>`;
  };
  const scale = a.exposed ? ` Flagsmith's experiment counted <b>${a.exposed.toLocaleString()}</b> users on ${esc(a.arm)} in all.` : "";
  const csv = `/api/${encodeURIComponent(state.tenant)}/incidents/${encodeURIComponent(id)}/affected.csv`;
  box.innerHTML = section("Who got it",
    `<p class="small"><b>${a.got}</b> of ${a.sample} ${a.how === "newest" ? "of the newest" : "sampled"} identities in Flagsmith get <b>${esc(a.flag)}</b> ${esc(a.arm)}.${scale}
      ${fail ? ` Every alert is for <b>${fail}</b>: the failure is in that segment.` : ""}</p>
     ${(a.traits || []).map(table).join("") || `<p class="faint small">Their identities carry no traits to group them by (country, platform, plan): send traits with the SDK call and segments show here.</p>`}
     <p class="faint tiny">Read from Flagsmith when the verdict landed, before the fix: each identity's traits and what it was served, through the same flags API the services use. ${a.got ? `<a class="link" href="${csv}">The ${a.got} identities as CSV</a>, for support or a status page.` : ""}</p>`,
    fail ? `<span class="label bad">${fail}</span>` : "", "affected");
}

/** The obvious fix, undoing the newest change before it broke, tried on a copy of the graph like any fix: what it
 * would have cleared and what would still be failing. When it isn't the judge's fix and the guilty flag has an
 * experiment, what every minute of it would cost in users. */
async function loadObvious(id) {
  const box = $("#obvious-card");
  if (!box) return;
  let o;
  try { o = await tapi(`/incidents/${encodeURIComponent(id)}/obvious`); } catch { return; }
  if (!o?.obvious || $("#obvious-card") !== box) return;
  const wrong = !o.same;
  const k = o.cost;
  const tag = wrong ? `<span class="label ${o.verdict === "resolves" ? "ok" : "bad"}">${o.verdict === "clears nothing" ? "would have fixed nothing" : o.verdict === "partial" ? "would have fixed part of it" : "would have worked"}</span>`
    : `<span class="label ok">${o.narrower ? "same change, wider fix" : "same as Hypocenter's"}</span>`;
  const left = wrong && o.then_is_hypocenters ? ` That's the change Hypocenter blames.` : "";
  const cost = wrong && k ? `<div class="fs-cost"><p>While it stood, <b>${esc(k.flag)}</b> ${esc(k.arm)} would have kept failing about <b>${Math.round(k.added_per_min).toLocaleString()}</b> more users a minute on ${esc(k.metric)}
      (${Math.round(k.exposed_per_min).toLocaleString()} a minute got ${esc(k.arm)}).</p>
    <p class="small faint">The rate its experiment measured over ${Math.round(k.window_s)} s, above the users without it. ${k.source === "flagsmith" ? "Flagsmith's counts at its last refresh." : k.source === "diagnostic" ? "Hypocenter's diagnostic split, measured live." : "Simulated experiment."}</p></div>` : "";
  box.innerHTML = section("What the obvious fix would have done",
    `<p class="small">${esc(o.summary)}${left}</p>${cost}
`,
    tag, "obvious");
}

/** The Flagsmith card: what Flagsmith contributed to this incident. Each flag among the suspects with its role in the
 * verdict and its experiment drawn as two bars (the users who got the variant against the ones who didn't), who caught
 * it first, what Feature Health was told, and what users were served after the fix. Shown only when a flag is involved. */
const when = (ts) => ts ? hhmm(ts) : "";
function bars(v) {
  const top = Math.max(v.arm_rate || 0, v.control_rate || 0, 0.01);
  const bar = (rate, cls) => `<span class="fs-bar ${cls}" style="width:${Math.max(2, Math.round(100 * (rate || 0) / top))}%"></span>`;
  return `<div class="fs-bars">
    <div class="fs-row"><span class="fs-arm">${esc(v.arm)}</span>${bar(v.arm_rate, v.verdict === "worse" ? "bad" : "")}<span class="num">${pct(v.arm_rate)}</span><span class="faint small">n ${v.arm_n}</span></div>
    <div class="fs-row"><span class="fs-arm">without it</span>${bar(v.control_rate, "ctl")}<span class="num">${pct(v.control_rate)}</span><span class="faint small">n ${v.control_n}</span></div>
  </div>`;
}
/** Flagsmith's lift as a person reads it: "43× as often (95% CI 14× to 72×)" when it's large, a percentage when not. */
function liftText(v) {
  const x = (l) => `${(1 + l).toFixed(1 + l >= 10 ? 0 : 1)}×`;
  const p = (l) => `${l >= 0 ? "+" : "−"}${Math.abs(Math.round(l * 100))}%`;
  return v.lift >= 1 ? `fail ${x(v.lift)} as often (95% CI ${x(v.ci_low)} to ${x(v.ci_high)})`
    : `${p(v.lift)} (95% CI ${p(v.ci_low)} to ${p(v.ci_high)})`;
}
function flagRow(f) {
  const v = f.verdicts[0];
  const word = f.role === "leader" ? `<span class="label bad">guilty</span>` : f.role === "rejected" ? `<span class="label ok">cleared</span>` : `<span class="label warn">${esc(f.role)}</span>`;
  const verdict = !v ? `<p class="faint small">No experiment on this flag: judged on timing and the call graph only.</p>`
    : `${bars(v)}<p class="small">${v.verdict === "worse" ? "Its users fail more"
       : v.verdict === "leaning_worse" ? "Leans worse, not proven: the 95% interval still spans zero, so it needs more traffic"
       : v.verdict === "broken_split" ? "Split broken: users weren't split as the experiment says, so these numbers can't decide"
       : v.verdict === "no_difference" ? "No difference" : "Too few users to judge"}
       on ${esc(v.metric)}${v.lift != null ? ` · ${liftText(v)}` : ""}
       · chance it's ${v.source === "diagnostic" ? "harmless" : "better"} ${pct(v.chance_to_win)} <span class="faint">(${v.source === "diagnostic" ? "Hypocenter's diagnostic split, measured live from Prometheus" : v.computed_by === "hypocenter" ? "computed by Hypocenter from Flagsmith's counts: Flagsmith's engine returned none" : v.source === "flagsmith" ? "Flagsmith's Bayesian engine" : "simulated"})</span></p>`;
  return `<div class="fs-flag">
    <div class="fs-head"><b>${esc(f.key)}</b> ${word} <span class="faint small">${esc(f.change)} on ${esc(f.service)}${f.experiment?.split ? ` · ${esc(f.experiment.split)}` : ""}${f.failed?.length && f.role !== "leader" ? ` · fails ${esc(checkNames(f.failed))}` : ""}</span></div>
    ${whoHtml(f)}${verdict}</div>`;
}
/** Who changed the flag, from Flagsmith (its webhook, or its audit log), and who to ask first. */
function whoHtml(f) {
  const w = f.changed_by;
  if (!w) return "";
  const did = w.did || (f.experiment?.id ? "started its experiment" : "changed it");
  const what = did[0].toUpperCase() + did.slice(1);
  if (!w.who) return "";
  const kind = w.kind === "hypocenter" ? `Hypocenter's approved fix ${esc(w.fix || "")}, with the API key <b>${esc(w.who)}</b>`
    : w.kind === "api_key" ? `the API key <b>${esc(w.who)}</b> <span class="faint">(a script, CI or Terraform)</span>`
    : `<b>${esc(w.name || w.who)}</b>${w.name ? ` <span class="faint">(${esc(w.who)})</span>` : ""}`;
  const ask = f.role === "leader" && w.kind !== "hypocenter"
    ? (w.kind === "person" ? ` Ask them first: they know what the change was meant to do${w.owner ? `, before paging ${esc(w.owner)}` : ""}.`
      : w.owner ? ` Whoever runs that key knows why; the flag's service is owned by ${esc(w.owner)}.` : "") : "";
  return `<p class="fs-who small">${what}: ${kind} at ${when(w.at)} <span class="faint">· from ${esc(w.said_by)}${w.audit_log ? `: “${esc(w.audit_log)}”` : ""}</span>.${ask}</p>`;
}
/** After a verified fix: the proposed change that deletes the bad variant's code (Piranha-style), for its owner. */
function cleanupHtml(k) {
  const files = (k.files || []).map((f) => `<li class="mono">${esc(f)}</li>`).join("");
  return `<div class="fs-clean"><p class="small"><b>Cleanup proposed ${esc(k.id)}</b>${k.owner ? ` for ${esc(k.owner)}` : ""}:
      ${k.variant ? `delete ${esc(k.variant)}'s code, now that it's proved broken and turned off` : `the code that reads ${esc(k.flag)}`}. Nothing is merged; it's a diff to review.</p>
    ${files ? `<ul class="small plain">${files}</ul>` : `<p class="small faint">No code mentioning ${esc(k.flag)} was found (FLAGSMITH_CODE_DIR).</p>`}
    ${k.diff ? `<details class="crq"><summary class="small">the diff</summary><pre class="cypher">${esc(k.diff)}</pre></details>` : ""}
    <p class="small faint">Then ${esc(k.flagsmith_step)}.</p></div>`;
}
/** What the guilty variant cost before it was stopped, in users, from its own experiment. */
function costHtml(k) {
  if (!k) return "";
  const mins = (s) => s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  return `<div class="fs-cost">
    <p><b>${k.exposed.toLocaleString()}</b> users got ${esc(k.arm)} (${pct(k.share)} of ${k.users.toLocaleString()} in the experiment);
      <b>${k.failed.toLocaleString()}</b> of them failed on ${esc(k.metric)}, <b>${k.added.toLocaleString()}</b> more than without it.</p>
    <p class="small faint">With everyone on ${esc(k.arm)} over the same window: about ${k.if_everyone.toLocaleString()} failures instead of
      ${k.failed_all.toLocaleString()}.${k.rollout_to_fix_s != null ? ` Rollout to approved fix: ${mins(k.rollout_to_fix_s)}.` : ""}
      ${k.source === "flagsmith" ? "Flagsmith's counts at its last refresh." : k.source === "diagnostic" ? "Hypocenter's diagnostic split, measured live." : "Simulated experiment."}</p></div>`;
}
async function loadFlagsmithCard(id) {
  const box = $("#fs-card");
  if (!box) return;
  let c;
  try { c = await tapi(`/incidents/${encodeURIComponent(id)}/flagsmith`); } catch { return; }
  if (!c.flags?.length || $("#fs-card") !== box) return;
  const caught = c.caught && c.caught.by === "watchdog"
    ? `<li>Caught by the <b>guardrail watchdog</b> from Flagsmith's numbers at ${when(c.caught.watchdog_at)}${c.caught.lead_s != null ? `, ${Math.round(c.caught.lead_s)} s before monitoring paged` : ", and monitoring never paged"}</li>`
    : c.caught ? `<li>Paged by monitoring at ${when(c.caught.monitoring_at)}</li>` : "";
  const health = (c.health || []).map((h) => `<li>Feature Health <span class="label ${h.health === "healthy" ? "ok" : "bad"}">${esc(h.health)}</span> at ${when(h.at)}: ${esc(h.title)}${h.reported ? "" : ' <span class="faint">(not delivered)</span>'}</li>`).join("");
  const fixes = (c.fixes || []).filter((x) => x.status === "executed").map((x) => `<li>Fix ${esc(x.action)}: ${esc(x.how || "")}${x.served ? ` · users served now: ${Object.entries(x.served).map(([k, n]) => `${n} of ${x.sample} on ${esc(k)}`).join(", ")}` : ""}${x.outside?.served ? ` · outside the segment (${Object.entries(x.outside.traits).map(([k, v]) => `${esc(k)} = ${esc(v)}`).join(", ")}): ${Object.entries(x.outside.served).map(([k, n]) => `${n} on ${esc(k)}`).join(", ")}` : ""}${x.config?.via ? ` · Flagsmith's MCP server (<span class="mono">${esc(x.config.via)}</span>): ${esc(x.config.says)}` : x.segment ? ` · ${esc(x.config?.says || "")}` : ""}
      · <span class="label ${x.applied === "APPLIED" ? "ok" : "bad"}">${esc((x.applied || "?").toLowerCase().replace("_", " "))}</span>${x.verified ? ' <span class="label ok">verified</span>' : ""}</li>`).join("");
  box.innerHTML = section("Flagsmith · what the flags' own experiments say",
    `${c.flags.map(flagRow).join("")}${costHtml(c.cost)}${caught || health || fixes ? `<ul class="fs-trail small">${caught}${health}${fixes}</ul>` : ""}${(c.cleanup || []).map(cleanupHtml).join("")}`,
    c.dashboard ? `<a class="link small" href="${esc(c.dashboard)}" target="_blank" rel="noopener">open in Flagsmith</a>` : "", "fs");
}

const GATE_CLS = { confirmed: "ok", not_confident: "warn", cannot_prove: "bad" };

/** The one loud thing: the verdict in plain words, from the gate. For a flag it carries Flagsmith's own numbers
 * (gate check G9): the users who got the flag against the users who didn't. */
const pct = (x) => x == null ? "?" : x < 0.001 ? "<0.1%" : x < 0.1 ? `${(x * 100).toFixed(1)}%` : `${Math.round(x * 100)}%`;
function stampHtml(out, top) {
  const gt = out.gate;
  if (!gt) return "";
  const g9 = (gt.checks || []).find((c) => c.id === "G9");
  const x = g9?.experiment;
  const kind = top?.change?.kind;
  const from = x?.source === "flagsmith" ? "Flagsmith" : x?.source === "diagnostic" ? "diagnostic split" : "experiment (simulated)";
  const evidence = !x ? "" : x.source === "diagnostic"
    ? `errors ${pct(x.arm_rate)} with it on for everyone vs ${pct(x.control_rate)} with it off for a random half · ${from}: ${pct(x.chance_to_win)} chance it's harmless`
    : `${esc(x.arm)} users fail ${pct(x.arm_rate)} vs ${pct(x.control_rate)} · ${from}: ${pct(x.chance_to_win)} chance it's better`;
  let cls, word, sub;
  if (gt.verdict === "cannot_prove") {
    [cls, word, sub] = ["none", "Can't prove a cause", esc(gt.headline)];
  } else if (g9 && !g9.passed && g9.harmful) {
    [cls, word, sub] = ["warn", "Caution: look at the flag", `${esc(g9.harmful.join(", "))}: its experiment says its users fail more`];
  } else if (g9 && !g9.passed && x) {
    [cls, word, sub] = ["warn", "Caution: the flag is cleared", `${esc(x.key)}: ${evidence}`];
  } else if (gt.verdict === "not_confident") {
    [cls, word, sub] = ["warn", "Caution: leading, not proven", esc(gt.headline)];
  } else if (kind === "flag" && x?.verdict === "leaning_worse") {
    [cls, word, sub] = ["warn", "Flag leading, not proven",
      `${esc(x.key)}: its experiment leans against it, but the 95% interval still spans zero: it needs more traffic`];
  } else if (kind === "flag") {
    [cls, word, sub] = ["bad", x?.verdict === "worse" ? "Flag guilty: turn it off" : "Flag guilty",
      (x?.verdict === "worse" ? `${esc(x.key)}: ${evidence}` : `${esc(top.change.key || top.change.id)}: no experiment, timing and path evidence only`)
      + (g9?.cleared?.length ? ` · ${esc(g9.cleared.join(", "))} cleared by its experiment` : "")];
  } else if (kind) {
    [cls, word, sub] = ["bad", `${kind === "deploy" ? "Deploy" : kind === "config" ? "Config change" : "Change"} guilty`,
      `${esc(top.change.id)} passes all ${gt.total} checks` + (g9?.cleared?.length ? ` · flag ${esc(g9.cleared.join(", "))} cleared by its experiment` : "")];
  } else {
    [cls, word, sub] = ["infra", "Nothing changed: infrastructure", esc(gt.headline)];
  }
  return `<a class="vstamp ${cls}" href="#gate-sec" role="status" title="${esc(gt.headline)}">${esc(word)}<small>${sub}</small></a>`;
}

/** The evidence gate: each named check the leader had to pass, with the query that decided it, then every other
 *  candidate through the same checks. "Not proven" is not "ruled out": no CALLS link is a question for the topology. */
function gateHtml(out) {
  const gt = out.gate;
  if (!gt) return "";
  const cls = GATE_CLS[gt.verdict];
  const rows = gt.checks.map((c) => `<li class="${c.passed ? "ok" : "no"}"><span>${c.passed ? "✓" : "✗"}</span><div>
      <b title="${esc(c.id)}">${esc(c.name)}</b> <span class="faint small">· ${esc(plainIds(c.asks))}</span>
      <div class="small">${esc(plainIds(c.detail))}</div>
      ${c.queries.length ? `<details class="gq"><summary>${plural(c.queries.length, "query", "queries")}</summary>${queries(c.queries, 3)}</details>` : ""}</div></li>`).join("");
  const others = gt.sweep.filter((x) => x.status !== "leader");
  const n = (st) => others.filter((x) => x.status === st).length;
  const mark = { rejected: ["no", "✗"], survives: ["warn", "!"], "not proven": ["warn", "?"] };
  const sweep = others.length ? `<details class="gsweep"><summary class="small">Every other candidate through the same checks ·
      ${plural(n("rejected"), "rejected", "rejected")}${n("survives") ? ` · ${n("survives")} still standing` : ""}${n("not proven") ? ` · ${n("not proven")} not proven` : ""}</summary>
      <ul class="checks">${others.map((x) => `<li class="${mark[x.status][0]}"><span>${mark[x.status][1]}</span><div><b class="mono">${esc(x.label)}</b>
        <span class="label ${mark[x.status][0] === "no" ? "faint" : "warn"}">${esc(x.status)}</span> <span class="faint small">${x.failed.length ? `fails ${esc(checkNames(x.failed))}` : "passes the four path checks"}</span>
        ${x.detail ? `<div class="faint small">${esc(plainIds(x.detail))}</div>` : ""}</div></li>`).join("")}</ul></details>` : "";
  const w = out.gate_written;
  return `<div id="gate-sec">${section(`The ${gt.total} checks · ${gt.passed} passed`, `<p class="gate-head ${cls}">${esc(plainIds(gt.headline))}</p>
    <ul class="checks gate">${rows}</ul>${sweep}
    <p class="faint small">Confirmed means every check passed.${w ? ` Stored with this investigation (${plural(w.tested, "TESTED edge")}).` : ""}</p>`,
    `<span class="label ${cls}">${esc(gt.verdict_label)}</span>`, "gate")}</div>`;
}

/** Each service once, with how many of its alerts when more than one: "checkout, payments (2 alerts)". */
const svcs = (alerts) => {
  const n = {};
  alerts.forEach((c) => { n[c.service] = (n[c.service] || 0) + 1; });
  return Object.entries(n).map(([s, k]) => `<span class="mono">${esc(s)}</span>${k > 1 ? ` (${k} alerts)` : ""}`).join(", ");
};
/** What the fix was proved to do on a copy of the graph, before anyone approved it. */
function proofHtml(a) {
  const p = a.preview;
  if (!p) return "";
  const cls = p.verdict === "resolves" ? "ok" : p.verdict === "partial" ? "warn" : "bad";
  const word = { resolves: "proved on a copy of the graph: clears it", partial: "proved on a copy: clears part of it", "clears nothing": "proved on a copy: clears nothing" }[p.verdict];
  return `<div class="fixproof ${cls}"><div class="label ${cls}">${esc(word)}</div>
    ${p.incidents.map((i) => `<div class="small"><b class="mono">${esc(i.incident)}</b>
      ${i.clears.length ? `clears ${svcs(i.clears)}` : "clears nothing"}${i.leaves.length ? ` · leaves ${svcs(i.leaves)}${i.then_explained_by ? ` (then explained by ${esc(i.then_explained_by)})` : ""}` : ""}
      ${i.elsewhere?.length ? `<div class="faint tiny">other faults below it stay with their own incidents: ${i.elsewhere.map((o) => `${esc(o.label)}${o.incidents.length ? ` (${o.incidents.map(esc).join(", ")})` : ""}`).join("; ")}</div>` : ""}</div>`).join("")}
</div>`;
}

/** Each chain of CAUSED_BY links, from the top alert down to the change (or silent failure) it started at. The
 *  chain that reaches the symptom comes first; branches stop where they join an alert already shown. */
function chains(r) {
  const links = r?.reasoning?.chain?.links || [];
  const byFrom = new Map(links.map((l) => [l.from, l]));
  const pointed = new Set(links.filter((l) => l.to_label === "Alert").map((l) => l.to));
  const walk = (l, shown) => { const out = []; while (l && !shown.has(l.from)) { shown.add(l.from); out.push(l); l = l.to_label === "Alert" ? byFrom.get(l.to) : null; } return { links: out, joins: l?.from_service || null }; };
  const sym = r?.incident?.symptom;
  const tops = links.filter((l) => !pointed.has(l.from)).sort((a, b) => (b.from_service === sym) - (a.from_service === sym) || a.from.localeCompare(b.from));
  const shown = new Set();
  return tops.map((t) => walk(t, shown)).filter((c) => c.links.length);
}

function chainHtml(r, out) {
  const cs = chains(r);
  if (!cs.length) return "";
  const alerts = new Map((r.alerts || []).map((a) => [a.id, a]));
  const top = r.suspects[0];
  const changes = new Map((r.suspects || []).filter((s) => s.change).map((s) => [s.change.id, s.change]));
  const node = (svc, id, sig, at) => `<li class="cnode"><button class="svc-inline mono" data-svc="${esc(svc)}">${esc(svc)}</button>
    <span class="small">${esc(sig || "")}</span><span class="faint mono tiny">${id ? esc(id) : ""}${at ? ` · ${hhmm(at).slice(0, 5)}` : ""}</span></li>`;
  const link = (l) => `<li class="clink ${l.confidence >= 0.7 ? "" : "weak"}"><span>↓ caused by</span>
    <span class="num faint">${l.lag_s >= 0 ? `${l.lag_s} s earlier` : `${-l.lag_s} s later (out of order)`} · ${Math.round(100 * l.confidence)}%${l.direct ? "" : ` · via ${esc(l.via.join(", ") || "silent hops")}`}</span></li>`;
  const root = (l) => l.to_label === "Change"
    ? `<li class="cnode root"><b class="mono">${esc(l.to)}</b> <span class="small">${esc(changes.get(l.to)?.summary || "change")}</span></li>`
    : `<li class="cnode root"><b class="mono">${esc(l.to)}</b> <span class="small">failed on its own: nothing changed on or under it</span></li>`;
  const body = cs.map((c, i) => {
    const rows = c.links.map((l) => { const a = alerts.get(l.from) || {}; return node(l.from_service, l.from, a.signal, a.at) + link(l); }).join("");
    const end = c.links[c.links.length - 1];
    return `<ol class="cchain ${i ? "branch" : ""}">${i ? `<li class="label faint">${end.to_label === "Alert" ? "branch" : "independent fault"}</li>` : ""}${rows}${end.to_label === "Alert"
      ? `<li class="cnode"><span class="faint small">joins the chain at</span> <span class="mono">${esc(c.joins || end.to_service)}</span></li>` : root(end)}</ol>`;
  }).join("");
  const n = r.reasoning.chain.links.length;
  const stored = out.reasoning_written;
  const symAlert = cs[0].links[0];
  return section(`Causal chain · how ${esc(top.service)} reached ${esc(r.incident.symptom)}`, `${body}
    <p class="faint small">Topology decides which links are possible (a failure climbs from callee to caller); alert timing picks among them and sets each link's confidence.</p>
    ${stored ? `<p class="small">Stored as ${plural(stored.causal_links, "CAUSED_BY edge")}. <button class="link" id="ask-why" data-alert="${esc(symAlert.from)}">Ask the graph why ${esc(symAlert.from)} fired</button></p><div id="why-out"></div>`
      : `<p class="faint small">${plural(n, "link")} inferred. Running the agents writes them to the graph as CAUSED_BY edges you can query.</p>`}`, "", "causal");
}

async function askWhy(id) {
  const box = $("#why-out");
  box.innerHTML = loading("Walking CAUSED_BY");
  try {
    const w = await tapi(`/alerts/${encodeURIComponent(id)}/why`);
    box.innerHTML = `<p class="small">${w.chain.map((x) => `${esc(x.alert)} on <b>${esc(x.service)}</b>`).join(" ← ")} ← <b>${esc(w.root?.id || "?")}</b> ${w.root?.summary ? `<span class="faint">${esc(w.root.summary)}</span>` : ""}</p>${queries(w.traces, 2)}`;
  } catch (e) { box.innerHTML = `<p class="small warn">${esc(e.message)}</p>`; }
}

/** The argument: every hypothesis the judge scored, with what backs it and what undercuts it. */
function argumentHtml(r, out) {
  const hs = r?.reasoning?.hypotheses || [];
  if (!hs.length) return "";
  const ev = (e, ok) => `<li class="${ok ? "ok" : "no"}"><span>${ok ? "✓" : "✗"}</span><div>${esc(e.text)}${e.weight != null ? ` <span class="num faint">+${e.weight.toFixed(2)}</span>` : ""}${e.cites?.length ? `<div class="mono tiny faint">cites ${e.cites.slice(0, 6).map((c) => esc(c.id)).join(", ")}${e.cites.length > 6 ? ` +${e.cites.length - 6}` : ""}</div>` : ""}</div></li>`;
  const card = (h) => {
    const items = h.status === "standing" ? [...h.supports.map((e) => ev(e, true)), ...h.contradicts.map((e) => ev(e, false))]
      : [...h.contradicts.map((e) => ev(e, false)), ...h.supports.map((e) => ev(e, true))];
    const head = `<span class="label hs-${esc(h.status.replace(" ", "-"))}">${esc(h.status)}</span> <b class="mono">${esc(h.label)}</b> <span class="faint small">${esc(h.service)}</span>
      <span class="num">${h.score.toFixed(2)}</span><span class="faint small">${h.supports.length} for · ${h.contradicts.length} against</span>
      <span class="fb"><button class="link" data-fb="not_cause" data-target="${esc(h.label)}" title="Rule this out for this incident; the model learns from it">not the cause</button>
      <button class="link" data-fb="confirmed" data-target="${esc(h.label)}">confirm</button></span>`;
    return h.status === "standing" ? `<div class="hyp standing"><div class="hyp-head">${head}</div><ul class="checks">${items.join("")}</ul></div>`
      : `<details class="hyp"><summary class="hyp-head">${head}</summary><ul class="checks">${items.join("")}</ul></details>`;
  };
  const w = out.reasoning_written;
  return section(`The argument · ${plural(hs.length, "hypothesis", "hypotheses")}`, hs.map(card).join("")
    + `<p class="faint small">The skeptic's checks run against every hypothesis, so each rejected one says why it lost. ${w
      ? `Stored as ${w.hypotheses} Hypothesis and ${w.evidence} Evidence nodes with ${w.citations} CITES edges.` : "Running the agents stores it in the graph."}</p>`, "", "argument");
}

function facts(r, top) {
  const c = top.change;
  const owner = top.owner || {};
  const act_ = top.recommended_action || {};
  const rows = [
    ["Reached via", chain(top.path, true)],
    top.host ? ["Shared host", `<b>${esc(top.host.node)}</b> (${esc(top.host.zone)}) runs ${top.host.services.map((x) => `<button class="svc-inline" data-svc="${esc(x)}">${esc(x)}</button>`).join(" and ")}, which failed ${top.host.spread_min} min apart <span class="faint">with nothing else in common</span>`]
    : [c ? "Change" : "Failed first", c ? `<b>${esc(c.id)}</b> · ${esc(c.kind)} · ${esc(c.summary)}${c.author ? ` <span class="faint">by ${esc(c.author)}, ${top.minutes_before} min before</span>` : ""}`
      : `<b>${esc(top.service)}</b> <span class="faint">alerted ${top.minutes_before} min before the incident, no change on or under it</span>`],
    ["Spread", top.footprint.sequence.map((x) => `${esc(x.service)} <span class="faint">${hhmm(x.at).slice(0, 5)}</span>`).join(" → ") + (top.footprint.in_order ? ` <span class="ok">in order</span>` : ` <span class="warn">out of order</span>`)],
    ["Explains", `${top.footprint.explained.length} of ${top.footprint.observed} alerting services`],
    ["Fix", esc(act_.summary || "") + (act_.track_record ? `<div class="small ${act_.track_record.failed ? "warn" : "ok"}">${esc(act_.track_record.note)}</div>` : "")],
    ["Owners", `${esc(owner.team || "")}${owner.on_call ? ` · on call <b>${esc(owner.on_call.name)}</b>` : ""}`],
    ["Score", `<span class="num">${top.score.toFixed(2)}</span> · margin ${r.margin != null ? r.margin.toFixed(2) : "?"} over #2`],
  ];
  return `<dl class="facts">${rows.map(([k, v]) => `<dt class="label">${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
}

function impactHtml(r) {
  const im = r?.impact;
  if (!im) return "";
  if (!im.blocks.length) return section(`Blast radius · ${esc(im.service)}`, `<p class="faint small">Nothing calls ${esc(im.service)}, so a failure there reaches no other service.</p>`);
  const blocks = im.blocks.map((b) => `
    <div class="block">
      <div class="block-head"><button class="svc serif" data-svc="${esc(b.service)}">${esc(b.service)}</button>
        ${b.exposed ? `<span class="label warn">▲ internet-facing</span>` : ""}
        ${b.alerting ? `<span class="label hotl">● alerting now</span>` : `<span class="label faint">quiet</span>`}</div>
      <dl class="facts tight">
        <dt class="label">Reached via</dt><dd>${chain(b.path, false)}</dd>
        <dt class="label">Distance</dt><dd>${plural(b.hops, "hop")} above ${esc(im.service)} · tier ${esc(b.tier)}</dd>
        <dt class="label">Owners</dt><dd>${esc(b.team)}${b.on_call ? ` · on call ${esc(b.on_call)}` : ""}${b.on_call_then && b.on_call_then !== b.on_call ? ` <span class="faint">(${esc(b.on_call_then)} was on call when it started)</span>` : ""}</dd>
        <dt class="label">Callers</dt><dd>${b.callers} upstream</dd>
      </dl>
    </div>`).join("");
  return journeysHtml(im) + section(`Blast radius · ${plural(im.affected, "service")} reached`, blocks,
    `<span class="label ${im.exposed ? "warn" : "faint"}">${im.exposed} internet-facing</span>`);
}

function journeysHtml(im) {
  const js = im.journeys || [];
  if (!js.length) return "";
  return section(`User journeys hit · ${js.length}`, `<ul class="journeys">${js.slice(0, 8).map((j) => `<li>
      <div><b>${esc(j.journey)}</b> <span class="num faint">${j.rps} req/s</span>${j.slo ? ` <span class="label faint">SLO ${(100 * j.slo).toFixed(j.slo >= 0.999 ? 2 : 1)}%</span>` : ""}</div>
      ${j.burned_share != null ? `<div class="meter ${j.burned_share >= 1 ? "bad-meter" : j.burned_share >= 0.5 ? "warn-meter" : "ok-meter"}"><i style="width:${Math.min(100, Math.round(100 * j.burned_share))}%"></i></div>
        <div class="tiny faint">${j.burned_min} of ${j.budget_min} min of the 30-day error budget, if every request failed since it started</div>` : `<div class="tiny faint">needs ${esc(j.hit.join(", "))} · ${j.uses} services in all${j.source === "traces" ? " · from the traces" : ""}</div>`}
    </li>`).join("")}</ul>`, `<span class="label faint">${esc(im.service)} failing</span>`);
}

function timelineHtml(t, r) {
  if (!t || (!t.alerts.length && !t.changes.length)) return "";
  const lead = r?.suspects?.[0];
  const items = [
    ...t.changes.map((c) => ({ at: c.at, html: `<span class="tl-kind label">${esc(c.kind)}</span><span><b>${esc(c.id)}</b> ${esc(c.summary)}</span>`, cls: lead?.change?.id === c.id ? "lead" : "chg" })),
    ...t.alerts.map((a) => ({ at: a.at, html: `<span class="tl-kind label">alert</span><span><button class="svc-inline" data-svc="${esc(a.service)}">${esc(a.service)}</button> ${esc(a.signal)}${a.cleared_at ? ` <span class="ok small">cleared ${hhmm(a.cleared_at).slice(0, 5)}</span>` : ""}</span>${a.series ? spark(a.series, { onset: a.offset }) : ""}`, cls: lead?.service === a.service ? "lead" : "" })),
  ].sort((a, b) => a.at - b.at);
  const real = t.alerts.some((a) => a.series);
  return section(`Timeline · ${plural(t.alerts.length, "alert")}, ${plural(t.changes.length, "change")}`,
    `<ol class="timeline">${items.map((x) => `<li class="${x.cls}"><span class="num">${hhmm(x.at).slice(0, 5)}</span>${x.html}</li>`).join("")}</ol>
     ${real ? `<p class="faint small">Real telemetry from RCAEval. Each line is the robust z-score of the metric that fired; dashed: the detector's threshold (z = 5 for 30 s); faint line: when the fault was injected.</p>` : ""}`);
}

function skeptic(sk) {
  if (!sk.rounds?.length) return `<p class="faint small">Nothing to challenge: no suspect explains these alerts yet.</p>`;
  const last = sk.rounds[sk.rounds.length - 1];
  const handed = sk.rounds.filter((x) => x.handed_to).map((x) => `${esc(x.leader)} → ${esc(x.handed_to)}`);
  return `${handed.length ? `<p class="small">Handed over: ${handed.join(", ")}</p>` : ""}
    <ul class="checks">${last.checks.map((c) => `<li class="${c.passed ? "ok" : "no"}"><span>${c.passed ? "✓" : "✗"}</span><div>${esc(c.check)}<div class="faint small">${esc(c.detail)}</div></div></li>`).join("")}</ul>`;
}

function groupsHtml(r) {
  const gs = r?.alert_groups || [];
  if (gs.length < 2) return "";
  return section(`Alert groups · weakly connected components`, `<p class="small">${gs.length} separate groups, so ${gs.length} separate problems.</p>
    ${gs.map((g, i) => `<div class="group"><span class="label">group ${i + 1}</span> ${chain(g.services)} <span class="faint small">first: ${esc(g.first_to_alert)}</span></div>`).join("")}`, "", "groups");
}

function othersHtml(r) {
  if (!r?.other_faults?.length) return "";
  return section(`Other faults active below ${esc(r.incident.symptom)}`, r.other_faults.map((o) =>
    `<div class="other"><b>${esc((o.change || {}).id || o.service)}</b>${o.change ? "" : " (no change)"} explains ${esc(o.explains.join(", "))}${o.incidents.length ? ` · ${o.incidents.map((i) => `<button class="linkbtn" data-inc="${esc(i.id)}">${esc(i.id)}</button>`).join(" ")}` : ""}</div>`).join(""), "", "others");
}

function precedentHtml(r, top) {
  const prec = top?.precedents || [];
  const hits = (r?.memory_hits || []).filter((h) => h.kind === "lesson" || h.kind === "incident").slice(0, 3);
  const experts = (r?.experts || []).slice(0, 3);
  if (!prec.length && !hits.length && !experts.length) return "";
  return section("Memory · precedent", `
    ${prec.map((p) => `<div class="prec"><div class="prec-head"><button class="linkbtn mono">${esc(p.incident)}</button> <b>${esc(p.cause_kind)}</b> on ${esc(top.service)} <span class="faint">${ago(p.started)}</span></div>
      <div class="small">${esc(p.cause)} · fixed: ${esc(p.fix_summary || p.fix || "")}</div>${p.lesson ? `<div class="lesson">${esc(p.lesson)}</div>` : ""}</div>`).join("")}
    ${hits.map((h) => `<div class="prec"><div class="prec-head"><span class="label">full-text</span> ${esc(h.ref)}</div><div class="small">${esc(h.text)}</div></div>`).join("")}
    ${experts.length ? `<div class="experts"><span class="label">who knows ${esc(top?.service || "")}</span> ${experts.map((e) => `<span>${esc(e.name)} <span class="faint num">${e.score}</span></span>`).join(" · ")}</div>` : ""}`);
}

function dropped(out) {
  const cc = out.claim_check;
  if (!cc || (cc.supported === cc.total && cc.verdict_consistent)) return "";
  return `<div class="dropped"><b>Not backed by the graph${out.mode === "claude" ? " (dropped from the evidence)" : ""}</b>${cc.claims.filter((c) => !c.ok).map((c) => `<div>“${esc(c.text)}”: ${esc(c.problems.join("; "))}</div>`).join("")}${cc.verdict_problems.map((p) => `<div>${esc(p)}</div>`).join("")}</div>`;
}

function suspects(r) {
  const names = ["recency", "proximity", "alert_chain", "risk", "precedent", "footprint"];
  const sig = ["alert_chain", "earliness", "precedent", "proximity", "footprint", "unchanged"];
  return `<ol class="suspects">${r.suspects.map((s, i) => {
    const keys = s.type === "change" ? names : sig;
    return `<li class="sus${i === 0 ? " lead" : ""}">
      <div class="sus-head"><span class="score num">${s.score.toFixed(2)}</span>
        ${s.change ? `<span><b>${esc(s.change.id)}</b> ${esc(s.change.kind)} on ${esc(s.service)}</span>` : `<span><b>${esc(s.service)}</b> alerting, no change</span>`}</div>
      ${s.change ? `<div class="faint sus-sum">${esc(s.change.summary)}</div>` : ""}
      <div class="bars">${keys.map((k) => `<div class="fbar" title="${k} ${s.factors[k]}"><span class="factor"><i style="width:${Math.round(100 * (s.factors[k] || 0))}%"></i></span><span class="blabel">${k.replace("_", " ")}</span></div>`).join("")}</div>
      <div class="fp">explains ${s.footprint.explained.length} of ${s.footprint.observed} alerting${s.footprint.in_order ? ", in order" : ", out of order"} · ${chain(s.path)}</div>
      ${s.also_explains?.length ? `<div class="linked">also explains ${s.also_explains.map((o) => esc(o.id)).join(", ")}</div>` : ""}
    </li>`;
  }).join("")}</ol>
  ${r.ruled_out.length ? `<p class="faint small">Off the dependency path, so ruled out: ${r.ruled_out.map((c) => `${esc(c.id)} (${esc(c.service)})`).join(", ")}</p>` : ""}
  ${r.unlinked?.length ? `<p class="small warn">Not ruled out, not proven: ${r.unlinked.map((u) => `${u.changes.length ? `${u.changes.map(esc).join(", ")} on ` : ""}<b>${esc(u.service)}</b>`).join("; ")} started failing before ${esc(r.incident.symptom)} with no CALLS link to it. Check the topology.</p>` : ""}`;
}

function stepsHtml(steps) {
  let role = null, i = 0;
  const out = [];
  for (const s of steps) {
    if (s.role && s.role !== role) {
      role = s.role;
      out.push(`<li class="rolehead"><span class="role ${esc(role)}">${esc(role)} agent</span><span class="faint small">${ROLE_NOTE[role] || ""}</span></li>`);
    }
    out.push(stepRow(s, i++));
  }
  return `<ol class="steps" id="steps">${out.join("")}</ol>`;
}

/* ---------- fixes: proposals wait for a person ---------- */
function actionsShell() {
  return `<div id="actions"></div>`;
}

/** Where an executed fix was applied: in Flagsmith for a flag on the linked tenant, otherwise the simulated system. */
function appliedWhere(a) {
  const fs = state.health?.flagsmith;
  if (a.kind !== "disable_flag" || !fs?.linked || fs.tenant !== state.tenant) return " · applied to the simulated system";
  return fs.read_only ? " · read-only: the change is made in Flagsmith by a person" : " · applied in Flagsmith";
}

function approveNote(a) {
  const fs = state.health?.flagsmith;
  if (a.kind === "disable_flag" && fs?.linked && fs.tenant === state.tenant) {
    return fs.read_only
      ? "Read-only: approving changes nothing. Hypocenter tells you exactly what to change in Flagsmith, sees the change when you make it, and checks it landed and worked (the alerts)."
      : "Approving changes the flag in Flagsmith (only the guilty variant, when an experiment serves it), then checks what users are served and whether the alerts clear. Two people approving at once still run it once.";
  }
  return "Approving opens it as a change request in the simulated system only, then checks it twice from the graph: did it land (the deployer's report) and did it work (the alerts). Two people approving at once still run it once.";
}

export function renderActions(inc) {
  const box = $("#actions");
  if (!box) return;
  // A test still waiting for approval comes first: it is the step offered before the fix.
  const acts = [...(inc.actions || [])].sort((a, b) =>
    (b.kind === "diagnostic_split" && b.status === "proposed") - (a.kind === "diagnostic_split" && a.status === "proposed"));
  const executed = acts.some((a) => a.status === "executed");
  const f = state.last?.mode !== "preview" ? state.last?.findings : null;
  const pending = acts.some((a) => a.status === "proposed");
  box.innerHTML = `
    ${acts.length ? section("Proposed fixes", acts.map((a) => a.kind === "diagnostic_split" ? diagHtml(a) : `<div class="action ${esc(a.status)}">
        <div class="ak label">${esc(a.id)} · ${esc(a.kind)} · ${esc(a.target)}${(a.covers || []).length > 1 ? ` · covers ${a.covers.map(esc).join(", ")}` : ""}</div>
        <div class="s">${esc(a.summary)}</div>${scopeHtml(a)}${a.status === "proposed" ? recordFor(a) : ""}${a.status === "proposed" ? planHtml(a) : ""}${proofHtml(a)}
        ${a.status === "proposed" ? `<div class="btns"><button class="btn solid hot" data-a="${esc(a.id)}" data-ok="1">${a.kind === "restore_flag" ? "Approve undo" : "Approve fix"}</button><button class="btn quiet" data-a="${esc(a.id)}" data-ok="0">Reject</button></div>
            <p class="small bad" data-err="${esc(a.id)}" hidden></p>
            <p class="faint small">${a.kind === "restore_flag" ? "Approving puts the flag back in Flagsmith exactly as it was before the fix, then checks what users are served. The incident opens again." : approveNote(a)}</p>`
          : `<div class="done">${esc(a.status)} by ${esc(a.decided_by || "?")}${a.status === "executed" ? appliedWhere(a) : ""}</div>
            ${a.standing ? `<div class="small ok">Approved under standing approval ${esc(a.standing)}: the owner was told, nobody was paged.</div>` : ""}
            ${crHtml(a.change_request)}
            ${a.applied ? `<div class="verify ${a.applied === "APPLIED" ? "ok" : a.applied === "NOT_APPLIED" ? "no" : "wait"}">${a.applied === "APPLIED" ? "✓" : a.applied === "NOT_APPLIED" ? "✗" : "…"} Landed (${esc(a.applied)}): ${esc(a.applied_detail)}</div>` : ""}
            ${a.verified === true ? `<div class="verify ok">✓ Worked: ${esc(a.verification)}</div>` : a.verified === false ? `<div class="verify no">✗ Did not work: ${esc(a.verification)}. The incident is open again.</div>` : a.verification ? `<div class="verify wait">… ${esc(a.verification)}</div>` : ""}
            ${undoHtml(a, acts)}`}
      </div>`).join(""), pending ? `<span class="label warn">needs your approval</span>` : "")
      : inc.status !== "resolved" ? section("Proposed fixes", `<p class="faint small">The responder agent proposes the fix. Run the agents to get one.</p>`) : ""}
    ${inc.status !== "resolved" && (executed || f) ? section("Close it and teach the graph", `
      <textarea id="lesson">${esc(f ? (f.change_id ? `${f.change_id} on ${f.root_cause_service} caused this. ` : `Infrastructure failure on ${f.root_cause_service}. `) : "")}</textarea>
      <div class="go-row"><button id="resolve" class="btn solid">Resolve and remember</button><span class="faint small">Writes ROOT_CAUSE and a Lesson. The next similar incident cites it.</span></div>`)
    : inc.status === "resolved" ? section("Resolved", `<p class="faint small">This incident is in the agents' memory now.</p>`) : ""}`;
  $$("button[data-widen]", box).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    await tapi(`/actions/${b.dataset.widen}/widen`, { method: "POST" });
    renderActions(await tapi(`/incidents/${inc.id}`));
  }));
  $$("button[data-undo]", box).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await tapi(`/actions/${b.dataset.undo}/undo`, { method: "POST", body: JSON.stringify({ who: "you" }) }); }
    catch (e) { b.insertAdjacentHTML("afterend", `<p class="small bad">${esc(e.message)}</p>`); return; }
    renderActions(await tapi(`/incidents/${inc.id}`));
  }));
  // a diagnostic running: look again when its window ends, so the result appears by itself
  clearTimeout(window.__diagT);
  const running = acts.find((a) => a.kind === "diagnostic_split" && a.status === "executed" && a.diag?.applied && !a.diag?.result);
  if (running) {
    const wait = Math.max(5, Math.min(30, (running.diag.until - Date.now() / 1000) + 8));
    window.__diagT = setTimeout(async () => {
      if (state.selected !== inc.id) return;
      const fresh = await tapi(`/incidents/${inc.id}`);
      if (fresh.actions?.some((x) => x.diag?.result) || fresh.actions?.length !== acts.length) openIncident(inc.id);
      else renderActions(fresh);
    }, wait * 1000);
  }
  $$("button[data-a]", box).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    // Applying takes a few seconds (Flagsmith is changed, then sampled): say what's happening where the person clicked.
    const kind = acts.find((x) => x.id === b.dataset.a)?.kind;
    b.setAttribute("aria-busy", "true");
    b.classList.add("busy");
    b.textContent = b.dataset.ok !== "1" ? "Rejecting…"
      : kind === "diagnostic_split" ? "Turning it off for half, in Flagsmith…"
      : kind === "disable_flag" || kind === "restore_flag" ? "Changing it in Flagsmith, then checking what users get…"
      : "Applying…";
    try {
      await tapi(`/actions/${b.dataset.a}`, { method: "POST", body: JSON.stringify({ approve: b.dataset.ok === "1", who: "you" }) });
    } catch (e) {       // refused: shown where the person clicked (Flagsmith changed since the proposal, already decided...)
      renderActions(await tapi(`/incidents/${inc.id}`));
      const err = $(`[data-err="${CSS.escape(b.dataset.a)}"]`);
      if (err) { err.textContent = e.message; err.hidden = false; }
      return;
    }
    renderActions(await tapi(`/incidents/${inc.id}`));
    loadFlagsmithCard(inc.id);
    loadAffected(inc.id);
    act.refreshBoard?.();
  }));
  const rb = $("#resolve");
  if (rb) rb.addEventListener("click", async () => {
    rb.disabled = true;
    // The cause: this view's verdict, else the change the executed fix reverted, else the last investigation's.
    const fixed = acts.find((a) => a.status === "executed" && a.change_id);
    const last = inc.investigations?.[0];
    const changeId = f?.change_id || fixed?.change_id || last?.top_change || null;
    const body = { lesson: $("#lesson").value.trim() || "Resolved.", change_id: changeId,
      cause_service: changeId ? null : (f?.root_cause_service || last?.top_service || null) };
    await tapi(`/incidents/${inc.id}/resolve`, { method: "POST", body: JSON.stringify(body) });
    renderActions(await tapi(`/incidents/${inc.id}`));
    loadFlagsmithCard(inc.id);
    act.refreshBoard?.();
  });
}

/** The diagnostic split (faultline/diagnostic.py): a test beside the fix, for a flag no experiment has measured. */
function diagHtml(a) {
  const d = a.diag || {}, r = d.result;
  const clock = (t) => new Date(t * 1000).toISOString().slice(11, 19) + " UTC";
  let body;
  if (a.status === "proposed") {
    body = `<p class="small">${esc(a.reason)}</p>
      <div class="btns"><button class="btn solid" data-a="${esc(a.id)}" data-ok="1">Run the test</button><button class="btn quiet" data-a="${esc(a.id)}" data-ok="0">Skip</button></div>
      <p class="small bad" data-err="${esc(a.id)}" hidden></p>
      <p class="faint small">Approving turns the flag off for a random half of users only, in Flagsmith (a percentage split), and measures the error rate before and during it. It never turns the flag off for everyone: that stays the fix's job, and yours to approve.</p>`;
  } else if (a.status === "rejected") {
    body = `<div class="done">skipped by ${esc(a.decided_by || "?")}</div>`;
  } else if (!r) {
    const left = d.until ? Math.max(0, Math.round(d.until - Date.now() / 1000)) : null;
    const off = d.served ? Object.entries(d.served).map(([k, n]) => `${n} ${esc(k)}`).join(", ") : "";
    body = d.applied ? `<div class="verify wait">… Running: ${off ? `of the sampled users, ${off}` : "split applied"}. Measuring until ${clock(d.until)}${left != null ? ` (${Math.ceil(left / 60)} min)` : ""}.</div>`
      : `<div class="verify no">✗ The split didn't land: ${esc(d.reason || a.applied_detail || "")}</div>`;
  } else {
    const cls = r.verdict === "worse" ? "no" : r.verdict === "no_difference" ? "ok" : "wait";
    const word = r.verdict === "worse" ? "Convicted" : r.verdict === "no_difference" ? "Cleared" : "Not enough to say";
    body = `<div class="verify ${cls}"><b>${word}.</b> ${esc(a.verification || "")}</div>`;
  }
  return `<div class="action diag ${esc(a.status)}">
    <div class="ak label">${esc(a.id)} · diagnostic split · ${esc(a.target)}</div>
    <div class="s">${esc(a.summary)}</div>${body}</div>`;
}

/** What approving changes in Flagsmith, exactly, on the state it was proposed on, and the exact way back. */
function planHtml(a) {
  const p = a.plan;
  if (!p) return "";
  return `<div class="plan small"><div><b>In Flagsmith, approving will:</b> ${p.change.map(esc).join("; ")}</div>
    <div class="faint">Proposed on: ${esc(p.on)} (fingerprint ${esc(p.fingerprint)}). If Flagsmith changes before you approve, the approval is refused and this plan is redone.</div>
    <div><b>Undo:</b> ${p.undo.map(esc).join("; ")}</div>${cliHtml(p.cli)}</div>`;
}

/** The same change by hand, with the Flagsmith CLI: no key written out (it comes from connect.env). */
function cliHtml(c) {
  if (!c || !(c.change.length || c.undo.length)) return "";
  const block = (lines) => `<pre class="mono tiny">${lines.map(esc).join("\n")}</pre>`;
  return `<details class="cli"><summary class="small">The same with the Flagsmith CLI</summary>
    ${block(c.setup)}${c.change.length ? `<div class="tiny faint">the fix</div>${block(c.change)}` : `<div class="tiny faint">the fix: made through Flagsmith's API (the segment and its override)</div>`}
    ${c.undo.length ? `<div class="tiny faint">the undo</div>${block(c.undo)}` : ""}</details>`;
}

/** An executed flag fix can be undone: the flag put back as it was, after a person approves. */
function undoHtml(a, acts) {
  if (a.kind !== "disable_flag" || !a.undoable) return "";
  if (a.undone_by) return `<div class="small faint">Undone by ${esc(a.undone_by)}.</div>`;
  if (acts.some((x) => x.restores === a.id && x.status === "proposed")) return "";
  const lead = a.verified === false ? "The fix didn't clear the alerts. If this flag wasn't it, put it back:" : "Was it the wrong flag?";
  return `<div class="btns"><span class="small faint">${lead}</span> <button class="btn quiet" data-undo="${esc(a.id)}">Undo this fix</button></div>`;
}

/** A flag fix for one segment only: why, how many keep the new version, and the way back to a fix for everyone. */
function scopeHtml(a) {
  const sc = a.segment;
  if (!sc) return "";
  return `<div class="fix-scope small"><b>Only ${esc(sc.trait)} = ${esc(sc.value)}.</b> ${esc(sc.why)}
    ${a.status === "proposed" ? `<div class="btns"><button class="btn quiet" data-widen="${esc(a.id)}">Turn it off for everyone instead</button></div>` : ""}</div>`;
}

/** The approved fix as the change a team would merge: branch, diff, and why. Checked twice afterwards: did it land
 *  (the deployer's report) and did it work (the alerts). */
function crHtml(cr) {
  if (!cr) return "";
  return `<details class="crq"><summary class="small"><b class="mono">${esc(cr.id)}</b> ${esc(cr.title)} <span class="mono faint">${esc(cr.branch)}</span></summary>
    <pre class="cypher">${esc(cr.diff)}</pre><div class="faint small">${esc(cr.body)}</div></details>`;
}

function recordFor(a) {
  const rec = (state.last?.ranking?.suspects || []).map((s) => s.recommended_action).find((r) => r && r.kind === a.kind && r.target === a.target)?.track_record;
  return rec ? `<div class="small ${rec.failed ? "warn" : "ok"} rec">${esc(rec.note)}</div>` : "";
}
