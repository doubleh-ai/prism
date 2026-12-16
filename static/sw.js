/* Prism Service Worker - offline cache for static assets.
   Network-first for app-shell navigations so deploys cannot get stuck behind
   an old cached / page; cache-first with background update for /static/*. */
const CACHE_NAME = 'prism-shell-v259';
const STATIC_PREFIX = '/static/';

const PRE_CACHE = [
  '/static/prism-mark.svg',
  '/static/agent-mark.svg',
  '/static/favicon.svg',
  '/static/manifest.webmanifest',
  '/static/icons/pwa-180.png',
  '/static/icons/pwa-192.png',
  '/static/icons/pwa-512.png',
  '/static/icons/pwa-maskable-512.png',
  '/static/css/app.css',
  '/static/css/research-library.css',
  '/static/css/research-preferences.css',
  '/static/css/futures.css',
  '/static/css/copilot.css',
  '/static/css/workspace-radar-intel.css',
  '/static/css/workspace-surfaces.css',
  '/static/css/copilot-team.css',
  '/static/css/prism-v4-optical.css',
  '/static/js/futures.js',
  '/static/js/futures-brief.js',
  '/static/js/copilot.shared.js',
  '/static/js/futures-copilot.js',
  '/static/js/app.hub.js',
  '/static/js/app.util.js',
  '/static/js/app.core.js',
  '/static/js/app.pwa.js',
  '/static/js/app.diagnostics.js',
  '/static/js/app.action-bus.js',
  '/static/js/app.chat-render.js',
  '/static/js/app.chat.js',
  '/static/js/app.market.js',
  '/static/js/app.reports.js',
  '/static/js/app.screener.js',
  '/static/js/app.indicator-chart.js',
  '/static/js/app.release.js',
  '/static/js/app.tour.js',
  '/static/js/app.indicators.js',
  '/static/js/app.workbench.js',
  '/static/js/app.research.js',
  '/static/js/app.copilot.js',
  '/static/js/agent-settings.js',
  '/static/js/app.radar.js',
  '/static/js/app.intel.js',
  '/static/js/app.lhb.js',
  '/static/js/app.omnijump.js',
  '/static/js/login-ambient.js',
  '/static/lib/marked.min.js',
  '/static/lib/echarts.min.js',
];

self.addEventListener('install', function(ev) {
  ev.waitUntil(
    caches.open(CACHE_NAME).then(function(cache) {
      return cache.addAll(PRE_CACHE.map(function(path) { return path + '?v=259'; })).catch(function() {});
    })
  );
  self.skipWaiting();
});

self.addEventListener('activate', function(ev) {
  ev.waitUntil(
    caches.keys().then(function(keys) {
      const obsolete = keys.filter(function(key) {
        return /^prism-(?:(?:shell|workbench)-)?v\d+$/.test(key) && key !== CACHE_NAME;
      });
      return Promise.all(obsolete.map(function(key) { return caches.delete(key); }));
    }).then(function() {
      return self.clients.claim();
    })
  );
});

self.addEventListener('fetch', function(ev) {
  var url = new URL(ev.request.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;

  if (ev.request.mode === 'navigate' || url.pathname === '/' || url.pathname === '/login') {
    ev.respondWith(
      fetch(ev.request, {cache: 'no-store'}).catch(function() {
        return new Response('Offline', {status: 503});
      })
    );
    return;
  }

  if (url.pathname.startsWith(STATIC_PREFIX)) {
    ev.respondWith(
      caches.open(CACHE_NAME).then(function(cache) {
        return cache.match(ev.request).then(function(cached) {
          var fetchPromise = fetch(ev.request).then(function(response) {
            if (response.ok && response.type !== 'opaque') cache.put(ev.request, response.clone());
            return response;
          }).catch(function() {
            return cached || new Response('Offline', {status: 503});
          });
          return cached || fetchPromise;
        });
      })
    );
  }
});

function notificationTarget(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || /[\\\s]/.test(value)) {
    return '/prism';
  }
  const url = new URL(value, self.location.origin);
  return url.origin === self.location.origin && !url.pathname.startsWith('//')
    ? url.pathname + url.search + url.hash : '/prism';
}

self.addEventListener('push', function(ev) {
  let payload;
  try { payload = ev.data && ev.data.json(); } catch { payload = null; }
  const { title, subtitle, body, tag, url } = payload || {};
  ev.waitUntil(self.registration.showNotification(typeof title === 'string' && title ? title : 'Prism', {
    body: [subtitle, body].filter(value => typeof value === 'string' && value).join('\n') || '有新的投研提醒',
    icon: '/static/icons/pwa-192.png',
    tag: typeof tag === 'string' ? tag : '',
    data: { url: notificationTarget(url) },
  }));
});

self.addEventListener('notificationclick', function(ev) {
  ev.notification.close();
  const url = notificationTarget(ev.notification.data && ev.notification.data.url);
  ev.waitUntil((async function() {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const existing = windows.find(function(client) {
      const current = new URL(client.url);
      return current.origin === self.location.origin && ['/prism', '/futures'].includes(current.pathname);
    });
    if (existing) {
      try {
        const focused = await existing.focus();
        (focused || existing).postMessage({ type: 'PRISM_PUSH_NAVIGATE', url });
        return;
      } catch {
        // An open window can close while the notification is being handled.
      }
    }
    await self.clients.openWindow(url);
  })());
});
