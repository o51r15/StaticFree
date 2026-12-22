function automationPage() {
  return {
    d: null, users: [], who: "owner", playlists: [], outKey: "", busy: false, secret: "",
    folder: "", style: "plex", find: "", replace: "", healthUsers: "all", tasks: [],
    async init() {
      await this.load();
      try { this.users = (await PM.get("/api/users")).users; } catch (e) { PM.error(e); }
      try { this.secret = (await PM.get("/api/hooks/secret")).secret; } catch (e) { PM.error(e); }
      this.$watch("who", () => this.loadPlaylists());
      this.loadPlaylists();
    },
    async load() {
      try {
        this.d = await PM.get("/playlists/api/automation");
        Object.assign(this, { folder: this.d.folder, style: this.d.folder_style, find: this.d.folder_find,
          replace: this.d.folder_replace, healthUsers: this.d.health_users, tasks: this.d.tasks });
      } catch (e) { PM.error(e); }
    },
    async loadPlaylists() {
      try { this.playlists = (await PM.get(`/playlists/api/list?user=${encodeURIComponent(this.who)}`)).playlists; }
      catch (e) { PM.error(e); }
    },
    outChoices() {
      const used = new Set((this.d?.folder_links || []).filter(l => l.direction === "out" && l.user === this.who).map(l => l.pl_key));
      return this.playlists.filter(p => !p.smart && !used.has(p.key));
    },
    linkLine(l) {
      if (!l) return "";
      const who = (this.users.find(u => u.id === l.user) || {}).title || "";
      return [who, l.message, l.last_run ? "checked " + new Date(l.last_run * 1000).toLocaleString() : ""].filter(Boolean).join(" · ");
    },
    healthLine() {
      const h = this.d && this.d.health_last;
      if (!h) return "";
      return `Last check ${new Date(h.at * 1000).toLocaleString()}: ${h.repaired_items || 0} item(s) put back` +
        (h.error ? `, ${h.error} playlist(s) couldn't be checked` : "") + ".";
    },
    hookUrl() { return this.secret ? `${location.origin}/hooks/arr?key=${this.secret}` : ""; },
    async copyHook() {
      try { await navigator.clipboard.writeText(this.hookUrl()); PM.toast("Copied.", "ok"); }
      catch { PM.toast("Select the URL and copy it."); }
    },
    async newKey() {
      if (!confirm("Make a new key? Any arr app using the old URL will need the new one.")) return;
      try { this.secret = (await PM.post("/api/hooks/secret")).secret; PM.toast("New key made.", "ok"); } catch (e) { PM.error(e); }
    },
    async save(body) {
      try { await PM.post("/playlists/api/automation/settings", body); PM.toast("Saved.", "ok"); await this.load(); }
      catch (e) { PM.error(e); }
    },
    saveTasks() { this.save({ tasks: Object.fromEntries(this.tasks.map(t => [t.id, t.minutes])) }); },
    async job(promise, okMsg) {
      this.busy = true;
      try {
        const r = await promise;
        const j = await PM.waitJob(r.job);
        const res = j.result && j.result.link;
        if (res && res.status === "error") PM.toast(res.message, "error", 9000); else PM.toast(okMsg, "ok");
      } catch (e) { PM.error(e); }
      this.busy = false;
      await this.load();
    },
    linkFile(file) { this.job(PM.post(`/playlists/api/folder/link?user=${encodeURIComponent(this.who)}`, { file }), "The file is now synced into Plex."); },
    linkOut() {
      const key = this.outKey; this.outKey = "";
      this.job(PM.post(`/playlists/api/folder/link?user=${encodeURIComponent(this.who)}`, { key }), "The playlist was written to the folder.");
    },
    syncLink(l) { this.job(PM.post(`/playlists/api/folder/${l.id}/sync`), "Synced."); },
    async unlink(l) {
      try { await PM.post(`/playlists/api/folder/${l.id}/remove`); PM.toast("Stopped. The file and the playlist stay as they are.", "ok"); await this.load(); }
      catch (e) { PM.error(e); }
    },
    progress(p, what) {
      const url = `/playlists/api/pl/${p.key}/progress${what === "reset" ? "/reset" : ""}?user=${encodeURIComponent(p.user)}`;
      this.job(PM.post(url, what === "reset" ? {} : { on: false }), what === "reset" ? "Everything is back in the playlist." : "Progress mode is off.");
    },
    runTask(id) { this.job(PM.post(`/playlists/api/automation/run/${id}`), "Done."); },
  };
}
