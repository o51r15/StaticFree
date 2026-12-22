// Playlist tool helpers shared by the library and editor pages.
const PL = (() => {
  const ICONS = {
    music: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
    video: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="5" width="15" height="14" rx="2"/><path d="m22 8-5 4 5 4z"/></svg>',
    photo: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-5L5 21"/></svg>',
  };
  function initialUser() {
    const fromUrl = new URLSearchParams(location.search).get("user");
    // Always start on your own playlists; someone else's are only ever opened on purpose (by link).
    try { localStorage.removeItem("pm-user"); } catch {}
    return fromUrl || "owner";
  }
  function thumbUrl(user, path, w = 120) {
    return `/playlists/api/thumb?user=${encodeURIComponent(user)}&w=${w}&path=${encodeURIComponent(path)}`;
  }
  function typeIcon(p) { return ICONS[p.type] || ICONS.video; }
  // Same breakpoint as the phone layout in app.css.
  function phone() { try { return matchMedia("(max-width: 760px)").matches; } catch { return false; } }
  return { initialUser, thumbUrl, typeIcon, ICONS, phone };
})();
