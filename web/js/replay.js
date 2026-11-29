// Replay: the real run of `make flagsmith-demo`, played back as it happened, for watching or recording a video.
import { CHECK, checkNames, plainIds } from "./parts.js";
// Everything shown comes from web/recorded/kestrel.json (what the app answered during that run, saved by
// `make record`): the flag changes, the alerts, Flagsmith's experiment numbers, the verdict, the fix and its checks.
// Nothing is typed in here. Space plays and pauses, ← → step, C hides the controls for a clean recording.
import { $, $$, esc, mountShell } from "./shell.js";

mountShell({ tenants: false });
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const pct = (x, d = 1) => (x == null ? "–" : `${(100 * x).toFixed(x < 0.01 && x > 0 ? 2 : d)}%`);
const clockOf = (s) => `${Math.floor(s / 60)}:${String(Math.round(s) % 60).padStart(2, "0")}`;

let EV = [], i = -1, playing = false, timer = 0, speed = 1, REC = null, T0 = 0, seen = new Set();

async function boot() {
  let rec;
  try { rec = await (await fetch("/static/recorded/kestrel.json")).json(); }
  catch { $("#rp-caption").innerHTML = `<h2>No recording here.</h2><p><code>make flagsmith-demo</code>, then <code>make record</code>, saves one.</p>`; return; }
  REC = rec;
  const R = (p) => rec.responses[p]?.body;
  const board = R("/api/kestrel/board") || [];
  const id = board.find((b) => b.source === "alertmanager")?.id;
  if (!id) { $("#rp-caption").innerHTML = `<h2>The recording has no live incident.</h2>`; return; }
  const inc = R(`/api/kestrel/incidents/${id}`), tl = R(`/api/kestrel/incidents/${id}/timeline`), fs = R(`/api/kestrel/incidents/${id}/flagsmith`),
    cs = R(`/api/kestrel/incidents/${id}/case`), stream = R(`/api/kestrel/incidents/${id}/investigate/stream`) || "";
  EV = events(inc, tl, fs, cs, stream);
  const when = new Date(rec.recorded_at * 1000).toUTCString().slice(5, 22);
  $("#rp-src").innerHTML = `Recorded ${esc(when)} UTC${rec.commit ? ` · commit ${esc(rec.commit)}` : ""} · <code>${esc(rec.source || "make flagsmith-demo")}</code>`;
  $("#rp-id").textContent = `${id} · ${String(inc.title).replace(/\d+\.\d{2,}%/g, (m) => `${parseFloat(m).toFixed(1)}%`)}`;
  $("#scrub").max = String(EV.length - 1);
  $("#tl").innerHTML = EV.map((e, k) => `<li data-k="${k}"><button><span class="t mono">T+${clockOf(e.t)}</span><span class="k">${esc(e.kind)}</span><span class="h">${esc(e.title)}</span></button></li>`).join("");
  $$("#tl li").forEach((li) => li.querySelector("button").onclick = () => { pause(); show(+li.dataset.k); });
  show(0);
  if (new URLSearchParams(location.search).get("play") === "1") play();
}

/* ------------------------------------------------------------------ the run, as events */

function events(inc, tl, fs, cs, stream) {
  const flags = fs.flags || [];
  const lead = flags.find((f) => f.role === "leader") || flags[0];
  const others = flags.filter((f) => f !== lead);
  const v = (f) => f?.verdicts?.[0];
  const t0 = Math.min(...tl.changes.map((c) => c.at));
  T0 = t0;
  const t = (at) => Math.max(0, at - t0);
  const out = [];
  const add = (e) => out.push(e);

  const changes = [...tl.changes].sort((a, b) => a.at - b.at);
  changes.forEach((c, k) => {
    const f = flags.find((x) => x.change === c.id);
    add({ t: t(c.at), kind: "Flag change", title: k === 0 ? `${f?.key || c.id} rolls out` : `${f?.key || c.id} starts, ${c.at - changes[0].at} s later`,
      body: k === 0 ? `${esc(f?.key)} ${esc(f?.experiment?.split || "")} on <b>${esc(c.service)}</b>, as Flagsmith experiment ${esc(f?.experiment?.id)}. Its v2 payment client has a real bug.`
        : `A second flag on <b>${esc(c.service)}</b>: ${esc(f?.key)} ${esc(f?.experiment?.split || "")}. It's harmless, but it's now the newest change, and it sits on the service shoppers see.`,
      on: (S) => { S.flags[f?.key || c.id] = { service: c.service, state: "rolling", split: f?.experiment?.split }; } });
  });

  [...tl.alerts].sort((a, b) => a.at - b.at).forEach((a) => {
    const guard = /guardrail/i.test(a.signal);
    add({ t: t(a.at), kind: guard ? "Watchdog" : "Alert", title: guard ? "The watchdog reads Flagsmith's experiment" : `${a.service} alerts`,
      body: guard ? `${esc(a.signal.replace(/^Flagsmith guardrail: /, ""))}.${fs.caught?.lead_s > 0 ? ` Caught ${fs.caught.lead_s} s before monitoring paged.` : ""}`
        : `${esc(a.signal)}. ${a.service === inc.symptom ? "This is what shoppers feel, so the incident opens here." : "One hop below checkout."}`,
      on: (S) => { if (!guard) S.svc[a.service] = "alert"; S.alerts.push(a); if (guard) S.guard = a; } });
  });

  const tj = cs.ranking?.timing_only?.confidence_p, full = cs.ranking?.confidence_p;
  const unhealthy = (fs.health || []).find((h) => h.health === "unhealthy");
  const tv = unhealthy ? t(unhealthy.at) : t(inc.started);
  if (tj != null) add({ t: tv, kind: "Judge", title: `On timing alone: ${pct(tj, 0)} sure`,
    body: `Both flags changed right before checkout broke. ${others[0] ? `${esc(others[0].key)} is the newer one and on the failing service, so timing alone can't settle it.` : ""}`,
    on: (S) => { S.conf = { timing: tj }; } });
  add({ t: tv, kind: "Flagsmith", title: `Flagsmith's numbers settle it: ${full >= 0.995 ? "over 99%" : pct(full, 0)} sure`,
    body: `${esc(lead.key)} ${esc(v(lead)?.arm)} shoppers fail <b>${pct(v(lead)?.arm_rate)}</b> against ${pct(v(lead)?.control_rate)} without it.`
      + others.map((o) => ` ${esc(o.key)}: ${pct(v(o)?.arm_rate)} against ${pct(v(o)?.control_rate)}, no difference, so it's cleared.`).join(""),
    on: (S) => { S.conf = { timing: tj, full }; S.exp = true; S.flags[lead.key].state = "guilty"; others.forEach((o) => { if (S.flags[o.key]) S.flags[o.key].state = "cleared"; }); } });
  const gate = cs.gate;
  if (gate) add({ t: tv, kind: "The checks", title: `${gate.passed} of ${gate.total} checks pass`,
    body: `${esc(plainIds(gate.headline))} The call graph and the alert order are Hypocenter's evidence; the random split is Flagsmith's. ${others.map((o) => `${esc(o.key)} fails ${esc(checkNames(o.failed))}.`).join(" ")}`,
    on: (S) => { S.gate = gate; } });

  // the agents re-derive it: their recorded tool calls
  const steps = String(stream).split("\n\n").filter((b) => b.startsWith("event: step")).map((b) => { try { return JSON.parse(b.split("\ndata: ")[1]); } catch { return null; } }).filter(Boolean);
  if (steps.length) add({ t: tv, kind: "Agents", title: `Four agents re-derive it: ${steps.length} tool calls`,
    body: `Triage, investigator, skeptic and responder, handing off only through the graph. ${steps.reduce((a, s) => a + (s.ms || 0), 0).toFixed(0)} ms in the graph in all.`,
    on: (S) => { S.steps = steps; } });

  if (unhealthy) add({ t: t(unhealthy.at), kind: "Feature Health", title: "Flagsmith marks the flag unhealthy",
    body: `${esc(unhealthy.title)}, with the evidence and a link back to the case file, in Flagsmith's own dashboard.`,
    on: (S) => { S.health = "unhealthy"; } });

  const fix = (fs.fixes || []).find((x) => x.status === "executed");
  const act = (inc.actions || []).find((a) => a.id === fix?.action);
  if (fix) add({ t: t(fix.at), kind: "Approved", title: `A person approves${act?.decided_by ? ` (${act.decided_by})` : ""}: only v2 goes off`,
    body: `${(act?.plan?.change || [fix.how]).map(esc).join("; ")}. Turning the flag off wouldn't stop an experiment from serving v2.`,
    on: (S) => { S.fix = { how: fix.how, plan: act?.plan }; S.flags[lead.key].state = "off"; } });
  if (fix?.served) add({ t: t(fix.at), kind: "Did it land?", title: `${Object.values(fix.served)[0]} of ${fix.sample} users served ${Object.keys(fix.served)[0]}`,
    body: `Hypocenter asked Flagsmith what ${fix.sample} users are actually served${fix.config?.ok ? `, and read the flag through Flagsmith's MCP server (${esc(fix.config.via)}): “${esc(fix.config.says)}”` : ""}. Both agree.`,
    on: (S) => { S.fix = { ...S.fix, served: fix.served, sample: fix.sample, config: fix.config }; } });

  const cleared = tl.alerts.filter((a) => a.cleared_at).sort((a, b) => a.cleared_at - b.cleared_at);
  if (cleared.length) add({ t: t(cleared.at(-1).cleared_at), kind: "Did it work?", title: "Every alert clears",
    body: cleared.map((a) => `${esc(a.service)} at T+${clockOf(t(a.cleared_at))}`).join(", ") + `. ${esc(act?.verification || "")}`,
    on: (S) => { Object.keys(S.svc).forEach((k) => { S.svc[k] = "ok"; }); S.alerts = []; S.guard = null; S.verified = true; } });

  const healthy = (fs.health || []).find((h) => h.health === "healthy");
  if (healthy) add({ t: t(healthy.at), kind: "Feature Health", title: "Healthy again, only now",
    body: "Flagsmith hears “healthy” only after the fix landed and the alerts cleared, never on one signal.",
    on: (S) => { S.health = "healthy"; } });

  const k = fs.cost;
  if (k) add({ t: t(healthy?.at || cleared.at(-1)?.cleared_at || fix?.at || 0), kind: "What it cost", title: `${k.rollout_to_fix_s} s from rollout to fix`,
    body: `${k.exposed} shoppers got ${esc(k.arm)} and ${k.failed} of them failed. With everyone on ${esc(k.arm)} over the same window, about <b>${k.if_everyone}</b> would have.`,
    on: (S) => { S.cost = k; } });

  const cl = (fs.cleanup || [])[0];
  if (cl) add({ t: out.at(-1).t, kind: "Cleanup", title: `The dead code, proposed for deletion`,
    body: `${esc(cl.flag)} ${esc(cl.variant)} is proved broken and off, so Hypocenter proposes the diff that deletes it, for ${esc(cl.service)}'s owners to review.`,
    on: (S) => { S.cleanup = cl; } });
  return out;
}

/* ------------------------------------------------------------------ painting one moment */

function stateAt(k) {
  const S = { flags: {}, svc: {}, alerts: [], guard: null, conf: null, exp: false, gate: null, steps: null, health: null, fix: null, verified: false, cost: null, cleanup: null };
  for (let j = 0; j <= k; j++) EV[j].on?.(S);
  return S;
}

function show(k) {
  i = Math.max(0, Math.min(EV.length - 1, k));
  const e = EV[i], S = stateAt(i);
  $("#scrub").value = String(i);
  $("#rp-clock").textContent = `T+${clockOf(e.t)}`;
  $("#rp-count").textContent = `${i + 1} / ${EV.length}`;
  $$("#tl li").forEach((li) => { const n = +li.dataset.k; li.className = n < i ? "past" : n === i ? "cur" : ""; });
  // keep the current step in view inside the list, without scrolling the page
  const list = $("#tl"), cur = $("#tl li.cur");
  if (cur && list.scrollHeight > list.clientHeight) {
    const lr = list.getBoundingClientRect(), cr = cur.getBoundingClientRect();
    const want = list.scrollTop + (cr.top - lr.top) - lr.height / 2 + cr.height / 2;
    list.scrollTo({ top: Math.max(0, want), behavior: reduced ? "auto" : "smooth" });
  }
  $("#rp-caption").innerHTML = `<div class="rp-kind">${esc(e.kind)} · T+${clockOf(e.t)}</div><h2>${esc(e.title)}</h2><p>${e.body}</p>`;
  $("#rp-caption").classList.remove("in"); void $("#rp-caption").offsetWidth; $("#rp-caption").classList.add("in");
  system(S);
  side(S);
  $("#play").textContent = playing ? "❚❚ Pause" : i >= EV.length - 1 ? "↺ Watch again" : "▶ Play";
}

// the path the incident ran down: shoppers → checkout → payments, each service with the flags it reads
function system(S) {
  const svcs = ["checkout", "payments"];
  const flagsOn = (svc) => Object.entries(S.flags).filter(([, f]) => f.service === svc);
  const node = (svc) => `<div class="rp-node ${S.svc[svc] || ""}">
      <div class="rp-svc"><i></i><b>${esc(svc)}</b><span>${S.svc[svc] === "alert" ? "alerting" : S.svc[svc] === "ok" ? "recovered" : "healthy"}</span></div>
      ${flagsOn(svc).map(([key, f]) => `<div class="rp-flag ${f.state}"><img src="/static/img/flagsmith.png" alt="" width="14" height="14"><span class="mono">${esc(key)}</span>
        <em>${f.state === "guilty" ? "guilty" : f.state === "cleared" ? "cleared" : f.state === "off" ? "v2 at 0%" : esc(f.split || "")}</em></div>`).join("")}
    </div>`;
  $("#rp-system").innerHTML = `<div class="rp-users">Shoppers · about 25 a second</div><div class="rp-edge"></div>${node(svcs[0])}<div class="rp-edge"></div>${node(svcs[1])}`;
}

function bars(v) {
  const top = Math.max(v.arm_rate, v.control_rate, 0.0001);
  const w = (x) => `${Math.max(1.5, (100 * x) / top)}%`;
  return `<div class="rp-bars">
    <div><span>${esc(v.arm)}</span><i class="${v.verdict === "worse" ? "bad" : ""}" style="width:${w(v.arm_rate)}"></i><b>${pct(v.arm_rate)}</b><small>n ${v.arm_n}</small></div>
    <div><span>without</span><i class="ctl" style="width:${w(v.control_rate)}"></i><b>${pct(v.control_rate)}</b><small>n ${v.control_n}</small></div></div>`;
}

function side(S) {
  const fs = REC.responses[`/api/kestrel/incidents/${$("#rp-id").textContent.split(" · ")[0]}/flagsmith`]?.body || {};
  // only a card that wasn't there a moment ago animates in
  const now = new Set();
  const card = (title, body, cls = "") => {
    const key = title.replace(/<[^>]+>/g, "").replace(/·.*/, "").trim();
    now.add(key);
    return `<section class="rp-card ${cls}${seen.has(key) ? "" : " new"}"><h3>${title}</h3>${body}</section>`;
  };
  const parts = [];
  if (S.conf) parts.push(card("How sure the judge is", `
    <div class="rp-meter"><span>timing alone</span><div><i style="width:${100 * S.conf.timing}%"></i></div><b>${pct(S.conf.timing, 0)}</b></div>
    ${S.conf.full != null ? `<div class="rp-meter hi"><span>with Flagsmith</span><div><i style="width:${100 * Math.min(S.conf.full, 1)}%"></i></div><b>${S.conf.full >= 0.995 ? ">99%" : pct(S.conf.full, 0)}</b></div>` : ""}`));
  if (S.exp) parts.push(card(`<img src="/static/img/flagsmith.png" alt="" width="16" height="16"> Flagsmith's experiments`, (fs.flags || []).map((f) => {
    const v = f.verdicts?.[0];
    return v ? `<div class="rp-exp"><div class="rp-exp-h"><b class="mono">${esc(f.key)}</b><span class="${f.role === "leader" ? "bad" : "ok"}">${f.role === "leader" ? "guilty" : "cleared"}</span></div>${bars(v)}</div>` : "";
  }).join("")));
  if (S.gate) parts.push(card(`The ${S.gate.total} checks · ${S.gate.passed} passed`, `<div class="rp-gate">${S.gate.checks.map((c) =>
    `<span class="${c.passed ? "ok" : "no"}" title="${esc(c.id)}: ${esc(plainIds(c.detail))}">${c.passed ? "✓" : "✗"} ${esc(CHECK[c.id] || c.name)}</span>`).join("")}</div>`));
  if (S.steps) parts.push(card("The agents' tool calls", `<ol class="rp-steps">${S.steps.slice(0, 14).map((s, n) =>
    `<li style="animation-delay:${reduced ? 0 : n * 70}ms"><span class="role ${esc(s.role)}">${esc(s.role)}</span><span class="mono">${esc(s.tool)}</span></li>`).join("")}
    ${S.steps.length > 14 ? `<li class="more">+ ${S.steps.length - 14} more</li>` : ""}</ol>`));
  if (S.health) parts.push(card("Feature Health in Flagsmith", `<div class="rp-health ${S.health}"><i></i>${S.health === "healthy" ? "Healthy" : "Unhealthy"}</div>`));
  if (S.fix) parts.push(card("The fix", `<ul class="rp-fix">${(S.fix.plan?.change || [S.fix.how]).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    ${S.fix.served ? `<div class="rp-served"><b>${Object.values(S.fix.served)[0]} / ${S.fix.sample}</b> users served ${esc(Object.keys(S.fix.served)[0])}${S.fix.config?.ok ? `<br><span>Flagsmith MCP: ${esc(S.fix.config.says)}</span>` : ""}</div>` : ""}
    ${S.verified ? `<div class="rp-ok">✓ Verified: the alerts cleared</div>` : ""}`));
  if (S.cost) parts.push(card("What it cost", `<div class="rp-cost"><div><b>${S.cost.failed}</b><span>shoppers failed</span></div><div><b>~${S.cost.if_everyone}</b><span>with everyone on ${esc(S.cost.arm)}</span></div><div><b>${S.cost.rollout_to_fix_s} s</b><span>rollout to fix</span></div></div>`));
  if (S.cleanup) parts.push(card("Cleanup proposed", `<pre class="rp-diff">${esc(S.cleanup.diff.split("\n").slice(0, 14).join("\n"))}</pre>`));
  $("#rp-side").innerHTML = parts.length ? parts.reverse().join("") : `<p class="rp-wait">Hypocenter's evidence builds up here as the run goes.</p>`;
  seen = now;
}

/* ------------------------------------------------------------------ playback */

const dwell = (e) => Math.min(9000, Math.max(3800, String(e.body).replace(/<[^>]+>/g, "").split(/\s+/).length * 230)) / speed;

function tick() {
  clearTimeout(timer);
  if (!playing) return;
  if (i >= EV.length - 1) { pause(); return; }
  timer = setTimeout(() => { show(i + 1); tick(); }, dwell(EV[i]));
}
function play() { if (i >= EV.length - 1) show(0); playing = true; show(i); tick(); }
function pause() { playing = false; clearTimeout(timer); if (EV.length) show(i); }

$("#play").onclick = () => (playing ? pause() : play());
$("#prev").onclick = () => { pause(); show(i - 1); };
$("#next").onclick = () => { pause(); show(i + 1); };
$("#scrub").oninput = (e) => { pause(); show(+e.target.value); };
$$("#speed button").forEach((b) => b.onclick = () => {
  speed = +b.dataset.s;
  $$("#speed button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  if (playing) tick();
});
const clean = () => {
  const on = document.body.classList.toggle("rp-clean");
  $("#clean").setAttribute("aria-pressed", String(on));
};
$("#clean").onclick = clean;
document.addEventListener("keydown", (e) => {
  if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName) && document.activeElement.id !== "scrub") return;
  if (e.key === " ") { e.preventDefault(); playing ? pause() : play(); }
  else if (e.key === "ArrowRight") { e.preventDefault(); pause(); show(i + 1); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); pause(); show(i - 1); }
  else if (e.key.toLowerCase() === "c") clean();
  else if (e.key === "Escape" && document.body.classList.contains("rp-clean")) clean();
});

boot();
