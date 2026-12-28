// Playlist editor. Edits happen locally (fast, undoable with Ctrl+Z); "Save" sends the finished list
// to the server, which snapshots the old version and applies the change with the fewest Plex calls.
// The Tabulator instance lives outside Alpine's reactive state on purpose (proxies slow it down).
let TABLE = null;
let NEXT_ID = 1;
const ACCEPTS = { music: ["track"], video: ["movie", "episode", "clip"], photo: ["photo"] };

function editorPage(key, user, isAdmin, kind, draftTitle) {
  return {
    key, user, isAdmin, pl: null, items: [], savedKeys: [], base: null, loadError: "", userTitle: "",
    // On a phone the library is a full-screen pane opened with "+ Add", so it starts closed.
    showLib: (() => { if (PL.phone()) return false; try { return localStorage.getItem("pm-showlib") !== "0"; } catch { return true; } })(),
    phone: PL.phone(),
    filter: "", filtered: null, sortedBy: "", selCount: 0, count: 0, totalMs: 0,
    undoStack: [], saving: false, saveProgress: 0, saveMsg: "", lastSnapshot: null,
    modal: null, details: { title: "", summary: "" }, history: [], repair: null, repairSection: "",
    menuOpen: false, dropHint: false, grouped: false, viewMode: "", sortModes: [], keepSorted: false,
    addTop: (() => { try { return localStorage.getItem("pm-addtop") === "1"; } catch { return false; } })(),
    picker: { mode: "", q: "", list: [], keys: [] }, sugg: { open: false, loading: false, items: [], note: "" },

    get draft() { return !this.key; },
    get dirty() { return this.draft ? this.items.length > 0 : this.keys().join() !== this.savedKeys.join(); },
    get editable() { return this.pl && !this.pl.smart && !this.loadError; },
    keys() { return this.items.map(i => i.key); },

    async init() {
      this.$watch("showLib", (v) => { if (!this.phone) { try { localStorage.setItem("pm-showlib", v ? "1" : "0"); } catch {} } setTimeout(() => TABLE?.redraw(), 50); });
      // Rotating a phone or resizing across the breakpoint swaps between the phone and desktop tables.
      try {
        matchMedia("(max-width: 760px)").addEventListener("change", (e) => {
          this.phone = e.matches;
          if (e.matches) this.showLib = false;
          if (TABLE) this.buildTable();
        });
      } catch {}
      if (isAdmin && user !== "owner") PM.get("/api/users").then(r => { const u = r.users.find(x => x.id === user); this.userTitle = u ? u.title : ""; }).catch(() => {});
      window.addEventListener("beforeunload", (e) => { if (this.dirty && !this.saving && !this.dirtyBypass) { e.preventDefault(); e.returnValue = ""; } });
      document.addEventListener("keydown", (e) => this.onKey(e));
      if (this.draft) {
        this.pl = { key: "", title: draftTitle || "New playlist", type: kind, smart: false, summary: "" };
        this.items = []; this.savedKeys = [];
        this.buildTable();
        return;
      }
      await this.reload();
    },

    async reload(force = false) {
      if (!force && this.dirty && !confirm("Throw away your unsaved changes and reload from Plex?")) return;
      this.loadError = "";
      try {
        const r = await PM.get(`/playlists/api/pl/${this.key}?user=${encodeURIComponent(this.user)}`);
        this.pl = r.playlist;
        this.items = r.items.map(it => ({ ...it, _id: `i${NEXT_ID++}` }));
        this.savedKeys = this.keys(); this.base = r.fingerprint; this.undoStack = [];
        this.loadError = r.error || "";
        if (this.loadError && this.pl.smart) this.loadRepair();
        document.title = `${this.pl.title} · StaticFree`;
        this.buildTable();
      } catch (e) { this.loadError = e.message; }
    },

    // ---- table ---------------------------------------------------------------
    columns() {
      const thumb = (cell) => { const t = cell.getValue(); return t ? `<img class="cell-thumb" loading="lazy" src="${PL.thumbUrl(this.user, t, 56)}">` : ""; };
      const dur = (cell) => PM.fmtDuration(cell.getValue());
      const date = (cell) => cell.getValue() ? new Date(cell.getValue() * 1000).toLocaleDateString() : "";
      const stars = (cell) => { const v = cell.getValue(); return v ? "★".repeat(Math.round(v / 2)) : ""; };
      const common = { headerSortTristate: true };
      const type = this.pl?.type;
      const kinds = new Set(this.items.map(i => i.type));
      const music = type === "music" || kinds.has("track");
      const episodes = kinds.has("episode") || (type === "video" && !kinds.size);
      const cols = [];
      if (this.phone) return this.phoneColumns(thumb, dur);
      if (this.editable) cols.push({ rowHandle: true, formatter: "handle", headerSort: false, width: 30, minWidth: 30, resizable: false });
      cols.push({ title: "#", field: "pos", width: 64, hozAlign: "right", ...common });
      cols.push({ title: "", field: "thumb", formatter: thumb, width: 50, headerSort: false, cssClass: "cell-tight" });
      cols.push({ title: "Title", field: "title", minWidth: 200, ...common });
      if (music) {
        cols.push({ title: "Artist", field: "artist", minWidth: 140, ...common });
        cols.push({ title: "Album", field: "album", minWidth: 140, ...common });
      }
      if (episodes) {
        cols.push({ title: "Show", field: "show", minWidth: 140, ...common });
        cols.push({ title: "S", field: "season", width: 56, hozAlign: "right", ...common });
        cols.push({ title: "E", field: "episode", width: 56, hozAlign: "right", ...common });
      }
      cols.push({ title: "Year", field: "year", width: 76, hozAlign: "right", ...common });
      if (!music) cols.push({ title: "Released", field: "aired", width: 110, ...common });
      cols.push({ title: "Length", field: "duration", formatter: dur, width: 88, hozAlign: "right", ...common });
      if (music) cols.push({ title: "Rating", field: "rating", formatter: stars, width: 90, ...common });
      if (!music) cols.push({ title: "Watched", field: "watched", formatter: "tickCross", formatterParams: { crossElement: "" }, width: 90, hozAlign: "center", ...common });
      cols.push({ title: "Plays", field: "plays", width: 76, hozAlign: "right", ...common });
      cols.push({ title: music ? "Last played" : "Last watched", field: "last_played", formatter: date, width: 118, ...common });
      cols.push({ title: "Added to library", field: "added", formatter: date, width: 130, ...common });
      return cols;
    },

    // Phone: one compact two-line cell per item (like the Plex app's track lists), a drag handle and a ⋯ button
    // that opens the same menu as right-click on desktop.
    phoneColumns(thumb, dur) {
      const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
      const sub = (d) => d.type === "episode"
        ? [d.show, (d.season != null && d.episode != null) ? `S${String(d.season).padStart(2, "0")}E${String(d.episode).padStart(2, "0")}` : ""]
        : d.type === "track" ? [d.artist, d.album] : [d.year];
      const two = (cell) => { const d = cell.getRow().getData();
        return `<div class="m-t">${esc(d.title)}</div><div class="m-s">${esc(sub(d).filter(Boolean).join(" · "))}</div>`; };
      const dots = () => `<span class="m-more" aria-label="More">⋯</span>`;
      const cols = [];
      if (this.editable && !this.grouped) cols.push({ rowHandle: true, formatter: "handle", headerSort: false, width: 34, minWidth: 34, resizable: false });
      cols.push({ title: "", field: "thumb", formatter: thumb, width: 50, headerSort: false, cssClass: "cell-tight" });
      cols.push({ title: "Title", field: "title", formatter: two, headerSort: false, minWidth: 120, cssClass: "m-cell" });
      cols.push({ title: "", field: "duration", formatter: dur, width: 54, hozAlign: "right", headerSort: false, cssClass: "m-dur" });
      if (this.editable) cols.push({ title: "", field: "_more", formatter: dots, width: 40, headerSort: false, hozAlign: "center",
        cssClass: "m-more-cell", clickMenu: (e, cell) => this.rowMenu(cell.getRow()) });
      return cols;
    },

    renumber() { this.items.forEach((it, i) => { it.pos = i + 1; }); },

    buildTable() {
      this.renumber();
      if (TABLE) { try { TABLE.destroy(); } catch {} TABLE = null; }
      // Looked up by id, not $refs: methods are also called from the library pane, whose $refs differ.
      const el = document.getElementById("pl-table");
      TABLE = new Tabulator(el, {
        data: this.items, index: "_id", height: "100%", layout: "fitColumns", reactiveData: false,
        columns: this.columns(), selectableRows: true, selectableRowsRangeMode: "click",
        movableRows: !!this.editable && !this.grouped,
        placeholder: this.loadError ? "" : (this.draft ? (this.phone ? "Tap + Add to pick songs or videos from your library."
          : "Drag songs or videos here from your library, or select them and click Add.") : "This playlist is empty."),
        persistence: this.phone ? false : { columns: ["width", "visible"] }, persistenceID: `pm2-${this.pl?.type}`,
        headerVisible: !this.phone,
        rowFormatter: (row) => { row.getElement().dataset.id = row.getData()._id; },
        groupBy: this.grouped ? (d) => d.show ? `${d.show} · Season ${d.season ?? "?"}` : (d.type === "movie" ? "Movies" : "Other") : false,
        groupStartOpen: false,
        groupHeader: (value, count, data) => `${PM.esc(value)} <span class="faint">(${count} ${count === 1 ? "item" : "items"} · ${PM.fmtLong(data.reduce((a, b) => a + (b.duration || 0), 0))})</span>`,
        rowContextMenu: (e, row) => this.rowMenu(row),
      });
      TABLE.on("dataSorted", (sorters) => {
        const s = sorters[0];
        if (!s || (s.field === "pos" && s.dir === "asc")) { if (!this.viewMode) this.sortedBy = ""; return; }
        this.viewMode = "";
        this.sortedBy = s.column.getDefinition().title + (s.dir === "desc" ? " (descending)" : "");
      });
      TABLE.on("rowSelectionChanged", (rows) => { this.selCount = rows.length; });
      TABLE.on("dataFiltered", (_f, rows) => { this.filtered = this.filter ? rows.length : null; });
      TABLE.on("rowMoved", () => this.onRowMoved());
      el.ondragover = (e) => { if (e.dataTransfer.types.includes("application/x-pm-items")) { e.preventDefault(); this.dropHint = true; } };
      el.ondragleave = () => { this.dropHint = false; };
      el.ondrop = (e) => this.onDrop(e);
      this.updateTotals();
    },

    refresh() {
      this.renumber();
      TABLE?.replaceData(this.viewMode ? this.sortedItems(this.viewMode) : this.items);
      this.updateTotals();
    },

    // ---- view: "Sort by", group by show, keep sorted ------------------------------
    // Same orders as the server's autosort (services/autosort.py) plus a few view-only ones.
    VIEW_SORTS: {
      added_desc: "Order added (newest first)", added_asc: "Order added (oldest first)", title: "Title (A–Z)",
      artist: "Artist, album, track", show: "Show, season, episode", released: "Release / air date (oldest first)",
      released_desc: "Release / air date (newest first)", plays: "Most played", last_played: "Recently played",
      library_added: "Recently added to library", length: "Longest first",
    },
    viewSorts() {
      const kinds = new Set(this.items.map(i => i.type));
      return Object.entries(this.VIEW_SORTS).filter(([id]) =>
        !(id === "artist" && !kinds.has("track")) && !(id === "show" && !kinds.has("episode"))
        && !(id.startsWith("released") && kinds.has("track") && kinds.size === 1));
    },
    sortedItems(mode) {
      const low = (v) => String(v ?? "").toLowerCase();
      const rel = (i) => String(i.aired || (i.year ? String(i.year).padStart(4, "0") : "9999"));
      const big = 1e15;
      const keyFns = {
        added_desc: (i) => [-(i.pid || big)], added_asc: (i) => [i.pid || big], title: (i) => [low(i.title)],
        artist: (i) => [low(i.album_artist || i.artist), i.year || 0, low(i.album), i.disc || 0, i.track || 0],
        show: (i) => [low(i.show || i.title), i.season || 0, i.episode || 0],
        released: (i) => [rel(i), low(i.show), i.season || 0, i.episode || 0],
        released_desc: (i) => [rel(i)], plays: (i) => [-(i.plays || 0)], last_played: (i) => [-(i.last_played || 0)],
        library_added: (i) => [-(i.added || 0)], length: (i) => [-(i.duration || 0)],
      };
      const fn = keyFns[mode];
      const withIdx = this.items.map((it, n) => [fn(it), n, it]);
      const cmp = (a, b) => { for (let k = 0; k < a.length; k++) { if (a[k] < b[k]) return -1; if (a[k] > b[k]) return 1; } return 0; };
      withIdx.sort((x, y) => (mode === "released_desc" ? -cmp(x[0], y[0]) : cmp(x[0], y[0])) || x[1] - y[1]);
      return withIdx.map(x => x[2]);
    },
    setView(mode) {
      if (!TABLE) return;
      TABLE.clearSort();
      this.viewMode = mode || "";
      this.sortedBy = mode ? this.VIEW_SORTS[mode] : "";
      TABLE.replaceData(mode ? this.sortedItems(mode) : this.items);
    },
    canKeepSorted() { return this.editable && !this.draft && ["added_desc", "released", "released_desc", "artist", "show", "title"].includes(this.viewMode); },
    async keepSortedOn() {
      if (this.dirty) return PM.toast("Save or discard your changes first.");
      await this.autosortCall(this.viewMode, `This playlist now stays sorted: ${this.VIEW_SORTS[this.viewMode]}. New items move into place within a few minutes.`);
    },
    async autosortCall(mode, msg) {
      this.saving = true; this.saveMsg = "Sorting…";
      try {
        const r = await PM.post(`/playlists/api/pl/${this.key}/autosort?user=${encodeURIComponent(this.user)}`, { mode });
        await PM.waitJob(r.job, (j) => this.track(j));
        PM.toast(msg, "ok", 8000);
        this.viewMode = ""; this.sortedBy = "";
        await this.reload(true);
      } catch (e) { PM.error(e); }
      this.saving = false;
    },
    toggleGroup() {
      this.grouped = !this.grouped;
      if (this.grouped && (this.sortedBy || this.viewMode)) this.clearSort();
      this.buildTable();
    },

    // ---- right-click menu, add to / move to / open another playlist ---------------
    rowMenu(row) {
      if (!row.isSelected()) { TABLE.deselectRow(); row.select(); }
      const n = TABLE.getSelectedRows().length, what = n === 1 ? "this item" : `${n} items`;
      const edit = this.editable || this.draft;
      const menu = [];
      if (edit) {
        menu.push({ label: "Move to top", action: () => this.moveSelected("top") });
        menu.push({ label: "Move to bottom", action: () => this.moveSelected("bottom") });
        menu.push({ separator: true });
      }
      if (!this.draft) menu.push({ label: `Add ${what} to another playlist…`, action: () => this.openPicker("add") });
      if (edit && !this.draft) menu.push({ label: `Move ${what} to another playlist…`, action: () => this.openPicker("move") });
      if (edit) {
        menu.push({ separator: true });
        menu.push({ label: `Remove ${what}`, action: () => this.removeSelected() });
      }
      return menu;
    },
    async openPicker(mode) {
      this.menuOpen = false;
      const keys = mode === "open" ? [] : (TABLE?.getSelectedData() || []).map(r => r.key);
      if (mode !== "open" && !keys.length) return PM.toast("Select the items first.");
      if (mode === "move" && this.dirty) return PM.toast("Save or discard your other changes first.");
      this.picker = { mode, q: "", list: [], keys };
      this.modal = "picker";
      try {
        const all = (await PM.get(`/playlists/api/list?user=${encodeURIComponent(this.user)}`)).playlists;
        this.picker.list = all.filter(p => p.key !== this.key && (mode === "open" || (!p.smart && p.type === this.pl.type)))
          .sort((a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base", numeric: true }));
      } catch (e) { PM.error(e); }
    },
    pickerShown() {
      const q = this.picker.q.trim().toLowerCase();
      return this.picker.list.filter(p => !q || p.title.toLowerCase().includes(q));
    },
    async pick(p) {
      const { mode, keys } = this.picker;
      if (mode === "open") {
        if (this.dirty && !confirm("Leave without saving your changes?")) return;
        this.dirtyBypass = true;
        location.href = `/playlists/${p.key}?user=${encodeURIComponent(this.user)}`;
        return;
      }
      this.modal = null; this.saving = true; this.saveMsg = `Adding to "${p.title}"…`;
      try {
        const r = await PM.post(`/playlists/api/pl/${p.key}/append?user=${encodeURIComponent(this.user)}`, { keys });
        const res = (await PM.waitJob(r.job, (j) => this.track(j))).result;
        let msg = `Added ${res.added} to "${p.title}".` + (res.already ? ` ${res.already} were already there.` : "");
        if (mode === "move") {
          const ids = this.selectedIds();
          this.checkpoint();
          this.items = this.items.filter(i => !ids.has(i._id));
          this.refresh();
          msg += " Save to finish taking them out of this playlist.";
        }
        PM.toast(msg, "ok", 8000);
      } catch (e) { PM.error(e); }
      this.saving = false;
    },

    // ---- suggestions (like Spotify's recommended songs) ---------------------------
    async toggleSugg() {
      this.sugg.open = !this.sugg.open;
      setTimeout(() => TABLE?.redraw(), 50);
      if (this.sugg.open && !this.sugg.items.length) await this.loadSugg();
    },
    async loadSugg() {
      if (this.draft) { this.sugg.note = "Save the playlist first, then suggestions appear here."; return; }
      this.sugg.loading = true; this.sugg.note = "";
      try {
        const r = await PM.get(`/playlists/api/pl/${this.key}/suggest?user=${encodeURIComponent(this.user)}`);
        const have = new Set(this.keys());
        this.sugg.items = r.items.filter(i => !have.has(i.key)); this.sugg.note = r.note;
      } catch (e) { this.sugg.note = e.message; }
      this.sugg.loading = false;
    },
    async addSugg(it) {
      await this.addKeys([it.key]);
      this.sugg.items = this.sugg.items.filter(i => i.key !== it.key);
    },
    suggDrag(it, e) { e.dataTransfer.setData("application/x-pm-items", JSON.stringify([it.key])); e.dataTransfer.effectAllowed = "copy"; },

    updateTotals() {
      this.count = this.items.length;
      this.totalMs = this.items.reduce((a, b) => a + (b.duration || 0), 0);
    },

    // ---- local edits (undoable) --------------------------------------------------
    checkpoint() { this.undoStack.push(this.items.slice()); if (this.undoStack.length > 100) this.undoStack.shift(); },
    undo() {
      const prev = this.undoStack.pop();
      if (!prev) return;
      this.items = prev; this.refresh();
    },
    selectedIds() { return new Set((TABLE?.getSelectedData() || []).map(r => r._id)); },
    requireEditable() {
      if (this.editable || this.draft) return true;
      PM.toast(this.pl?.smart ? "Smart playlists can't be edited item by item. Convert it to a regular playlist first." : "This playlist can't be edited.", "error");
      return false;
    },
    removeSelected() {
      if (!this.requireEditable()) return;
      const ids = this.selectedIds();
      if (!ids.size) return PM.toast("Select the items to remove first.");
      this.checkpoint();
      this.items = this.items.filter(i => !ids.has(i._id));
      this.refresh();
      PM.toast(`Removed ${ids.size} ${ids.size === 1 ? "item" : "items"}. Save to keep the change.`);
    },
    moveSelected(where) {
      if (!this.requireEditable()) return;
      if (this.sortedBy || this.grouped) return PM.toast("Go back to the playlist order (and turn off grouping) to move items.", "error");
      const ids = this.selectedIds();
      if (!ids.size) return PM.toast("Select the items to move first.");
      this.checkpoint();
      const sel = this.items.filter(i => ids.has(i._id)), rest = this.items.filter(i => !ids.has(i._id));
      if (where === "top") this.items = sel.concat(rest);
      else if (where === "bottom") this.items = rest.concat(sel);
      else {
        const arr = this.items.slice(), step = where === "up" ? -1 : 1;
        const order = step < 0 ? arr.map((_, i) => i) : arr.map((_, i) => arr.length - 1 - i);
        for (const i of order) {
          const j = i + step;
          if (ids.has(arr[i]._id) && j >= 0 && j < arr.length && !ids.has(arr[j]._id)) [arr[i], arr[j]] = [arr[j], arr[i]];
        }
        this.items = arr;
      }
      this.refresh();
      TABLE.selectRow([...ids]);
    },
    useViewOrder() {
      if (!this.requireEditable()) return;
      const rows = TABLE.getRows("active").map(r => r.getData());
      if (rows.length !== this.items.length) return PM.toast("Clear the search box first so every item is included.", "error");
      this.checkpoint();
      this.items = rows.slice();
      TABLE.clearSort(); this.sortedBy = ""; this.viewMode = "";
      this.refresh();
      PM.toast("Order updated. Save to keep it.");
    },
    clearSort() { TABLE?.clearSort(); this.sortedBy = ""; if (this.viewMode) { this.viewMode = ""; TABLE?.replaceData(this.items); } },
    onRowMoved() {
      if (this.sortedBy || this.filter) {
        PM.toast("Clear the sort and search before dragging rows.", "error");
        this.refresh(); return;
      }
      this.checkpoint();
      this.items = TABLE.getRows().map(r => r.getData());
      this.renumber();
      TABLE.getRows().forEach(r => r.getCell("pos")?.setValue(r.getData().pos, true));
    },
    shuffle() {
      if (!this.requireEditable()) return;
      this.checkpoint();
      const a = this.items.slice();
      for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
      this.items = a; this.refresh();
    },

    // ---- adding from the library --------------------------------------------------
    async addKeys(keys, beforeId = null) {
      if (!this.requireEditable() || !keys.length) return;
      let added;
      try { added = (await PM.post(`/playlists/api/expand?user=${encodeURIComponent(this.user)}`, { keys })).items; }
      catch (e) { return PM.error(e); }
      if (!added.length) return PM.toast("Nothing to add there.");
      const ok = ACCEPTS[this.pl.type] || [];
      const wrong = added.filter(i => !ok.includes(i.type));
      added = added.filter(i => ok.includes(i.type));
      const have = new Set(this.keys());
      const dupes = added.filter(i => have.has(i.key));
      added = added.filter((i, idx) => !have.has(i.key) && added.findIndex(x => x.key === i.key) === idx);
      if (wrong.length) PM.toast(`${wrong.length} ${wrong.length === 1 ? "item doesn't" : "items don't"} fit a ${this.pl.type} playlist and ${wrong.length === 1 ? "was" : "were"} skipped.`, "error");
      if (dupes.length) PM.toast(`${dupes.length} already in this playlist, skipped.`);
      if (!added.length) return;
      this.checkpoint();
      const rows = added.map(it => ({ ...it, _id: `i${NEXT_ID++}`, _new: true }));
      const at = beforeId ? this.items.findIndex(i => i._id === beforeId) : (this.addTop ? 0 : -1);
      if (at >= 0) this.items.splice(at, 0, ...rows); else this.items.push(...rows);
      this.refresh();
      if (!TABLE.getColumns().length || (this.items.length === rows.length)) this.buildTable();
      PM.toast(`Added ${rows.length} ${rows.length === 1 ? "item" : "items"}. Save to keep the change.`);
    },
    onDrop(e) {
      e.preventDefault(); this.dropHint = false;
      let keys;
      try { keys = JSON.parse(e.dataTransfer.getData("application/x-pm-items")); } catch { return; }
      const rowEl = document.elementFromPoint(e.clientX, e.clientY)?.closest(".tabulator-row");
      const before = rowEl && !this.sortedBy && !this.filter ? rowEl.dataset.id : null;
      this.addKeys(keys, before);
    },

    // ---- saving ------------------------------------------------------------------------
    async save() {
      if (!this.dirty || this.saving) return;
      if (!this.draft && !this.items.length) return PM.toast("A playlist needs at least one item. Use Delete playlist if you want it gone.", "error");
      this.saving = true; this.saveProgress = 0; this.saveMsg = "Saving…";
      try {
        if (this.draft) {
          const r = await PM.post(`/playlists/api/create?user=${encodeURIComponent(this.user)}`, { title: this.pl.title, keys: this.keys() });
          const job = await PM.waitJob(r.job, (j) => this.track(j));
          this.dirtyBypass = true;
          location.href = `/playlists/${job.result.key}?user=${encodeURIComponent(this.user)}`;
          return;
        }
        const r = await PM.post(`/playlists/api/pl/${this.key}/sync?user=${encodeURIComponent(this.user)}`, { target: this.keys(), base: this.base, reason: "Before your edit" });
        const job = await PM.waitJob(r.job, (j) => this.track(j));
        const res = job.result || {};
        this.lastSnapshot = res.snapshot;
        await this.reload(true);
        let msg = "Saved.";
        if (res.skipped) msg += ` ${res.skipped} ${res.skipped === 1 ? "item wasn't" : "items weren't"} accepted by Plex (already in the playlist, or not available to this user).`;
        PM.toast(msg, "ok");
      } catch (e) { PM.error(e); }
      this.saving = false;
    },
    track(job) { this.saveProgress = job.total ? Math.round(100 * job.progress / job.total) : 0; this.saveMsg = job.message || "Saving…"; },
    discard() { if (confirm("Throw away your unsaved changes?")) { if (this.draft) { location.href = "/playlists/"; return; } this.reload(true); } },
    async undoSave() {
      if (!this.lastSnapshot) return;
      await this.runJob(`/playlists/api/pl/${this.key}/restore/${this.lastSnapshot}`, "Putting the previous version back…");
      this.lastSnapshot = null;
    },
    async runJob(url, msg, body) {
      this.saving = true; this.saveMsg = msg; this.saveProgress = 0;
      try {
        const r = await PM.post(`${url}?user=${encodeURIComponent(this.user)}`, body || {});
        const job = await PM.waitJob(r.job, (j) => this.track(j));
        await this.reload(true);
        PM.toast("Done.", "ok");
        return job;
      } catch (e) { PM.error(e); }
      finally { this.saving = false; }
    },

    // ---- playlist-level actions ------------------------------------------------------
    openDetails() { this.details = { title: this.pl.title, summary: this.pl.summary || "" }; this.modal = "details"; this.menuOpen = false; },
    async saveDetails() {
      if (this.draft) { this.pl.title = this.details.title.trim() || this.pl.title; this.modal = null; return; }
      try {
        await PM.post(`/playlists/api/pl/${this.key}/details?user=${encodeURIComponent(this.user)}`, this.details);
        this.pl.title = this.details.title.trim(); this.pl.summary = this.details.summary;
        document.title = `${this.pl.title} · StaticFree`;
        this.modal = null; PM.toast("Details saved.", "ok");
      } catch (e) { PM.error(e); }
    },
    async uploadCover(ev) {
      const f = ev.target.files[0];
      if (!f) return;
      const fd = new FormData(); fd.append("file", f);
      try { await PM.api("POST", `/playlists/api/pl/${this.key}/poster?user=${encodeURIComponent(this.user)}`, fd); PM.toast("Cover updated. Plex may take a moment to show it.", "ok"); }
      catch (e) { PM.error(e); }
      ev.target.value = "";
    },
    async duplicate(title) {
      this.menuOpen = false;
      title = title ?? prompt("Name for the copy:", `${this.pl.title} (copy)`);
      if (!title) return;
      this.saving = true; this.saveMsg = "Copying…";
      try {
        const r = await PM.post(`/playlists/api/pl/${this.key}/copy?user=${encodeURIComponent(this.user)}`, { title });
        const job = await PM.waitJob(r.job, (j) => this.track(j));
        PM.toast("Copy created.", "ok");
        location.href = `/playlists/${job.result.key}?user=${encodeURIComponent(this.user)}`;
      } catch (e) { PM.error(e); this.saving = false; }
    },
    convertSmart() { this.duplicate(`${this.pl.title} (regular)`); },
    async remove() {
      this.menuOpen = false;
      if (!confirm(`Delete "${this.pl.title}"? You can restore it later from "Recently deleted".`)) return;
      try {
        await PM.del(`/playlists/api/pl/${this.key}?user=${encodeURIComponent(this.user)}`);
        this.dirtyBypass = true; this.items = []; this.savedKeys = [];
        location.href = `/playlists/?user=${encodeURIComponent(this.user)}&deleted=1`;
      } catch (e) { PM.error(e); }
    },
    async openHistory() {
      this.menuOpen = false; this.modal = "history"; this.history = [];
      try { this.history = (await PM.get(`/playlists/api/pl/${this.key}/history?user=${encodeURIComponent(this.user)}`)).history; }
      catch (e) { PM.error(e); }
    },
    async restore(id) {
      if (!confirm("Put this version back? The current version is saved to History first.")) return;
      this.modal = null;
      await this.runJob(`/playlists/api/pl/${this.key}/restore/${id}`, "Restoring…");
    },
    async loadRepair() {
      try { this.repair = await PM.get(`/playlists/api/pl/${this.key}/smart-repair?user=${encodeURIComponent(this.user)}`); }
      catch { this.repair = null; }
    },
    async doRepair() {
      try {
        await PM.post(`/playlists/api/pl/${this.key}/smart-repair?user=${encodeURIComponent(this.user)}`, { section: this.repairSection });
        PM.toast("Smart playlist now uses that library.", "ok");
        this.reload(true);
      } catch (e) { PM.error(e); }
    },

    // ---- progress mode ---------------------------------------------------------------------
    async progressCall(path, body, doneMsg) {
      this.menuOpen = false;
      if (this.dirty) return PM.toast("Save or discard your changes first.");
      this.saving = true; this.saveMsg = "Working…";
      try {
        const r = await PM.post(`/playlists/api/pl/${this.key}/${path}?user=${encodeURIComponent(this.user)}`, body);
        await PM.waitJob(r.job, (j) => this.track(j));
        PM.toast(doneMsg, "ok", 7000);
        this.reload(true);
      } catch (e) { PM.error(e); }
      this.saving = false;
    },
    progressOn() {
      if (!confirm("Turn on progress mode?\n\nEvery few minutes, items you've watched are taken out of this playlist in Plex, so pressing play always starts at the next one. StaticFree remembers the full list. Reset or Turn off puts everything back.")) return;
      this.progressCall("progress", { on: true }, "Progress mode is on.");
    },
    progressReset() { this.progressCall("progress/reset", {}, "Everything is back in the playlist."); },
    progressOff() { this.progressCall("progress", { on: false }, "Progress mode is off. Everything is back in the playlist."); },

    // ---- sharing -------------------------------------------------------------------------
    allUsers: [], links: [], shareTo: [], shareLinked: true, access: {}, accessLoading: false,
    async openShare() {
      this.menuOpen = false; this.modal = "share"; this.shareTo = []; this.access = {}; this.accessLoading = true;
      const q = `?user=${encodeURIComponent(this.user)}`;
      try {
        const [u, l] = await Promise.all([PM.get("/api/users"), PM.get(`/playlists/api/pl/${this.key}/links${q}`)]);
        this.allUsers = u.users; this.links = l.links;
        this.access = (await PM.get(`/playlists/api/pl/${this.key}/access${q}`)).access;
      } catch (e) { PM.error(e); }
      this.accessLoading = false;
    },
    shareUsers() {   // the person whose playlist this is first, then everyone else
      return [...this.allUsers.filter(u => u.id === this.user), ...this.allUsers.filter(u => u.id !== this.user)];
    },
    canShare(u) { const a = this.access[u.id]; return !!a && !a.error && a.available > 0; },
    accessLine(u) {
      const a = this.access[u.id];
      if (!a) return "";
      if (a.error) return "Couldn't check their access: " + a.error;
      if (a.available === 0) return `Can't see any of it (no access to ${a.missing.join(", ") || "these libraries"})`;
      if (a.available < a.total) return `Can see ${a.available} of ${a.total} items (no access to ${a.missing.join(", ")})`;
      return a.total ? `Can see all ${a.total} items` : "Can see it";
    },
    async doShare() {
      this.modal = null; this.saving = true; this.saveMsg = "Copying…";
      const name = (id) => id === "owner" ? "you" : (this.allUsers.find(u => u.id === id)?.title || id);
      try {
        const r = await PM.post(`/playlists/api/pl/${this.key}/share?user=${encodeURIComponent(this.user)}`, { users: this.shareTo, linked: this.shareLinked });
        const job = await PM.waitJob(r.job, (j) => this.track(j));
        const res = job.result.results, ok = res.filter(x => x.ok), bad = res.filter(x => !x.ok);
        const skipped = ok.reduce((n, x) => n + (x.skipped || 0), 0);
        bad.forEach(b => PM.toast(`No copy for ${name(b.user)}: ${b.error}`, "error", 9000));
        const here = ok.find(x => x.user === this.user && x.key);
        if (ok.length === 1 && here && !here.updated) {   // just a second copy for the same person: open it
          this.dirtyBypass = true;
          location.href = `/playlists/${here.key}?user=${encodeURIComponent(this.user)}`;
          return;
        }
        let msg = `Made ${ok.length} ${ok.length === 1 ? "copy" : "copies"}.`;
        if (skipped) msg += ` ${skipped} items were left out where that person can't see them.`;
        if (ok.length) PM.toast(msg, "ok", 8000);
      } catch (e) { PM.error(e); }
      this.saving = false;
    },
    async linkSync(l) {
      try { const r = await PM.post(`/playlists/api/links/${l.id}/sync`); await PM.waitJob(r.job); PM.toast("Updated.", "ok"); this.openShare(); }
      catch (e) { PM.error(e); }
    },
    async linkRemove(l, del) {
      const who = l.dst_user === "owner" ? "your" : `${l.dst_title}'s`;
      if (del && !confirm(`Delete ${who} copy of this playlist?`)) return;
      try { await PM.post(`/playlists/api/links/${l.id}/remove`, { delete_copy: del }); PM.toast(del ? "That copy was deleted." : "It won't be updated any more. The copy stays.", "ok"); this.openShare(); }
      catch (e) { PM.error(e); }
    },

    // ---- duplicates & split --------------------------------------------------------
    dupes: [], dupeChoice: {}, splitHours: 24, splitCount: 0, splitMode: "hours",
    async openDupes() {
      this.menuOpen = false;
      if (!this.items.length) return PM.toast("This playlist is empty.");
      try {
        const slim = this.items.map(i => ({ key: i.key, type: i.type, title: i.title, artist: i.artist, album_artist: i.album_artist,
          show: i.show, season: i.season, episode: i.episode, year: i.year, duration: i.duration, bitrate: i.bitrate, guid: i.guid }));
        const groups = (await PM.post("/playlists/api/dupes", { items: slim })).groups;
        this.dupes = groups.map(g => g.map(i => this.items[i]));
        this.dupeChoice = {};
        this.dupes.forEach((g, n) => { this.dupeChoice[n] = g[0]._id; });
        this.modal = "dupes";
      } catch (e) { PM.error(e); }
    },
    keepAll(rule) {
      this.dupes.forEach((g, n) => {
        this.dupeChoice[n] = rule === "best" ? g.reduce((a, b) => ((b.bitrate || 0) > (a.bitrate || 0) ? b : a))._id : g[0]._id;
      });
    },
    dupeRemovals() { return this.dupes.reduce((n, g) => n + g.length - 1, 0); },
    applyDupes() {
      if (!this.requireEditable()) return;
      const drop = new Set();
      this.dupes.forEach((g, n) => g.forEach(it => { if (it._id !== this.dupeChoice[n]) drop.add(it._id); }));
      this.checkpoint();
      this.items = this.items.filter(i => !drop.has(i._id));
      this.refresh(); this.modal = null;
      PM.toast(`Removed ${drop.size} duplicates. Save to keep the change.`);
    },
    async doSplit() {
      if (this.dirty) return PM.toast("Save or discard your changes first. Split uses the saved playlist.", "error");
      const body = this.splitMode === "hours" ? { hours: this.splitHours } : { count: this.splitCount };
      this.modal = null;
      this.saving = true; this.saveMsg = "Splitting…";
      try {
        const r = await PM.post(`/playlists/api/pl/${this.key}/split?user=${encodeURIComponent(this.user)}`, body);
        const job = await PM.waitJob(r.job, (j) => this.track(j));
        PM.toast(`Created ${job.result.created.length} playlists. The original is unchanged.`, "ok");
      } catch (e) { PM.error(e); }
      this.saving = false;
    },

    applyFilter() {
      const q = this.filter.trim().toLowerCase();
      if (!TABLE) return;
      if (!q) { TABLE.clearFilter(); this.filtered = null; return; }
      const fields = ["title", "artist", "album", "album_artist", "show", "year"];
      TABLE.setFilter((row) => fields.some(f => String(row[f] ?? "").toLowerCase().includes(q)));
    },

    onKey(e) {
      const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); this.save(); return; }
      if (typing || this.modal) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); this.undo(); }
      else if (e.key === "Delete" || e.key === "Backspace") { if (this.selCount) { e.preventDefault(); this.removeSelected(); } }
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") { e.preventDefault(); TABLE?.selectRow("active"); }
      else if (e.key === "Escape") { TABLE?.deselectRow(); }
    },
  };
}
