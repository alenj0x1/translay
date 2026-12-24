"use strict";
// Trash (vt/trash.py): what is deleted is kept for 30 days and can be restored.
// «Undo» in the notice on deleting, and Settings → Trash. Uses the globals of app.js.

const trash = { items: [] };

const TRASH_BLOCK = el("div", { class: "pref trash-pref", id: "pref-trash" },
  el("span", { class: "pref-label", text: t("In the trash") }), el("div", { class: "pref-ctl" }));
i18nTrack(TRASH_BLOCK);  // when the language changes, its texts change too (i18n.js)

const TRASH_ICON = { videos: "film", "library-cleared": "library", library: "folder" };

function daysLeft(x) {
  const d = Math.max(0, Math.ceil((x.expires * 1000 - Date.now()) / 86400000));
  return d === 1 ? t("Deleted tomorrow") : t("Deleted in {n} days", { n: d });
}

function renderTrash() {
  const ctl = TRASH_BLOCK.querySelector(".pref-ctl");
  if (!trash.items.length) {
    ctl.replaceChildren(emptyState("trash", t("The trash is empty"),
      t("Deleted videos and libraries are kept here for 30 days.")));
    return;
  }
  const when = (t) => new Date(t * 1000).toLocaleString(LOCALE, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const rows = trash.items.map((x) => el("div", { class: "trow" },
    el("span", { class: "trow-ic" }, icon(TRASH_ICON[x.kind] || "trash")),
    el("div", { class: "vinfo" },
      el("strong", { text: x.title }),
      el("small", { text: [x.kind === "library" ? "" : x.vault_name,
        x.count ? (x.count === 1 ? t("1 video") : t("{n} videos", { n: x.count })) : "", t("deleted on {fecha}", { fecha: when(x.created) }), daysLeft(x)]
        .filter(Boolean).join(" · ") })),
    el("div", { class: "vacts" },
      btn(t("Restore"), { icon: "undo", size: "sm", onClick: () => send({ type: "trash_restore", id: x.id, vault: x.vault }) }),
      btn(t("Delete forever"), { icon: "trash", size: "sm", variant: "ghost", cls: "icon", title: t("Delete forever"),
        onClick: async () => {
          if (await confirmDlg(t("Delete “{title}” forever?", { title: x.title }), t("This can't be undone."), t("Delete forever"))) {
            send({ type: "trash_purge", id: x.id, vault: x.vault });
          }
        } }))));
  ctl.replaceChildren(el("div", { class: "vrows" }, ...rows), el("div", { class: "acts" },
    btn(t("Empty the trash"), { icon: "trash", size: "sm", variant: "danger", onClick: async () => {
      if (await confirmDlg(t("Empty the trash?"), t("Everything in it is deleted forever."), t("Empty the trash"))) {
        send({ type: "trash_purge", all: true });
      }
    } })));
}

// server messages (web/js/app.js · onMessage)
function trashUpdate(m) {
  trash.items = m.items || [];
  renderTrash();
}
function trashed(m) {
  toast(t("“{title}” was moved to the trash", { title: m.title }), "ok", { label: t("Undo"), onClick: () => send({ type: "trash_restore", id: m.id, vault: m.vault }) });
}
function trashRestored() {
  toast(t("Restored"), "ok");
}
