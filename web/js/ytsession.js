"use strict";
// The YouTube session for downloading: connect the account, browser cookies or a file.
// Shares the global scope with app.js (loaded right after it).

/* ------------------------------------------------------------ YouTube session */
// The connected account (vt/ytsession.py): you sign in once in a browser
// window with Translay's own profile and from there it renews itself. Or, by hand,
// import it from a detected browser or upload the exported cookies.txt.
const ytAcc = { status: null, browser: null };
const canConnectYouTube = (a) => !!a?.available && !!a.browsers?.length && state.access.local && state.access.owner;

function connectYouTube(key = ytAcc.browser || ytAcc.status?.browser || ytAcc.status?.browsers?.[0]?.key) {
  send({ type: "yt_connect", browser: key });
}

function renderAccount(a) {
  ytAcc.status = a;
  const browsers = a.browsers || [];
  if (!browsers.some((b) => b.key === ytAcc.browser)) ytAcc.browser = a.browser && browsers.some((b) => b.key === a.browser)
    ? a.browser : browsers[0]?.key || null;
  const name = (browsers.find((b) => b.key === ytAcc.browser) || {}).name || "";
  const acts = $("#yt-acc-acts"), status = $("#yt-acc-status");
  acts.replaceChildren();
  YT_ACCOUNT.hidden = !a.available;
  if (!a.available) return;
  const busy = { connecting: t("Waiting for sign-in…"), renewing: t("Renewing…"), disconnecting: t("Disconnecting…") }[a.busy];
  if (a.connected && !a.expired) {
    acts.append(btn(busy || t("Disconnect"), { icon: "x", disabled: !!busy || !state.access.local,
      onClick: () => send({ type: "yt_disconnect" }) }));
    status.textContent = t("Connected with {browser} · renewed {ago}", { browser: a.browser_name, ago: ago(a.renewed) });
    return;
  }
  if (!browsers.length) {
    status.textContent = t("No compatible browser found (Brave, Chrome, Edge, Vivaldi or Chromium). Use “Upload cookies.txt”.");
    return;
  }
  const label = busy || (a.expired ? t("Reconnect with {name}", { name }) : t("Connect with {name}", { name }));
  const main = btn(label, { icon: "user", variant: "dark", disabled: !!busy || !state.access.local, onClick: () => connectYouTube() });
  acts.append(main);
  if (browsers.length > 1 && !busy) acts.append(btn(t("Another browser"), { icon: "chevron", disabled: !state.access.local,
    onClick: (e) => {
      e.stopPropagation();
      openMenu(browsers.map((b) => ({ label: b.name, check: b.key === ytAcc.browser,
        onClick: () => { ytAcc.browser = b.key; renderAccount(ytAcc.status); } })), e.currentTarget.getBoundingClientRect());
    } }));
  status.textContent = !state.access.local ? t("You can only connect from the computer where Translay runs.")
    : a.busy === "connecting" ? t("Sign in to YouTube in the {name} window and close it.", { name })
    : a.expired ? t("The YouTube session expired") : t("No account connected");
}

function renderCookies(m) {
  if (m.account) renderAccount(m.account);
  if (m.connected_now) toast(t("YouTube account connected. It will be used for downloads."), "ok");
  if (m.disconnected) toast(t("YouTube account disconnected and removed from this computer."), "ok");
  if (m.cancelled) toast(t("The window was closed without signing in to YouTube."), "warn");
  const box = $("#yt-browsers");
  box.replaceChildren();
  for (const b of m.browsers) {
    box.append(el("button", { type: "button", class: "btn sm", text: t("Import from {name}", { name: b.name }), on: { click: () => {
      $("#cookies-status").textContent = t("reading the session from {name}…", { name: b.name });
      send({ type: "cookies_import", browser: b.key });
    } } }));
  }
  const st = m.status || {};
  $("#cookies-status").textContent = st.present
    ? t("Session imported · {count} cookies · {session} · {updated}", { count: st.count, updated: st.updated,
      session: st.logged_in ? t("signed in") : t("not signed in") })
    : t("No session imported");
  if (m.error) toast(m.error);
  if (m.imported) {
    const fromFile = m.imported.source === "file", source = m.imported.source;
    if (m.imported.logged_in) toast(fromFile ? t("YouTube session imported from the file. It will be used for downloads.")
      : t("YouTube session imported from {source}. It will be used for downloads.", { source }), "ok");
    else toast(fromFile ? t("Cookies were imported from the file, but there's no YouTube session signed in. Sign in to YouTube and import again.")
      : t("Cookies were imported from {source}, but there's no YouTube session signed in. Sign in to YouTube and import again.", { source }), "warn");
  }
}

$("#cookies-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  $("#cookies-status").textContent = t("importing the file…");
  try {
    const r = await fetch("/api/cookies", { method: "PUT", body: f });
    if (!r.ok) toast(t("Couldn't import: {error}", { error: await r.text() }));
  } catch (err) {
    toast(t("Couldn't upload the file"));
  }
});
