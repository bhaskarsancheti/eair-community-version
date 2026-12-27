// EAIR's notifications. It only shows them: no page or price is ever kept on the device.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let n = {};
  try { n = e.data.json().notification || {}; } catch { /* shown without details below */ }
  // Always show something: a browser takes the permission away from pages that stay silent.
  e.waitUntil(self.registration.showNotification(n.title || 'EAIR', {
    body: n.body || 'Open EAIR to see it.', tag: n.tag, renotify: !!n.tag, icon: '/static/icon-192.png', data: { url: n.navigate || '/?tab=alerts' },
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || '/', self.location.origin);
  e.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: 'window' })).find(c => new URL(c.url).pathname === '/');
    if (!open) return self.clients.openWindow(url.origin === self.location.origin ? url.href : '/');
    open.postMessage({ tab: 'alerts' }); // without loading the page again: an order may be half typed there
    return open.focus();
  })());
});
