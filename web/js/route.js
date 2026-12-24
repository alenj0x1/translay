"use strict";
// Where you are, in the address (#/…): on reload you return there and the browser's
// back/forward work. Uses the globals from library.js and app.js.
//   #/                       home
//   #/c/<collection>         a collection, playlist, channel or category
//   #/video/<id>             the player with that video
//   #/queue                  the Queue screen
//   #/settings/<section>

const route = { pending: location.hash, restored: false, applying: false };

function routeNow() {
  const view = currentView();
  if (view === "player") return state.videoId && lib.videos[state.videoId] ? `#/video/${encodeURIComponent(state.videoId)}` : "#/";
  if (view === "queue") return "#/queue";
  if (view === "prefs") return lib.prefSec && lib.prefSec !== "home" ? `#/settings/${encodeURIComponent(lib.prefSec)}` : "#/settings";
  return lib.sel && lib.sel !== "home" ? `#/c/${encodeURIComponent(lib.sel)}` : "#/";
}

// called after each change of view, collection, section or video
function syncRoute() {
  if (!route.restored || route.applying) return;
  const h = routeNow();
  if (h === (location.hash || "#/")) return;
  history.pushState(null, "", h === "#/" ? location.pathname + location.search : h);
}

function applyRoute(hash) {
  const [, kind, arg] = (hash || "").match(/^#\/([^/]*)\/?(.*)$/) || [];
  const id = arg ? decodeURIComponent(arg) : "";
  route.applying = true;
  try {
    if (kind === "video" && lib.videos[id]) {
      if (state.videoId !== id) playItem(id);
      else setView("player");
    } else if (kind === "queue") {
      setView("queue");
    } else if (kind === "settings" && can("owner")) {  // guests: the library
      lib.prefSec = id || "home";
      setView("prefs");
      if (typeof renderPrefs === "function") renderPrefs();
    } else {
      lib.sel = kind === "c" && lib.collections.some((c) => c.id === id) ? id : "home";
      lib.picked.clear();
      if (typeof closeSearch === "function") closeSearch();
      if (currentView() !== "library") setView("library");
      else renderLibrary();
    }
  } finally {
    route.applying = false;
  }
}

// the first time the library arrives: go back to where you were
function routeRestore() {
  if (route.restored) return;
  route.restored = true;
  if (route.pending && route.pending !== "#/") applyRoute(route.pending);
  // a just-requested video is still loading: its address stays the same
  const h = /^#\/video\//.test(route.pending) && currentView() === "player" ? route.pending : routeNow();
  history.replaceState(null, "", h === "#/" ? location.pathname + location.search : h);
}

addEventListener("popstate", () => { if (route.restored) applyRoute(location.hash); });
