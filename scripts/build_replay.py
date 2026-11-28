#!/usr/bin/env python3
"""The recorded run as static files, for GitHub Pages: the incident room in a browser, nothing to install.

    make replay-site            # writes docs/replay/ from web/ and web/recorded/kestrel.json

The same pages as `make judge`, with its server replaced by a small script in the page (replay-shim.js): every
/api/... request is answered from the recording, "Run the four agents" plays their recorded investigation back at
the live pace, and "export postmortem" saves the recorded one. Anything that would change something is refused.
Absolute paths become relative, so it works under https://<user>.github.io/<repo>/replay/. Python 3 alone.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
OUT = ROOT / "docs" / "replay"
LIVE = "This is a recorded run, so nothing can change here. make flagsmith-demo runs it live, approvals included."

SHIM = r"""// Replays a recorded run of Hypocenter with no server: answers /api/... from the recording (scripts/build_replay.py).
(function () {
  const LIVE = %LIVE%;
  const rec = fetch("recorded/kestrel.json").then((r) => r.json());
  const realFetch = window.fetch.bind(window);
  const key = (u) => {
    const url = new URL(u, location.href);
    const i = url.pathname.indexOf("/api/");
    return i < 0 ? null : url.pathname.slice(i) + url.search;
  };
  const json = (status, obj) => new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json" } });
  window.fetch = async (input, opts = {}) => {
    const k = key(typeof input === "string" ? input : input.url);
    if (!k) return realFetch(input, opts);
    if ((opts.method || "GET").toUpperCase() !== "GET") return json(405, { detail: LIVE });
    const r = (await rec).responses[k] || (await rec).responses[k.split("?")[0]];
    if (!r) return json(404, { detail: "Not in this recording. " + LIVE });
    const text = typeof r.body === "string" && !(r.type || "").includes("json") ? r.body : JSON.stringify(r.body);
    return new Response(text, { status: r.status, headers: { "content-type": r.type || "application/json" } });
  };
  // the four agents: their recorded event stream, one step every 220 ms as the live offline run paces it
  window.EventSource = class {
    constructor(u) {
      this.on = {};
      const k = (key(u) || "").split("?")[0];
      rec.then((d) => {
        const r = d.responses[k];
        const events = r ? r.body.split("\n\n").filter((e) => e.trim()) : [];
        if (!events.length) return this.emit("error", { data: JSON.stringify({ detail: "This investigation isn't in the recording. " + LIVE }) });
        let i = 0;
        const next = () => {
          if (this.closed || i >= events.length) return;
          const m = /^event: (\w+)\ndata: ([\s\S]*)$/.exec(events[i++]);
          if (m) this.emit(m[1], { data: m[2] });
          setTimeout(next, m && m[1] === "step" ? 220 : 0);
        };
        next();
      });
    }
    addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
    close() { this.closed = true; }
    emit(type, ev) { (this.on[type] || []).forEach((fn) => fn(ev)); }
  };
  // links straight to the API (export postmortem): the recorded file, saved
  document.addEventListener("click", async (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    const k = a && key(a.getAttribute("href"));
    if (!k) return;
    e.preventDefault();
    const r = (await rec).responses[k];
    if (!r) return alert("Not in this recording. " + LIVE);
    const blob = new Blob([typeof r.body === "string" ? r.body : JSON.stringify(r.body, null, 1)], { type: r.type || "text/plain" });
    const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: k.split("/").pop() });
    link.click();
  }, true);
})();
"""


def rewrite_js(text: str) -> str:
    """Absolute paths to relative ones: the incident room is index.html, assets are under static/."""
    text = re.sub(r"""(["'`])/app(?=[?"'`])""", r"\1./index.html", text)
    text = re.sub(r"""(["'`])/static/""", r"\1static/", text)
    text = re.sub(r"""href=(["'])/(["'])""", r"href=\1./index.html\2", text)
    return text


# the pages in the replay, and where their nav links go; every other page isn't part of it
PAGES = {"/flags": "./flags.html", "/replay": "./replay.html"}


def page(html: str, banner: str) -> str:
    """One page of the replay: relative links, the pages that exist here linked, the rest hidden, the shim first."""
    html = rewrite_js(html)
    for path, rel in PAGES.items():
        html = html.replace(f'href="{path}"', f'href="{rel}"')
    html = html.replace('href="/', 'data-gone="1" href="/')       # the other pages aren't part of the replay
    html = html.replace("</head>", '<style>a[data-gone],.sh-mode,a[href="/explore"],a[href="/results"],#clean{display:none!important}</style>\n'
                                   '<script src="static/js/replay-shim.js"></script>\n</head>', 1)
    return html.replace("<body>", "<body>" + banner, 1)


def build(out: Path = OUT) -> Path:
    rec = json.loads((WEB / "recorded" / "kestrel.json").read_text())
    if out.exists():
        assert out.name == "replay" and (out / "index.html").exists(), out   # only ever a replay this script built
        shutil.rmtree(out)
    (out / "static" / "js").mkdir(parents=True)
    (out / "recorded").mkdir()
    for js in (WEB / "js").glob("*.js"):
        text = rewrite_js(js.read_text())
        if js.name == "replay.js":
            text = text.replace('"static/recorded/kestrel.json"', '"recorded/kestrel.json"')
        (out / "static" / "js" / js.name).write_text(text)
    for css in WEB.glob("*.css"):
        shutil.copy(css, out / "static" / css.name)
    if (WEB / "img").exists():
        shutil.copytree(WEB / "img", out / "static" / "img")
    if (WEB / "examples").exists():
        shutil.copytree(WEB / "examples", out / "static" / "examples")
    shutil.copy(WEB / "recorded" / "kestrel.json", out / "recorded" / "kestrel.json")
    (out / "static" / "js" / "replay-shim.js").write_text(SHIM.replace("%LIVE%", json.dumps(LIVE)))
    when = datetime.fromtimestamp(rec["recorded_at"], timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    banner = ('<div id="recorded" style="position:relative;z-index:9999;padding:6px 16px;font:13px/1.4 system-ui,sans-serif;'
              'background:#1c2c5b;color:#fff;text-align:center"><b>Recorded run</b> &middot; ' + when +
              (f", commit {rec['commit']}" if rec.get("commit") else "") +
              " &middot; a real <code>make flagsmith-demo</code> on self-hosted Flagsmith, saved as the app answered it. "
              "The agents play back their recorded run; approving is off here: <code>make flagsmith-demo</code> runs it live.</div>")
    for src, dst in (("index.html", "index.html"), ("replay.html", "replay.html"), ("flags.html", "flags.html")):
        (out / dst).write_text(page((WEB / src).read_text(), banner))
    live = next((b["id"] for b in rec["responses"].get("/api/kestrel/board", {}).get("body") or [] if b.get("source")), None)
    if live:      # land on the run's own incident, as make judge does
        (out / "index.html").write_text((out / "index.html").read_text().replace(
            "</head>", f'<script>if (!location.search) history.replaceState(null, "", "?incident={live}");</script>\n</head>', 1))
    if out == OUT:
        (ROOT / "docs" / ".nojekyll").write_text("")      # GitHub Pages: serve the files as they are
    print(f"built {out} ({sum(f.stat().st_size for f in out.rglob('*') if f.is_file()) // 1024} KB): "
          f"open it from GitHub Pages (Settings → Pages → main, /docs) at <pages-url>/replay/")
    return out


if __name__ == "__main__":
    build()
