// Import page: send files / text / a remote playlist to be matched, review the result, then create.
function importPage(user, isAdmin) {
  return {
    user, isAdmin, step: "source", tab: "files", files: [], dragOver: false, text: "", textTitle: "", kind: "",
    servers: [], loadingServers: false, remoteServer: "", remotePlaylists: [], remotePlaylist: "",
    busy: false, progress: 0, progressText: "", sources: [], cur: 0, filter: "all", alias: {}, shows: [],
    includeReview: true, target: "new", existing: "", playlists: [], fix: null, fixQ: "", fixResults: [],

    async init() {
      try { this.playlists = (await PM.get(`/playlists/api/list?user=${encodeURIComponent(user)}`)).playlists; } catch {}
    },
    addFiles(list) { for (const f of list) this.files.push(f); },
    ready() {
      if (this.tab === "files") return this.files.length > 0;
      if (this.tab === "text") return this.text.trim().length > 0;
      return !!this.remotePlaylist;
    },
    async loadServers() {
      if (this.servers.length) return;
      this.loadingServers = true;
      try { this.servers = (await PM.get("/playlists/api/servers")).servers; } catch (e) { PM.error(e); }
      this.loadingServers = false;
    },
    async loadRemote() {
      this.remotePlaylists = []; this.remotePlaylist = "";
      if (!this.remoteServer) return;
      try { this.remotePlaylists = (await PM.get(`/playlists/api/servers/${this.remoteServer}/playlists`)).playlists; }
      catch (e) { PM.error(e); }
    },

    async match(again = false) {
      this.busy = true; this.progress = 0; this.progressText = "Starting…";
      try {
        let r;
        const alias = Object.fromEntries(Object.entries(this.alias).filter(([, v]) => v));
        if (this.tab === "files") {
          const fd = new FormData();
          this.files.forEach(f => fd.append("files", f));
          fd.append("alias", JSON.stringify(alias)); fd.append("kind", this.kind);
          r = await PM.api("POST", `/playlists/api/import/match?user=${encodeURIComponent(user)}`, fd);
        } else if (this.tab === "text") {
          r = await PM.post(`/playlists/api/import/match?user=${encodeURIComponent(user)}`, { text: this.text, title: this.textTitle || "Imported list", alias, kind: this.kind });
        } else {
          r = await PM.post(`/playlists/api/import/match?user=${encodeURIComponent(user)}`, { server: this.remoteServer, playlist: this.remotePlaylist, alias, kind: this.kind });
        }
        const job = await PM.waitJob(r.job, (j) => {
          this.progress = j.total ? Math.round(100 * j.progress / j.total) : 5;
          this.progressText = j.message || "Matching…";
        });
        const prevCur = this.cur;
        this.sources = job.result.sources.map(s => ({ ...s, title: s.name, created: false }));
        this.cur = again ? Math.min(prevCur, this.sources.length - 1) : 0;
        this.step = "review";
        this.filter = this.sources[this.cur].counts.review || this.sources[this.cur].counts.missing ? "all" : "all";
        if (this.sources.some(s => s.unresolved_shows?.length) && !this.shows.length) {
          PM.get(`/playlists/api/import/shows?user=${encodeURIComponent(user)}`).then(x => this.shows = x.shows).catch(() => {});
        }
      } catch (e) { PM.error(e); }
      this.busy = false;
    },

    src() { return this.sources[this.cur]; },
    countOf(s) { return (this.src()?.rows || []).filter(r => r.status === s).length; },
    visibleRows() { const rows = this.src()?.rows || []; return this.filter === "all" ? rows : rows.filter(r => r.status === this.filter); },
    sub(it) {
      if (!it) return "";
      if (it.type === "track") return [it.artist, it.album].filter(Boolean).join(" · ");
      if (it.type === "episode") return `${it.show} · S${String(it.season ?? 0).padStart(2, "0")}E${String(it.episode ?? 0).padStart(2, "0")}`;
      return it.year ? String(it.year) : (it.sub || it.type || "");
    },
    keysFor(s) {
      if (!s) return [];
      const keys = s.rows.filter(r => r.key && (r.status === "matched" || (this.includeReview && r.status === "review"))).map(r => r.key);
      return [...new Set(keys)];
    },

    openFix(r) { this.fix = r; this.fixQ = ""; this.fixResults = []; },
    choose(c) { Object.assign(this.fix, { key: c.key, item: c, status: "matched", method: "manual", score: 100 }); this.fix = null; },
    async fixSearch() {
      if (this.fixQ.trim().length < 2) { this.fixResults = []; return; }
      try { this.fixResults = (await PM.get(`/playlists/api/search?user=${encodeURIComponent(user)}&q=${encodeURIComponent(this.fixQ)}`)).results; }
      catch (e) { PM.error(e); }
    },
    async fixOpen(c) {
      try { this.fixResults = (await PM.get(`/playlists/api/children/${c.key}?user=${encodeURIComponent(user)}`)).items; }
      catch (e) { PM.error(e); }
    },

    async createOne(s, title) {
      const r = await PM.post(`/playlists/api/create?user=${encodeURIComponent(user)}`, { title, keys: this.keysFor(s) });
      return (await PM.waitJob(r.job)).result.key;
    },
    async commit() {
      const s = this.src(); this.busy = true;
      try {
        let key;
        if (this.target === "new") key = await this.createOne(s, s.title || s.name);
        else {
          const cur = await PM.get(`/playlists/api/pl/${this.existing}?user=${encodeURIComponent(user)}`);
          const have = cur.items.map(i => i.key);
          const add = this.keysFor(s);
          const target = this.target === "replace" ? add : have.concat(add.filter(k => !have.includes(k)));
          const r = await PM.post(`/playlists/api/pl/${this.existing}/sync?user=${encodeURIComponent(user)}`, { target, base: cur.fingerprint, reason: "Before importing" });
          await PM.waitJob(r.job);
          key = this.existing;
        }
        s.created = true;
        PM.toast(`Imported ${this.keysFor(s).length} items.`, "ok");
        if (this.sources.length === 1) location.href = `/playlists/${key}?user=${encodeURIComponent(user)}`;
        else { const next = this.sources.findIndex(x => !x.created); if (next >= 0) this.cur = next; }
      } catch (e) { PM.error(e); }
      this.busy = false;
    },
    async createAll() {
      this.busy = true;
      let made = 0, skipped = 0;
      for (const s of this.sources) {
        if (s.created) continue;
        if (!this.keysFor(s).length) { skipped++; continue; }
        try { await this.createOne(s, s.title || s.name); s.created = true; made++; } catch (e) { PM.error(e); }
      }
      this.busy = false;
      PM.toast(`Created ${made} playlists${skipped ? `, ${skipped} had nothing to import` : ""}.`, "ok");
    },
  };
}
