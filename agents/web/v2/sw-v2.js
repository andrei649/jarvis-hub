/* T-0.29 — service worker for the HUD v2 (the shipped default surface).
 *
 * The legacy /sw.js is the v1 worker: it pre-caches a hardcoded list of v1
 * asset paths. That approach cannot work for v2, whose filenames are
 * content-hashed per build (index-CXqAhDbl.js) — a static list would be stale
 * the moment anyone rebuilds, and `cache.addAll` fails ATOMICALLY on a single
 * 404, so one stale entry silently breaks the whole install. This worker uses
 * runtime caching instead, so it never references a filename it didn't observe.
 *
 * Strategy, deliberately conservative for a local-first product handling
 * personal data:
 *   - /v2/assets/*        cache-first  (content-hashed ⇒ immutable by construction)
 *   - navigations         network-first, cached shell as the offline fallback
 *   - everything else     NETWORK-ONLY — never cached
 *
 * That last rule is the important one: API reads carry personal data
 * (conversations, memory, house/camera state). Caching them would leave a
 * plaintext copy in the browser's Cache Storage that `forget` cannot reach,
 * quietly breaking the erasure promise in PRIVACY.md. So the allowlist is
 * inverted — only the two provably-safe classes are cached, and everything
 * else, including every /api/ path, goes straight to the network.
 */
const SHELL = new URL(self.registration.scope).pathname;
const BASE = SHELL.replace(/\/$/, '');
const NAMESPACE = 'nerva-hud-v2:' + encodeURIComponent(SHELL) + ':';
const CACHE = NAMESPACE + '2';

self.addEventListener('install', (event) => {
  // Cache only the app shell — no asset list to go stale.
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => c.add(SHELL))
      .catch(() => {})          // an offline first-install must not wedge the SW
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith(NAMESPACE) && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

function isImmutableAsset(url) {
  // Vite emits content-hashed files under /v2/assets — safe to serve from cache
  // forever, because a change produces a different filename.
  return url.pathname.startsWith(BASE + '/v2/assets/');
}

// The page authenticates the real GET. Only the response stream crosses this
// channel. A short-lived form submission lets the browser save it as an
// attachment without putting archive bytes in Cache Storage or a Blob.
const saves = new Map();
self.addEventListener('message', event => {
  const data = event.data;
  if (data?.type !== 'backup-save' || event.origin !== self.location.origin || !event.source?.url) return;
  const source = new URL(event.source.url);
  if (source.origin !== self.location.origin || !(source.pathname === SHELL ||
      source.pathname === BASE + '/v2' || source.pathname.startsWith(BASE + '/v2/'))) return;
  const {id, stream, filename, size} = data;
  const port = event.ports[0];
  if (!port || typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id) || saves.has(id) || !(stream instanceof ReadableStream)
      || typeof filename !== 'string' || !filename || /[\\/\x00-\x1f\x7f]/.test(filename)) return;
  const headers = {
    'Content-Type': 'application/octet-stream',
    'Content-Disposition': "attachment; filename*=UTF-8''" + encodeURIComponent(filename).replace(/'/g, '%27'),
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
  };
  if (typeof size === 'string' && /^\d+$/.test(size)) headers['Content-Length'] = size;
  const timer = setTimeout(() => {
    saves.delete(id);
    stream.cancel().catch(() => {});
    port.close();
  }, 15000);
  saves.set(id, {stream, headers, port, timer});
  port.postMessage('ready');
});

async function saveBackup(req) {
  // Firefox exposes a navigation form through text() even when req.body
  // is null. Only this fixed-size local form is read here, never the archive.
  const length = req.headers.get('Content-Length');
  if (!saves.size || (length !== null && length !== '35')) return new Response(null, {status:404});
  const match = /^id=([a-f0-9]{32})$/.exec(await req.text());
  const entry = match && saves.get(match[1]);
  if (!entry) return new Response(null, {status:404, headers:{'Cache-Control':'no-store'}});
  saves.delete(match[1]);
  clearTimeout(entry.timer);
  const response = new Response(entry.stream, {headers:entry.headers});
  entry.port.postMessage('started');
  entry.port.close();
  return response;
}

// H181 — a click on a notification (src/notifications.ts) goes to one page, once. The address is
// built here from checked values, never read from the notification, and nothing is decided or sent.
const clicked = new Set();
const text = (value, shape) => (typeof value === 'string' && shape.test(value) ? value : '');

function noteTarget(data, action) {
  const nonce = text(data?.nonce, /^[a-f0-9]{32}$/), from = text(data?.from, /^[a-f0-9]{32}$/);
  if (!nonce || !from || !['chat', 'decisions', 'settings'].includes(data.open)) return null;
  const session = text(data.session, /^[A-Za-z0-9_-]{1,128}$/), instance = text(data.instance, /^[\x21-\x7e]{1,200}$/);
  const hub = text(data.hub, /^gw_[0-9a-f]{16}$/);
  const card = Number.isSafeInteger(data.card) && data.card > 0 ? data.card : 0;
  const open = action === 'chat' && session ? 'chat' : data.open;
  const query = new URLSearchParams();
  if (open === 'chat' && session) {
    query.set('session', session);
    if (instance) query.set('instance', instance);
    if (hub) query.set('hub', hub);
  } else if (open === 'decisions' && card && !hub) query.set('card', String(card));
  // A new window opens on this hub, where a card of the same number is another decision: the owner
  // chooses the other hub first.
  const path = {chat: '/v2/chat', decisions: hub ? '/v2/console/gateways' : '/v2/console/decision-inbox', settings: '/v2/console/appearance'}[open];
  return {open, nonce, from, hub, ...(session ? {session} : {}), ...(instance ? {instance} : {}), ...(card ? {card} : {}),
    url: self.location.origin + BASE + path + (query.size ? '?' + query : '')};
}

// A page that is closing or asleep does not answer: it counts as one that cannot show it.
const seek = (page, target) => new Promise((resolve) => {
  const {port1, port2} = new MessageChannel();
  const timer = setTimeout(() => resolve(0), 1000);
  port1.onmessage = ({data}) => { clearTimeout(timer); port1.close(); resolve(data === 1 || data === 2 ? data : 0); };
  page.postMessage({type: 'notification-seek', target}, [port2]);
});

async function openTarget({url, ...target}) {
  const pages = (await self.clients.matchAll({type: 'window', includeUncontrolled: true})).filter((page) => {
    const at = new URL(page.url);
    return page.frameType !== 'nested' && at.searchParams.get('desktop') !== 'floating' &&
      (at.pathname === SHELL || at.pathname === BASE + '/v2' || at.pathname.startsWith(BASE + '/v2/'));
  });
  const ranks = await Promise.all(pages.map((page) => seek(page, target)));
  const best = Math.max(0, ...ranks);
  if (!best) { await self.clients.openWindow(url); return; }
  const page = pages[ranks.indexOf(best)];
  await page.focus().catch(() => {});   // the browser may keep it behind; it still goes there
  page.postMessage({type: 'notification-go', target});
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = noteTarget(event.notification.data, event.action);
  if (!target || clicked.has(target.nonce)) return;
  clicked.add(target.nonce);
  event.waitUntil(openTarget(target));
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method === 'POST' && req.mode === 'navigate' && req.destination === 'iframe' &&
      req.url === self.location.origin + BASE + '/_backup-save' &&
      req.headers.get('Content-Type') === 'application/x-www-form-urlencoded') {
    event.respondWith(saveBackup(req));
    return;
  }
  if (req.method !== 'GET') return;
  let url;
  try { url = new URL(req.url); } catch { return; }
  if (url.origin !== self.location.origin) return;      // third-party: untouched

  if (isImmutableAsset(url)) {
    event.respondWith(
      caches.open(CACHE).then((c) => c.match(req)).then((hit) => hit || fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          event.waitUntil(caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {}));
        }
        return res;
      })),
    );
    return;
  }

  if (req.mode === 'navigate' && (url.pathname === SHELL || url.pathname === BASE + '/v2' || url.pathname.startsWith(BASE + '/v2/'))) {
    // Network-first so a running server always wins; the cached shell is only
    // the offline fallback (the HUD then shows its own honest offline states).
    // Only a navigation to the shell's own path may refresh the cached shell:
    // writing every successful navigation under the SHELL key would let a visit
    // to /docs or /admin overwrite it, so the offline fallback would serve that
    // page's HTML instead of the HUD.
    const refreshesShell = url.pathname === SHELL || url.pathname === BASE + '/v2' || url.pathname === BASE + '/v2/';
    event.respondWith(
      fetch(req).then((res) => {
        if (res && res.ok && refreshesShell) {
          const copy = res.clone();
          event.waitUntil(caches.open(CACHE).then((c) => c.put(SHELL, copy)).catch(() => {}));
        }
        return res;
      }).catch(() => caches.open(CACHE).then((c) => c.match(SHELL)).then((hit) => hit || Response.error())),
    );
    return;
  }

  // Everything else (all /api/*, /chat, /tts, …) is network-only by omission:
  // no respondWith ⇒ the browser performs its normal fetch and nothing is stored.
});
