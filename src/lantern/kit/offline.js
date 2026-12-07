// offline.js: the service worker that keeps a copy of the whole site on the reader's device, so
// what was published before the connection went can still be read (DESIGN.md §3.4, §7.1). The
// renderer puts it at the site's top, so it answers for every page.
//
// Saving: the build lists the site's files in offline.json, each with a hash, under a version.
// When a page asks (lantern.js, on every visit), the worker saves the list's version, unless it
// has it, as a cache of its own: a file whose hash is unchanged is copied from the last copy, the
// rest are fetched. The list goes in last and marks the copy complete; the older copies are then
// deleted. A save that fails halfway leaves the last complete copy in place, and the next visit
// tries again.
//
// Reading: every request goes to the site first. When the site can't be reached, or hasn't
// answered within WAIT_MS, the copy answers: a page with a note saying it is the saved copy, with
// a Try again link, and the rest of that page's files straight from the copy. The API and LIST are
// never answered from the copy, so a page from the copy can fetch LIST to learn whether the site
// answers again (lantern.js).

const LIST = "offline.json";
const PREFIX = "lantern-offline-";
const WAIT_MS = 4000;
const FETCHES = 6; // files fetched at once while saving
const ROOT = self.registration.scope;
const API = new URL("api/", ROOT).href;
const BODY_TAG = /<body(?![\w-])[^>]*>/i;

let saving = null;
const offlinePages = new Set(); // the pages the copy answered, whose files then come from it too

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("message", (event) => {
  if (event.data === "save") event.waitUntil(save());
});
self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = request.url;
  if (request.method !== "GET" || !url.startsWith(ROOT) || url.startsWith(API) || url === new URL(LIST, ROOT).href) return;
  event.respondWith(answer(event));
});

/** Save the site's newest version; one save at a time. A failed save is tried again on the next visit. */
function save() {
  saving ??= saveSite()
    .catch((error) => console.warn("Lantern: the site wasn't saved for reading offline:", error))
    .finally(() => {
      saving = null;
    });
  return saving;
}

async function saveSite() {
  const response = await fetch(new URL(LIST, ROOT), { cache: "no-cache" });
  if (!response.ok) return;
  const list = await response.json();
  const name = PREFIX + list.version;
  const last = await savedCopy();
  if (last?.name === name) return;
  await caches.delete(name); // what a save cut short left
  const cache = await caches.open(name);
  const paths = Object.keys(list.files);
  let next = 0;
  const fetcher = async () => {
    while (next < paths.length) {
      const path = paths[next++];
      const url = new URL(path, ROOT);
      const kept = last?.list.files[path] === list.files[path] ? await last.cache.match(url) : undefined;
      const file = kept ?? (await fetch(url, { cache: "no-cache" }));
      if (!file.ok) throw new Error(`${path} answered ${file.status}`);
      await cache.put(url, file);
    }
  };
  await Promise.all(Array.from({ length: FETCHES }, fetcher));
  const record = JSON.stringify({ ...list, saved_at: new Date().toISOString() });
  await cache.put(new URL(LIST, ROOT), new Response(record, { headers: { "Content-Type": "application/json" } }));
  for (const other of await caches.keys()) {
    if (other.startsWith(PREFIX) && other !== name) await caches.delete(other);
  }
}

/** The newest complete copy, its cache and its list; null when there is none. */
async function savedCopy() {
  for (const name of (await caches.keys()).reverse()) {
    if (!name.startsWith(PREFIX)) continue;
    const cache = await caches.open(name);
    const list = await cache.match(new URL(LIST, ROOT));
    if (list) return { name, cache, list: await list.json() };
  }
  return null;
}

async function answer(event) {
  const { request } = event;
  const page = request.mode === "navigate";
  if (!page && offlinePages.has(event.clientId)) return (await fromCopy(request, false)) ?? fetch(request);
  const network = fetch(request);
  const first = await Promise.race([
    network.then(() => "answered", () => "failed"),
    new Promise((resolve) => setTimeout(resolve, WAIT_MS, "waiting")),
  ]);
  if (first === "answered") return network;
  const copy = await fromCopy(request, page);
  if (copy !== null) {
    if (page && event.resultingClientId) offlinePages.add(event.resultingClientId);
    return copy;
  }
  return page ? network.catch(notSaved) : network;
}

/** The copy's answer to a request, a page with the note that it is the copy; null when it has none. */
async function fromCopy(request, page) {
  const saved = await savedCopy();
  if (saved === null) return null;
  const url = new URL(request.url);
  url.search = "";
  url.hash = "";
  const file = await saved.cache.match(url);
  if (file === undefined) {
    if (!page || url.pathname.endsWith("/")) return null;
    url.pathname += "/"; // a folder asked for without its slash, as the service redirects it
    return (await saved.cache.match(url)) === undefined ? null : Response.redirect(url.href, 301);
  }
  if (!page || !file.headers.get("Content-Type")?.startsWith("text/html")) return file;
  const when = new Date(saved.list.saved_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  const note =
    '<div class="lt-offline" role="status"><strong>Offline:</strong> this is the copy saved on this device on ' +
    `${when}. Newer notes show once the site can be reached. <a href="">Try again</a></div>`;
  const text = (await file.text()).replace(BODY_TAG, (tag) => tag + note);
  return new Response(text, { status: file.status, statusText: file.statusText, headers: file.headers });
}

/** The page shown for one the copy doesn't hold, while the site can't be reached. */
async function notSaved() {
  const saved = (await savedCopy()) !== null;
  const message = saved
    ? `This page isn't in the copy saved on this device. <a href="${ROOT}">Open the saved home page</a>.`
    : "No copy of the site is saved on this device yet: open the site once while online, and it is saved.";
  const body =
    '<!DOCTYPE html>\n<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">' +
    `<title>Offline - Lantern</title>\n<h1>You're offline</h1>\n<p>${message}</p>\n`;
  return new Response(body, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } });
}
