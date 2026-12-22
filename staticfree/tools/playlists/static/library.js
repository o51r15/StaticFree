// Library pane: search or browse sections, drill into artists/albums/shows/seasons.
function libraryPane(user, editor) {
  return {
    user, editor, sections: [], section: "", q: "", items: [], stack: [], busy: false, picked: new Set(),
    total: 0, lastPick: null,
    async init() {
      try { this.sections = (await PM.get(`/playlists/api/sections?user=${encodeURIComponent(user)}`)).sections; }
      catch (e) { PM.error(e); }
      for (let i = 0; i < 50 && !this.editor?.pl; i++) await new Promise(r => setTimeout(r, 100));
      // Open the library most of the playlist's items come from; empty playlists get the first library of the right kind.
      const tally = {};
      for (const it of this.editor?.items || []) if (it.section) tally[it.section] = (tally[it.section] || 0) + 1;
      const top = Object.keys(tally).sort((a, b) => tally[b] - tally[a])[0];
      const kind = { music: "music", photo: "photo" }[this.editor?.pl?.type] || "show";
      const first = this.sections.find(s => s.key === top) || this.sections.find(s => s.kind === kind) || this.sections[0];
      if (first) { this.section = first.key; this.openSection(); }
    },
    hint() {
      if (this.q.length === 1) return "Keep typing…";
      return this.section || this.q ? "Nothing found." : "Search your library or pick a library above.";
    },
    async openSection() {
      this.stack = []; this.q = ""; this.picked = new Set();
      if (!this.section) { this.items = []; return; }
      this.busy = true;
      try { const r = await PM.get(`/playlists/api/section/${this.section}?user=${encodeURIComponent(user)}&size=200`); this.items = r.items; this.total = r.total; }
      catch (e) { PM.error(e); }
      this.busy = false;
    },
    async maybeMore(ev) {
      const el = ev.target;
      if (this.busy || this.q || this.stack.length || !this.section || this.items.length >= this.total) return;
      if (el.scrollTop + el.clientHeight < el.scrollHeight - 300) return;
      this.busy = true;
      try { const r = await PM.get(`/playlists/api/section/${this.section}?user=${encodeURIComponent(user)}&size=200&start=${this.items.length}`); this.items = this.items.concat(r.items); }
      catch (e) { PM.error(e); }
      this.busy = false;
    },
    async doSearch() {
      this.stack = []; this.picked = new Set();
      if (this.q.trim().length < 2) { if (!this.q.trim()) this.openSection(); else this.items = []; return; }
      this.busy = true;
      const sec = this.section ? `&section=${this.section}` : "";
      try { this.items = (await PM.get(`/playlists/api/search?user=${encodeURIComponent(user)}&q=${encodeURIComponent(this.q)}${sec}`)).results; }
      catch (e) { PM.error(e); }
      this.busy = false;
    },
    async open(it) {
      if (it.leaf) return;
      this.stack.push({ key: it.key, title: it.title, prev: this.items });
      this.busy = true; this.picked = new Set();
      try { this.items = (await PM.get(`/playlists/api/children/${it.key}?user=${encodeURIComponent(user)}`)).items; }
      catch (e) { PM.error(e); this.stack.pop(); }
      this.busy = false;
    },
    back() { const top = this.stack.pop(); if (top) this.items = top.prev; this.picked = new Set(); },
    click(it, ev) {
      const s = new Set(this.picked);
      if (ev.shiftKey && this.lastPick) {
        const a = this.items.findIndex(x => x.key === this.lastPick), b = this.items.findIndex(x => x.key === it.key);
        for (let i = Math.min(a, b); i <= Math.max(a, b); i++) s.add(this.items[i].key);
      } else if (ev.ctrlKey || ev.metaKey) { s.has(it.key) ? s.delete(it.key) : s.add(it.key); }
      else { s.clear(); s.add(it.key); }
      this.lastPick = it.key; this.picked = s;
    },
    pickedItems() { return this.items.filter(x => this.picked.has(x.key)); },
    dragStart(it, ev) {
      if (!this.picked.has(it.key)) { this.picked = new Set([it.key]); }
      ev.dataTransfer.setData("application/x-pm-items", JSON.stringify(this.pickedItems().map(x => x.key)));
      ev.dataTransfer.effectAllowed = "copy";
    },
  };
}
