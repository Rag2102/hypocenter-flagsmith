// The header every page shares (markup in each page's HTML, styles in header.css): the menu on narrow screens, the
// FalkorDB status dropdown, and the switch for which incident room /app opens. No imports: shell.js (the pages
// around the room) and main.js (the room) both use it.
const $ = (s, el = document) => el.querySelector(s);
const MODE_KEY = "faultline.focus";

/** The company picker's options, grouped: your services, the demo companies, the real RCAEval failures, your uploads.
 * Two tenants with the same name are told apart by their id. Harbor, the tiny tenant the isolation check reads, is left
 * out unless it is the one open. */
export function tenantOptions(list, cur) {
  const e = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const shown = list.filter((t) => t.id !== "harbor" || t.id === cur);
  const name = (t) => t.title.replace(" · RCAEval", "");
  const seen = {};
  shown.forEach((t) => { seen[name(t)] = (seen[name(t)] || 0) + 1; });
  const label = (t) => seen[name(t)] > 1 ? `${name(t)} · ${t.id.replace(/^my_/, "")}` : name(t);
  const real = (t) => /RCAEval/.test(t.title);
  const group = (g, ts) => ts.length ? `<optgroup label="${g}">${ts.map((t) =>
    `<option value="${e(t.id)}"${t.id === cur ? " selected" : ""}>${e(label(t))}</option>`).join("")}</optgroup>` : "";
  return group("Your services", shown.filter((t) => t.kind === "connected"))
    + group("Demo companies", shown.filter((t) => t.kind === "demo" && !real(t)))
    + group("Real failures (RCAEval)", shown.filter((t) => t.kind === "demo" && real(t)))
    + group("Your uploads", shown.filter((t) => t.kind === "uploaded"));
}

// The viewer's choice of room: ?focus=on|off in the address wins and is remembered; otherwise the last choice.
export function modePref() {
  const q = new URLSearchParams(location.search).get("focus");
  if (q === "on" || q === "off") { try { localStorage.setItem(MODE_KEY, q); } catch {} return q; }
  try { return localStorage.getItem(MODE_KEY); } catch { return null; }
}

// Show the room switch only when the server has a Flagsmith room, and mark the one /app opens.
export function markMode(available, on) {
  const box = $("#sh-mode");
  if (!box) return;
  box.hidden = !available;
  box.querySelectorAll("a[data-mode]").forEach((a) => a.setAttribute("aria-current", String((a.dataset.mode === "on") === !!on)));
  const tag = $("#sh-tag");
  if (tag) tag.hidden = !(available && on && location.pathname === "./index.html");
}

// Menu button and the status dropdown. onOpenDb fills the dropdown when it opens.
export function wireHeader({ onOpenDb } = {}) {
  const head = $("#sh");
  if (!head || head.dataset.wired) return;
  head.dataset.wired = "1";
  const burger = $("#sh-burger");
  burger?.addEventListener("click", (e) => {
    e.stopPropagation();
    burger.setAttribute("aria-expanded", String(head.classList.toggle("open")));
  });
  const pill = $("#db"), drop = $("#db-drop");
  pill?.addEventListener("click", (e) => {
    e.stopPropagation();
    drop.hidden = !drop.hidden;
    pill.setAttribute("aria-expanded", String(!drop.hidden));
    if (!drop.hidden) onOpenDb?.();
  });
  document.addEventListener("click", (e) => {
    if (drop && !drop.contains(e.target)) { drop.hidden = true; pill?.setAttribute("aria-expanded", "false"); }
    if (!head.contains(e.target)) { head.classList.remove("open"); burger?.setAttribute("aria-expanded", "false"); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && drop && !drop.hidden) { drop.hidden = true; pill?.setAttribute("aria-expanded", "false"); }
  });
}

// For a page with no header in its HTML (the landing page): the same markup, built here.
export function headerHtml({ current = "", tenants = true } = {}) {
  const links = [["./index.html", "Incidents"], ["/flags", "Flags"], ["/replay", "Replay"], ["/results", "Results"]];
  return `<header class="sh" id="sh">
    <a class="sh-brand" href="./index.html"><svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 26 L13 6 L17 17 L21 11 L28 26"/></svg><span>Hypocenter</span></a>
    <div class="sh-menu">
      <nav class="sh-nav" aria-label="Pages">${links.map(([h, n]) => `<a href="${h}"${h === current ? ' aria-current="page"' : ""}>${n}</a>`).join("")}</nav>
      <div class="sh-mode" id="sh-mode" role="group" aria-label="Which incident room opens" hidden>
        <a href="./index.html?focus=on" data-mode="on">Flagsmith view</a><a href="./index.html?focus=off" data-mode="off">Everything else</a></div>
    </div>
    <div class="sh-right">
      ${tenants ? `<label class="sh-tenant"><span>tenant</span><select id="tenant-sel" aria-label="Company"></select></label>` : ""}
      <div class="sh-db"><button id="db" class="sh-pill" aria-expanded="false" aria-controls="db-drop" title="Flagsmith and FalkorDB status"><img class="sh-fs" src="static/img/flagsmith.png" alt="" width="18" height="18"><span id="db-stats"><b>Flagsmith</b></span><i></i>
        <svg viewBox="0 0 10 10" aria-hidden="true"><path d="M2 4 L5 7 L8 4"/></svg></button><div id="db-drop" class="sh-drop" hidden></div></div>
      <button class="sh-burger" id="sh-burger" aria-label="Menu" aria-expanded="false"><svg viewBox="0 0 16 16"><path d="M2 4h12M2 8h12M2 12h12"/></svg></button>
    </div>
  </header>`;
}

const escH = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The status pill: Flagsmith's mark and whether this app is linked to it. FalkorDB being down overrides it, since
// then nothing can load.
export function paintPill(health, dbUp = true) {
  const pill = $("#db"), label = $("#db-stats");
  if (!pill || !label) return;
  const fs = health?.flagsmith || {};
  pill.classList.toggle("down", !dbUp);
  pill.classList.toggle("linked", dbUp && !!fs.linked);
  label.innerHTML = !dbUp ? "<b>FalkorDB</b> offline"
    : fs.linked ? `<b>Flagsmith</b> <span class="sub">${fs.read_only ? "linked · read-only" : "linked"}</span>`
    : `<b>Flagsmith</b> <span class="sub">not linked</span>`;
}

// The dropdown's first section: the Flagsmith link, before the engine details.
export function flagsmithHtml(health) {
  const fs = health?.flagsmith || {};
  if (!fs.linked) return `<h4>Flagsmith</h4><p style="margin-bottom:14px">Not linked. <code>make flagsmith-up</code> starts a self-hosted Flagsmith and links it; <code>make connect</code> links your own.</p>`;
  return `<h4>Flagsmith</h4>
    <dl><dt>Status</dt><dd>linked${fs.read_only ? " · read-only" : ""}</dd>
        <dt>Project</dt><dd>${escH(fs.project || fs.tenant)}</dd>
        <dt>Flag changes</dt><dd>${fs.changes === "webhook" ? "webhook" : "polled every 15 s"}</dd></dl>
    ${fs.dashboard ? `<p style="margin:-6px 0 14px"><a href="${escH(fs.dashboard)}" target="_blank" rel="noopener">Open Flagsmith ↗</a></p>` : ""}
    <h4>Slack</h4><p style="margin-bottom:14px">${health?.slack?.enabled ? "Verdicts and fixes for live incidents are posted, with a link to approve here."
      : "Off. Set <code>HYPOCENTER_SLACK_WEBHOOK</code> to a Slack incoming webhook to post verdicts, with a link to approve."}</p>`;
}
