// Replays a recorded run of Hypocenter with no server: answers /api/... from the recording (scripts/build_replay.py).
(function () {
  const LIVE = "This is a recorded run, so nothing can change here. make flagsmith-demo runs it live, approvals included.";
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
