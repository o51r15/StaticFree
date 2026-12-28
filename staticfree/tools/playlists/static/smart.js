// Smart playlist builder: rules on the left, a live preview of what matches on the right.
let RULE_ID = 1;

function smartPage(user, key) {
  return {
    user, key, cat: null, title: "", mode: "live", live: true, busy: false, loading: false, err: "",
    preview: null, useLimit: false, choiceList: {}, decades: [],
    spec: { kind: "music", section: "", match: "all", rules: [], limit: 25, order: "" },
    async init() {
      const y = new Date().getFullYear();
      for (let d = Math.floor(y / 10) * 10; d >= 1920; d -= 10) this.decades.push(d);
      try { this.cat = await PM.get(`/playlists/api/smart/catalog?user=${encodeURIComponent(user)}`); }
      catch (e) { return PM.error(e); }
      if (key) {
        try {
          const r = await PM.get(`/playlists/api/pl/${key}?user=${encodeURIComponent(user)}`);
          if (!r.playlist.rules) { PM.toast("This playlist's rules weren't made in StaticFree.", "error"); return; }
          const s = r.playlist.rules.spec;
          this.live = r.playlist.rules.live;
          this.spec = { ...this.spec, ...s, rules: (s.rules || []).map(x => ({ ...x, id: RULE_ID++ })) };
          this.useLimit = !!s.limit;
          this.spec.limit = s.limit || 25;
          document.title = `Rules · ${r.playlist.title} · StaticFree`;
        } catch (e) { return PM.error(e); }
      } else {
        const k = Object.keys(this.cat.kinds).find(k => (this.cat.sections[k] || []).length) || "music";
        this.setKind(k, true);
        if (!this.spec.rules.length) this.addRule(true);
      }
      this.spec.rules.forEach(r => this.loadChoices(r));
      this.changed();
    },
    fields() { return this.cat?.fields[this.spec.kind] || []; },
    field(r) { return this.fields().find(f => f.id === r.field); },
    type(r) { return this.field(r)?.type; },
    ops(r) { return this.cat?.operators[this.type(r)] || []; },
    setKind(k, quiet) {
      this.spec.kind = k;
      this.spec.section = (this.cat.sections[k] || [])[0]?.key || "";
      this.spec.rules = []; this.spec.order = ""; this.choiceList = {};
      if (!quiet) { this.addRule(true); this.changed(); }
    },
    addRule(quiet) {
      const f = this.fields()[0];
      const r = { id: RULE_ID++, field: f?.id, op: "", value: "", amount: 30, unit: "days" };
      this.spec.rules.push(r); this.fieldChanged(r, quiet);
    },
    removeRule(i) { this.spec.rules.splice(i, 1); this.changed(); },
    fieldChanged(r, quiet) {
      r.op = this.ops(r)[0]?.id || "";
      const t = this.type(r);
      r.value = t === "boolean" ? "1" : t === "stars" ? 4 : t === "decade" ? this.decades[3] : "";
      this.loadChoices(r);
      if (!quiet) this.changed();
    },
    async loadChoices(r) {
      if (this.type(r) !== "tag" || this.choiceList[r.field]) return;
      try {
        const q = new URLSearchParams({ user: this.user, section: this.spec.section, kind: this.spec.kind, field: r.field });
        const list = (await PM.get(`/playlists/api/smart/choices?${q}`)).choices;
        this.choiceList = { ...this.choiceList, [r.field]: list };
        if (list.length && !list.includes(r.value)) { r.value = list[0]; this.changed(); }
      } catch {}
    },
    payload() {
      return { ...this.spec, limit: this.useLimit ? Number(this.spec.limit) || 0 : 0,
        rules: this.spec.rules.filter(r => r.field && !(["string", "tag", "integer"].includes(this.type(r)) && String(r.value).trim() === ""))
          .map(({ id, ...r }) => r) };
    },
    _timer: null, _seq: 0,
    changed() {
      clearTimeout(this._timer);
      this._timer = setTimeout(() => this.runPreview(), 250);
    },
    async runPreview() {
      if (!this.spec.section) return;
      const seq = ++this._seq;
      this.loading = true; this.err = "";
      try {
        const r = await PM.post(`/playlists/api/smart/preview?user=${encodeURIComponent(this.user)}`, { spec: this.payload() });
        if (seq === this._seq) this.preview = r;
      } catch (e) { if (seq === this._seq) { this.err = e.message; this.preview = null; } }
      if (seq === this._seq) this.loading = false;
    },
    summary() {
      const p = this.preview;
      if (!p) return "";
      const word = { music: ["song", "songs"], movie: ["movie", "movies"], episode: ["episode", "episodes"] }[this.spec.kind];
      if (!p.count) return "Nothing matches these rules yet.";
      let s = `${p.count.toLocaleString()} ${p.count === 1 ? word[0] : word[1]}`;
      if (p.duration) s += ` · about ${PM.fmtLong(p.duration)}`;
      if (p.total > p.count) s += ` (limited from ${p.total.toLocaleString()})`;
      if (p.count > p.items.length) s += `. Showing the first ${p.items.length}.`;
      return s;
    },
    sub(it) {
      if (it.type === "track") return [it.artist, it.album].filter(Boolean).join(" · ");
      if (it.type === "episode") return `${it.show || ""} · S${String(it.season ?? 0).padStart(2, "0")}E${String(it.episode ?? 0).padStart(2, "0")}`;
      return it.year ? String(it.year) : "";
    },
    async create() {
      this.busy = true;
      try {
        const r = await PM.post(`/playlists/api/smart/create?user=${encodeURIComponent(this.user)}`,
          { spec: this.payload(), live: this.mode === "live", title: this.title.trim() || this.autoTitle() });
        const job = await PM.waitJob(r.job);
        location.href = `/playlists/${job.result.key}?user=${encodeURIComponent(this.user)}`;
      } catch (e) { PM.error(e); this.busy = false; }
    },
    autoTitle() {
      const r = this.spec.rules.find(r => r.value !== "" && this.type(r) !== "boolean");
      return r ? `${this.field(r).label}: ${r.value}` : "Smart playlist";
    },
    async saveRules() {
      this.busy = true;
      try {
        const r = await PM.post(`/playlists/api/smart/${encodeURIComponent(this.key)}/update?user=${encodeURIComponent(this.user)}`, { spec: this.payload() });
        await PM.waitJob(r.job);
        location.href = `/playlists/${encodeURIComponent(this.key)}?user=${encodeURIComponent(this.user)}`;
      } catch (e) { PM.error(e); this.busy = false; }
    },
  };
}
