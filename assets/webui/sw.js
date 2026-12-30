/* DeckDeck Web UI service worker: PWA-режим без кэширования API и HTML.
   index.html и API-запросы всегда идут в сеть (сервер отдаёт их с no-store, а
   состояние/сессии живут в памяти и меняются при перезапуске DeckDeck). */
self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', function (event) {
  /* Только сеть: ничего не кэшируем и не подменяем ответы. */
});
