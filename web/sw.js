/*
 * Vinyl Watch service worker: shows the notifications sent by the daily run
 * (see push.py) and opens the app when one is tapped. No offline caching.
 */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; }
  catch { d = { body: event.data ? event.data.text() : "" }; }
  // iPhone requires every push to show a notification.
  event.waitUntil(self.registration.showNotification(d.title || "Vinyl Watch", {
    body: d.body || "New records from your wantlist are in stock.",
    icon: "icon-192.png",
    badge: "icon-192.png",
    tag: d.tag || "vinyl-watch",
    data: { url: d.url || "./" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL((event.notification.data && event.notification.data.url) || "./", self.registration.scope).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const w of wins) {
      if ("focus" in w) {
        await w.focus();
        if ("navigate" in w) await w.navigate(url).catch(() => {});
        return;
      }
    }
    await self.clients.openWindow(url);
  })());
});
