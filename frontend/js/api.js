// Authenticated API wrapper with CSRF header propagation
export const Api = {
  csrfToken: "",

  async request(path, opts = {}) {
    const headers = new Headers(opts.headers || {});
    const method = (opts.method || "GET").toUpperCase();
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && this.csrfToken) {
      headers.set("X-CSRF-Token", this.csrfToken);
    }
    if (opts.json !== undefined) {
      headers.set("Content-Type", "application/json");
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const resp = await fetch(path, { ...opts, headers, credentials: "same-origin" });
    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        msg = typeof j.detail === "object" ? j.detail.code || JSON.stringify(j.detail) : j.detail || j.error || JSON.stringify(j);
      } catch {
        const t = await resp.text();
        if (t) msg = t;
      }
      const err = new Error(msg);
      err.status = resp.status;
      throw err;
    }
    const ct = resp.headers.get("content-type") || "";
    if (ct.includes("application/json")) return resp.json();
    return resp;
  },

  get(path) { return this.request(path); },
  post(path, json) { return this.request(path, { method: "POST", json }); },
  put(path, json) { return this.request(path, { method: "PUT", json }); },
  patch(path, json) { return this.request(path, { method: "PATCH", json }); },
  del(path) { return this.request(path, { method: "DELETE" }); },
};
