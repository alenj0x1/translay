// API documentation inside the app (web/api.html). The server provides the routes and events (GET /api/v1 and
// /api/v1/events), already in the app's language; the rest of the texts go through t().
"use strict";

function node(tag, ...kids) {
  const n = document.createElement(tag);
  n.append(...kids);
  return n;
}
// text with `code`, **bold** and [link](#target)
function rich(tag, text) {
  const out = node(tag);
  for (const part of text.split(/(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\))/)) {
    const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
    if (link) { const a = node("a", link[1]); a.href = link[2]; out.append(a); }
    else if (part.startsWith("`") && part.length > 2) out.append(node("code", part.slice(1, -1)));
    else if (part.startsWith("**") && part.length > 4) out.append(node("b", part.slice(2, -2)));
    else out.append(part);
  }
  return out;
}
const section = (...kids) => node("section", ...kids);
const table = (rows) => {
  const box = node("div", node("table", ...rows.map((cells) => node("tr", ...cells))));
  box.className = "wrap";
  return box;
};
const ask = (path) => fetch(path).then((r) => (r.ok ? r.json() : null)).catch(() => null);

(async () => {
  const [index, events] = await Promise.all([ask("/api/v1"), ask("/api/v1/events")]);
  const base = location.origin;
  document.title = t("Translay API");
  const needKey = () => rich("p", t("Open this page while signed in to see the list."));
  document.querySelector("main").append(
    section(node("h1", t("Translay API")),
      rich("p", t("Everything the app does (libraries, importing, the queue, transcripts, exporting) can also be requested over HTTP, and [webhooks](#webhooks) notify you when something happens."))),
    section(node("h2", t("Authentication")),
      rich("p", t("Create a key in **Settings › Access and API › API keys**, for all libraries or one, read or write. Send it with every request:")),
      node("pre", `curl -H "Authorization: Bearer vt_…" ${base}/api/v1/libraries`),
      rich("p", t("From the computer where the app runs, without a key, the API answers as it would to the owner. To connect from other devices, turn on **Access from other devices**."))),
    section(node("h2", t("Routes")),
      index ? table(index.routes.map((r) => [node("td", r.method), node("td", r.path), rich("td", r.description)])) : needKey(),
      node("pre", `# ${t("import a video and put it first in the queue")}\n`
        + 'curl -X POST -H "Authorization: Bearer vt_…" -H "Content-Type: application/json" \\\n'
        + `     -d '{"urls": ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"], "priority": true}' \\\n`
        + `     ${base}/api/v1/libraries/principal/import`),
      rich("p", t("Errors: `401` no valid key, `403` read-only key, `404` not found or not visible, `400` invalid data. The body has `{\"error\": \"…\"}`."))),
    Object.assign(section(node("h2", "Webhooks"),
      rich("p", t("In **Settings › Access and API › Webhooks** add a URL and choose the events and libraries. Each notification is a `POST` with JSON:")),
      node("pre", "POST https://example.com/hook\nX-VT-Event: video.processed\nX-VT-Delivery: 3f9a1c2b4d5e\nX-VT-Signature: sha256=…\n\n"
        + '{"event": "video.processed", "time": 1730000000.0, "vault": "science",\n "data": {"video": "yt_…", "title": "…"}}'),
      rich("p", t("If your server doesn't answer 2xx, it is retried after 10 s, 1 min and 5 min. `queue.changed` and `download.progress` arrive grouped (the latest every 5 s).")),
      rich("p", t("To check that the notification comes from your app, compute the HMAC-SHA256 of the body with the webhook's secret:")),
      node("pre", '# Python\nimport hmac, hashlib\nok = hmac.compare_digest("sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest(),\n'
        + '                         headers["X-VT-Signature"])\n\n// Node\nconst ok = crypto.timingSafeEqual(\n'
        + '  Buffer.from("sha256=" + crypto.createHmac("sha256", SECRET).update(body).digest("hex")),\n  Buffer.from(req.headers["x-vt-signature"]));'),
      events ? table(Object.entries(events).map(([name, what]) => [node("td", node("code", name)), rich("td", what)])) : needKey()),
    { id: "webhooks" }));
  if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
})();
