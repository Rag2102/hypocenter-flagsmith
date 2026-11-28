// The header and footer every page around the incident room shares: nav, tenant picker, and FalkorDB's status
// (engine, version, ping, and the size of each graph), refreshed every few seconds.
import { flagsmithHtml, headerHtml, markMode, modePref, paintPill, wireHeader } from "./header.js";
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
export const $ = (s, el = document) => el.querySelector(s);
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];
export const api = async (path, opts) => {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};

const KEY = "faultline.tenant";
export function tenant() {
  const q = new URLSearchParams(location.search).get("tenant");
  if (q) return q;
  try { return localStorage.getItem(KEY) || "kestrel"; } catch { return "kestrel"; }
}
export function setTenant(t) {
  try { localStorage.setItem(KEY, t); } catch {}
  const u = new URL(location.href);
  u.searchParams.set("tenant", t);
  location.href = u.toString();
}

const LINKS = [
  ["./index.html", "Incidents"], ["/flags", "Flags"], ["/replay", "Replay"], ["/results", "Results"],
];
const LOGO = '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 26 L13 6 L17 17 L21 11 L28 26"/></svg>';

// The header is in each page's HTML (header.css), so it is there at first paint and doesn't jump between pages; a
// page without one (the landing page) gets the same markup built here.
export function mountShell({ tenants = true } = {}) {
  if (!$("#sh")) document.body.insertAdjacentHTML("afterbegin", headerHtml({ current: location.pathname, tenants }));
  wireHeader();

  const foot = document.createElement("footer");
  foot.className = "sf";
  foot.innerHTML = `
    <div class="sf-row">
      <a class="sh-brand" href="./index.html">${LOGO}<span>Hypocenter</span></a>
      ${LINKS.map(([href, name]) => `<a href="${href}">${name}</a>`).join("")}
      <span class="sf-note mono">On a FalkorDB graph · Kestrel Pay is synthetic · RCAEval is real</span>
    </div>
    <div class="sf-mark" aria-hidden="true">Hypocenter</div>`;
  document.body.append(foot);

  smooth();
  if (tenants && $("#tenant-sel")) loadTenants();
  status();
  setInterval(status, 8000);
}

async function loadTenants() {
  const sel = $("#tenant-sel");
  try {
    const list = await api("/api/tenants");
    const cur = tenant();
    sel.innerHTML = list.map((t) => `<option value="${esc(t.id)}"${t.id === cur ? " selected" : ""}>${esc(t.title.replace(" · RCAEval", ""))}</option>`).join("");
    sel.onchange = () => setTenant(sel.value);
  } catch { sel.innerHTML = `<option>${esc(tenant())}</option>`; }
}

let health = null;
async function status() {
  const drop = $("#db-drop");
  try {
    health = await api("/api/health");
    markMode(!!health.focus, modePref() !== "off");
  } catch { markMode(false, false); }
  try {
    const e = await api("/api/engine");
    paintPill(health, true);
    const cur = tenant();
    drop.innerHTML = flagsmithHtml(health) + `
      <h4>Engine</h4>
      <dl><dt>Database</dt><dd>${esc(e.engine)} ${esc(e.version || "")}</dd>
          <dt>Ping</dt><dd>${e.ping_ms} ms</dd>
          <dt>Nodes</dt><dd>${e.nodes.toLocaleString()}</dd>
          <dt>Edges</dt><dd>${e.edges.toLocaleString()}</dd>
          <dt>Reads</dt><dd>${e.acl?.enabled ? `one read-only user per tenant (${e.acl.readers})` : e.acl?.error ? "shared user (ACL refused)" : "shared user"}</dd></dl>
      <h4>Graphs · one per tenant</h4>
      <table>${e.graphs.map((g) => `<tr class="${g.tenant === cur ? "cur" : ""}"><td>${esc(g.tenant)}</td><td>${g.nodes.toLocaleString()} n</td><td>${g.edges.toLocaleString()} e</td></tr>`).join("")}</table>
      <p style="font-size:12px"><a href="/explore">Explore the whole graph →</a> · <a href="http://localhost:3003" target="_blank" rel="noopener">FalkorDB browser on :3003</a></p>`;
  } catch {
    paintPill(health, false);
    drop.innerHTML = `<h4>Engine</h4><p>FalkorDB isn't answering. Every page here is a graph query, so nothing can load until it is back; this reconnects by itself.</p>`;
  }
}

// Cypher colouring for code blocks written in our pages
const KW = /\b(MATCH|OPTIONAL|WHERE|WITH|RETURN|AND|OR|NOT|IN|MERGE|CREATE|SET|DELETE|DETACH|ORDER BY|DESC|LIMIT|UNWIND|CALL|YIELD|GRAPH\.COPY|AS|min|length|nodes|coalesce|count|collect|id|labels|type)\b/g;
export function cypher(text) {
  const e = esc(text);
  return e.split("\n").map((ln) => {
    const i = ln.indexOf("//");
    const code = i >= 0 ? ln.slice(0, i) : ln, note = i >= 0 ? ln.slice(i) : "";
    return code
      .replace(/&#39;[^&]*?&#39;/g, (m) => `\u0001s${m}\u0002`)
      .replace(/:([A-Z][A-Za-z_]*)/g, (m, l) => `:\u0001l${l}\u0002`)
      .replace(KW, (m) => `\u0001k${m}\u0002`)
      .replace(/\u0001(\w)([^\u0002]*)\u0002/g, '<span class="$1">$2</span>') + (note ? `<span class="c">${note}</span>` : "");
  }).join("\n");
}

export const ago = (t, now = Date.now() / 1000) => {
  const s = Math.max(0, now - t);
  return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
};
export const clock = (t) => new Date(t * 1000).toISOString().slice(11, 16) + " UTC";

// Smooth, eased wheel scrolling (Lenis). Canvases, iframes and scrolling lists keep their own wheel: they carry
// data-lenis-prevent. Off when the reader asked for reduced motion, and the page works the same without it.
async function smooth() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  $$("#cy, #rcy, .tl, iframe, .ex-canvas, .flowbox, .sits-scroll, .heat-wrap, .scroll-x").forEach((el) => el.setAttribute("data-lenis-prevent", ""));
  try {
    const { default: Lenis } = await import("https://cdn.jsdelivr.net/npm/lenis@1.1.13/dist/lenis.mjs");
    const lenis = new Lenis({ lerp: 0.09, smoothWheel: true, anchors: { offset: -70 } });
    const raf = (t) => { lenis.raf(t); requestAnimationFrame(raf); };
    requestAnimationFrame(raf);
    window.__lenis = lenis;
  } catch { /* offline: native scrolling */ }
}
