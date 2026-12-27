// The app's service worker: the shell from the phone, the data from the network (the last copy
// when there is none), and the notifications. export.py writes VERSION and SHELL.
"use strict";
const VERSION = "__VERSION__", SHELL = ["__SHELL__"];
const SHELL_CACHE = "shell-" + VERSION, DATA = "data", IMAGES = "images", IMAGES_MAX = 160, LOGOS = "logos", LOGOS_MAX = 1200;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL.map((u) => new Request(u, {cache: "reload"}))))
    .then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) if (name.startsWith("shell-") && name !== SHELL_CACHE) await caches.delete(name);
    await self.clients.claim();
  })());
});

async function data(request) {
  const cache = await caches.open(DATA);
  try {
    const answer = await fetch(request);
    if (answer.status === 401) await forget();
    else if (answer.ok) await cache.put(request, answer.clone());
    else if (answer.status >= 500) throw new Error("server");
    return answer;
  } catch (error) {
    const kept = await cache.match(request);
    if (!kept) return error.message === "server" ? new Response('{"error":"source"}', {status: 502}) : Response.error();
    const headers = new Headers(kept.headers);
    headers.set("X-Kept", "1");                        // the screen says that it is an old copy
    return new Response(kept.body, {status: 200, headers});
  }
}

async function image(request, name = IMAGES, most = IMAGES_MAX) {
  const cache = await caches.open(name), kept = await cache.match(request);
  if (kept) return kept;
  const answer = await fetch(request);
  if (answer.ok) {
    await cache.put(request, answer.clone());
    const all = await cache.keys();
    for (const old of all.slice(0, Math.max(0, all.length - most))) await cache.delete(old);
  }
  return answer;
}

async function forget() {
  await caches.delete(DATA);
  await caches.delete(IMAGES);
  await caches.delete(LOGOS);
}

self.addEventListener("fetch", (event) => {
  const {request} = event, url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname === "/api/app") {
    const logo = (url.searchParams.get("path") || "").startsWith("logos/");
    event.respondWith(url.searchParams.get("op") !== "image" ? data(request) : logo ? image(request, LOGOS, LOGOS_MAX) : image(request));
  } else if (!url.pathname.startsWith("/api/")) {
    const page = request.mode === "navigate";
    event.respondWith(caches.open(SHELL_CACHE).then((c) => c.match(page ? "/" : request)).then((kept) => kept || fetch(request)));
  }
});

self.addEventListener("message", (event) => {
  if (event.data === "forget") event.waitUntil(forget());
});

self.addEventListener("push", (event) => {
  let message = {};
  try { message = event.data.json(); } catch { /* shown as a plain update */ }
  event.waitUntil((async () => {
    await self.registration.showNotification(message.title || "עדכון חדש מהבוט", {
      body: message.body || "", tag: message.id || "update", dir: "rtl", lang: "he",
      icon: "/icons/icon-192.png", badge: "/icons/badge-96.png", data: {id: message.id || ""},
    });
    for (const client of await self.clients.matchAll({type: "window"})) client.postMessage("new");
    if (self.navigator.setAppBadge) await self.navigator.setAppBadge().catch(() => {});
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const id = event.notification.data.id, target = id ? "/#/item/" + id : "/";
  event.waitUntil((async () => {
    const [open] = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    if (!open) return self.clients.openWindow(target);
    await open.focus();
    open.postMessage({go: target.slice(1)});
  })());
});
