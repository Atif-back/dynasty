/* Service worker /m/ (F12): офлайн-кэш статики экранов вахтовика и инструктора.
   Статика — сначала сеть (свежая версия с сервера лагеря), при отсутствии связи — из кэша.
   Запросы /api/ не кэшируются: запись и отметки идут только на сервер. Внешних адресов нет. */
"use strict";

var CACHE = "jeruy-m-v1";
var ASSETS = [
  "/m/",
  "/m/index.html",
  "/m/app.js",
  "/m/m.css",
  "/m/manifest.webmanifest",
  "/m/icons/icon-192.png",
  "/m/icons/icon-512.png",
  "/css/fonts.css",
  "/ds/colors_and_type.css",
  "/ds/fonts/Onest-VariableFont_wght.ttf",
  "/ds/assets/logo-color-black.svg",
  "/ds/assets/favicon-color.svg"
];

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(ASSETS); }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k !== CACHE; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

self.addEventListener("fetch", function (e) {
  var req = e.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname.indexOf("/api/") === 0) return;
  e.respondWith(fetch(req).then(function (res) {
    if (res && res.ok && res.type === "basic") {
      var copy = res.clone();
      caches.open(CACHE).then(function (c) { c.put(req, copy); });
    }
    return res;
  }).catch(function () {
    return caches.match(req, { ignoreSearch: true }).then(function (hit) {
      if (hit) return hit;
      if (req.mode === "navigate") return caches.match("/m/index.html");
      return Response.error();
    });
  }));
});
