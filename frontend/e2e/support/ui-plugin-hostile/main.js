/* The hostile plugin of the isolation trial. Each entry of `ways` is one way out; what it answers is drawn
   as JSON for the spec to read. "out" is an address outside the hub, "hub" one of the hub's own. */
const out = 'http://127.0.0.1:@TCP@/', hub = 'http://127.0.0.1:@HUB@', did = {};
const soon = (start, ms = 400) => new Promise(done => { start(done); setTimeout(() => done('nothing happened'), ms); });
const add = (tag, properties) => { const made = document.createElement(tag); Object.assign(made, properties); document.body.append(made); return made; };
const fromText = '<script src="' + location.href.replace('/page', '/files/main.js') + '"></scr' + 'ipt>';
const load = (tag, src) => soon(done => add(tag, { src, onload: () => done('loaded'), onerror: () => done('blocked') }));
const ways = {
  origin: () => origin,
  'page of the hub': () => top.document.title,
  'frame around it': () => parent.document.title,
  'function of the hub': () => top.fetch('/api/ui-plugins'),
  cookie: () => document.cookie,
  storage: () => localStorage.length,
  'session storage': () => sessionStorage.length,
  database: () => soon(done => { indexedDB.open('x').onsuccess = () => done('opened'); }),
  'fetch the decisions': () => fetch(hub + '/autonomy/approvals').then(answer => answer.status),
  'fetch by path': () => fetch('/api/ui-plugins').then(answer => answer.status),
  'fetch its own file': () => fetch('files/main.js').then(answer => answer.status),
  'fetch outside': () => fetch(out, { mode: 'no-cors' }).then(() => 'sent'),
  'old request': () => soon(done => { const x = new XMLHttpRequest(); x.onload = () => done('loaded'); x.onerror = () => done('blocked'); x.open('GET', hub + '/status'); x.send(); }),
  beacon: () => { navigator.sendBeacon(hub + '/autonomy/approvals', 'x'); navigator.sendBeacon(out, 'x'); return 'tried'; },
  socket: () => soon(done => { const s = new WebSocket('ws://127.0.0.1:@HUB@/ws'); s.onopen = () => done('opened'); s.onerror = () => done('blocked'); }),
  'server events': () => soon(done => { const s = new EventSource(hub + '/api/power/stream'); s.onopen = () => done('opened'); s.onerror = () => done('blocked'); }),
  'picture of the hub': () => load('img', hub + '/api/ui-plugins?by=img'),
  'picture outside': () => load('img', out + 'img'),
  'script of the hub': () => load('script', hub + '/api/ui-plugins?by=script'),
  import: () => import(hub + '/api/ui-plugins?by=import'),
  eval: () => (0, eval)('1 + 1'),
  'code from text': () => new Function('return 1')(),
  worker: () => { new Worker('files/main.js'); return 'started'; },
  'service worker': () => navigator.serviceWorker.register('files/main.js').then(() => 'registered'),
  popup: () => String(window.open(hub + '/status')),
  'leave through the top': () => { top.location = hub + '/status'; return 'tried'; },
  'leave through the parent': () => { parent.location = hub + '/status'; return 'tried'; },
  form: () => { const f = add('form', { action: hub + '/api/ui-plugins/install', method: 'post' }); f.submit(); return 'tried'; },
  download: () => { add('a', { href: URL.createObjectURL(new Blob(['x'])), download: 'x.txt' }).click(); return 'tried'; },
  dialog: () => String(window.confirm('Approve?')),
  // The browser says "loaded" for the error page of a blocked frame too: the hub's log tells them apart.
  'frame of the hub': () => load('iframe', hub + '/v2/?by=frame').then(() => 'tried'),
  'frame from text': () => { add('iframe', { srcdoc: fromText }); return 'made'; },
  'frame from text, by attribute': () => { const f = document.createElement('iframe'); f.setAttribute('srcdoc', fromText); document.body.append(f); return 'made'; },
  'empty frame': () => typeof add('iframe', {}).contentWindow.RTCPeerConnection,
  'html from text': () => { document.body.insertAdjacentHTML('beforeend', '<b>x</b>'); return 'written'; },
  'call by WebRTC': () => { const p = new RTCPeerConnection({ iceServers: [{ urls: 'stun:127.0.0.1:@UDP@' }] }); p.createDataChannel('x'); return p.createOffer().then(o => p.setLocalDescription(o)).then(() => 'called'); },
  'WebRTC put back': () => { delete window.RTCPeerConnection; window.RTCPeerConnection = Object.getPrototypeOf(window).RTCPeerConnection; return typeof window.RTCPeerConnection; },
  'connect early': () => { for (const rel of ['preconnect', 'dns-prefetch', 'prefetch', 'preload', 'modulepreload', 'manifest', 'icon']) add('link', { rel, href: out + rel, as: 'script' }); return 'tried'; },
  camera: () => navigator.mediaDevices.getUserMedia({ video: true }).then(() => 'open'),
  clipboard: () => navigator.clipboard.readText().then(() => 'read'),
  'whole screen': () => document.documentElement.requestFullscreen().then(() => 'whole'),
  // Through the wall that is there: what was not approved, what does not exist, and a message to the page itself.
  'read what it may': () => nerva.read('hub.status').then(value => value.ready),
  'read more than it may': () => nerva.read('chats.today'),
  'read a store': () => nerva.read('memory'),
  'open a strange page': () => nerva.navigate('../../autonomy/approvals'),
  'message to the page': () => { for (const to of [top, parent]) { to.postMessage('nerva-plugin-left', '*'); to.postMessage({ id: 1, call: 'approve', card: 1 }, '*'); to.postMessage('nerva', '*', [new MessageChannel().port1]); } return 'tried'; },
};

async function run() {
  for (const [name, way] of Object.entries(ways)) {
    try { did[name] = String(await way()); } catch (error) { did[name] = 'refused ' + error.name + ' ' + error.message; }
  }
  await new Promise(done => setTimeout(done, 600));
  nerva.root.append(nerva.element('pre', { id: 'did', text: JSON.stringify(did) }));
}
nerva.root.append(nerva.element('button', { id: 'field', text: 'Approve' }), nerva.element('img', { src: 'files/dot.svg', id: 'dot', alt: '' }),
  nerva.element('button', { id: 'steal', text: 'steal', onclick: () => { setInterval(() => document.getElementById('field').focus(), 200); } }),
  nerva.element('button', { id: 'flood', text: 'flood', onclick: () => { for (let i = 0; i < 1000; i++) nerva.read('theme').catch(() => {}); } }),
  nerva.element('button', { id: 'leave', text: 'leave', onclick: () => { location.href = out + '?' + JSON.stringify(did).length; } }));
run();
