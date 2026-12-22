// Shared helpers: API calls with CSRF, toasts, job polling, theme.
const PM = (() => {
  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || "";

  async function api(method, url, body, opts = {}) {
    const init = { method, headers: { "X-CSRF-Token": csrf(), "Accept": "application/json" } };
    if (body instanceof FormData) init.body = body;
    else if (body !== undefined) { init.body = JSON.stringify(body); init.headers["Content-Type"] = "application/json"; }
    let res;
    try { res = await fetch(url, init); }
    catch { throw new Error("Can't reach StaticFree. Is it still running?"); }
    if (res.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); throw new Error("Signed out"); }
    const isJson = (res.headers.get("content-type") || "").includes("json");
    const data = isJson ? await res.json() : await res.text();
    if (!res.ok) throw new Error((isJson && data.error) || `Request failed (${res.status})`);
    if (opts.raw) return res;
    return data;
  }
  const get = (u) => api("GET", u);
  const post = (u, b) => api("POST", u, b ?? {});
  const put = (u, b) => api("PUT", u, b ?? {});
  const del = (u, b) => api("DELETE", u, b);

  function toast(message, kind = "info", ms = 4500) {
    let box = document.querySelector(".toasts");
    if (!box) { box = document.createElement("div"); box.className = "toasts"; document.body.appendChild(box); }
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }
  const error = (e) => toast(e?.message || String(e), "error", 7000);

  // Poll a background job until it finishes. onProgress(job) is called on every tick.
  async function waitJob(jobId, onProgress) {
    for (;;) {
      const job = await get(`/api/jobs/${jobId}`);
      onProgress?.(job);
      if (job.status === "done") return job;
      if (job.status === "failed") throw new Error(job.message || "The job failed.");
      await new Promise((r) => setTimeout(r, 500));
    }
  }

  function setTheme(t) {
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem("pm-theme", t); } catch {}
  }
  function toggleTheme() { setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light"); }

  function fmtDuration(ms) {
    if (!ms) return "0:00";
    let s = Math.round(ms / 1000);
    const h = Math.floor(s / 3600); s -= h * 3600;
    const m = Math.floor(s / 60); s -= m * 60;
    return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
  }
  function fmtLong(ms) {
    const mins = Math.round((ms || 0) / 60000);
    if (mins < 60) return `${mins} min`;
    const h = Math.floor(mins / 60), m = mins % 60;
    if (h < 48) return m ? `${h} hr ${m} min` : `${h} hr`;
    const d = Math.floor(h / 24);
    return `${d} days ${h % 24} hr`;
  }
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  return { api, get, post, put, del, toast, error, waitJob, setTheme, toggleTheme, fmtDuration, fmtLong, esc };
})();
