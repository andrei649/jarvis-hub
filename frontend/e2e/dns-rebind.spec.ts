import { expect, test } from '@playwright/test';
import { createSocket } from 'node:dgram';
import { once } from 'node:events';
import { connect, createServer, type AddressInfo } from 'node:net';

/* H510: a DNS rebind in a real browser, against the running hub.

   A page on the attacker's name is loaded from the attacker's own server. Then that name leads
   to the hub, and the page (still same-origin to itself, so the browser lets it read every
   answer) asks for the probes and other routes and opens both WebSockets. The Host and Origin
   headers are the browser's own.

   The ordinary lane pins the name to one loopback address in Chromium and moves what listens
   there: first the attacker's page, then a plain relay to the hub. With E2E_REBIND_DNS=1 the
   name is moved by DNS instead and nothing stands between the browser and the hub. That needs
   Linux and a private /etc/resolv.conf, so it runs by hand, as root, from frontend/:

     echo 'nameserver 127.0.0.77' > /tmp/rebind-resolv.conf
     unshare -m sh -c 'mount --bind /tmp/rebind-resolv.conf /etc/resolv.conf &&
       E2E_REBIND_DNS=1 npx playwright test dns-rebind.spec.ts --project=chromium'

   The browser keeps an answer for a minute, so that run takes a little longer than that. */
const REAL_DNS = process.env.E2E_REBIND_DNS === '1';
const NAME = 'rebound.attacker.example';
const ATTACKER = 'the attacker\'s own server';

// Without this, a proxy set in the environment takes the WebSocket upgrades, answers them itself, and the
// hub is never asked.
test.use({ launchOptions: { args: ['--proxy-server=direct://',
  ...(REAL_DNS ? [] : [`--host-resolver-rules=MAP ${NAME} 127.0.0.1`])] } });
test.skip(({ browserName }) => browserName !== 'chromium', 'only Chromium takes a resolver rule');

type Listener = { port: number; rebind: () => void; close: () => Promise<void> };

/** The attacker's server; after `relay()` answers something, the same address leads there. */
async function attackerServer(host: string, port: number, relay: () => number | null) {
  const server = createServer(socket => {
    socket.on('error', () => socket.destroy());
    const target = relay();
    if (target !== null) {
      const hub = connect(target, '127.0.0.1');
      hub.on('error', () => socket.destroy());
      hub.on('close', () => socket.destroy());
      socket.on('close', () => hub.destroy());
      socket.pipe(hub).pipe(socket);
      return;
    }
    socket.once('data', () => {
      const body = `<!doctype html><title>${ATTACKER}</title>${ATTACKER}`;
      socket.end('HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nCache-Control: no-store\r\n'
        + `Connection: close\r\nContent-Length: ${Buffer.byteLength(body)}\r\n\r\n${body}`);
    });
  });
  server.listen(port, host);
  await once(server, 'listening');
  return server;
}

/** A DNS server that knows one name, with a TTL of 0. */
async function nameServer(address: () => string) {
  const server = createSocket('udp4');
  server.on('message', (query, from) => {
    let end = 12;
    const labels: string[] = [];
    while (query[end]) {
      labels.push(query.toString('latin1', end + 1, end + 1 + query[end]));
      end += query[end] + 1;
    }
    end += 5;
    const known = labels.join('.').toLowerCase() === NAME;
    const answers = known && query.readUInt16BE(end - 4) === 1 ? 1 : 0;
    const head = Buffer.from(query.subarray(0, end));
    head.writeUInt16BE(known ? 0x8580 : 0x8583, 2);
    head.writeUInt16BE(1, 4);
    head.writeUInt16BE(answers, 6);
    head.writeUInt32BE(0, 8);
    const record = Buffer.from([0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 0, 0, 4, ...address().split('.').map(Number)]);
    server.send(answers ? Buffer.concat([head, record]) : head, from.port, from.address);
  });
  server.bind(53, '127.0.0.77');
  await once(server, 'listening');
  return server;
}

async function attacker(hubPort: number): Promise<Listener> {
  let moved = false;
  if (REAL_DNS) {
    const dns = await nameServer(() => (moved ? '127.0.0.1' : '127.0.0.2'));
    const page = await attackerServer('127.0.0.2', hubPort, () => null);
    return {
      port: hubPort,
      rebind: () => { moved = true; },
      close: async () => { page.close(); dns.close(); },
    };
  }
  const page = await attackerServer('127.0.0.1', 0, () => (moved ? hubPort : null));
  return {
    port: (page.address() as AddressInfo).port,
    rebind: () => { moved = true; },
    close: async () => { page.close(); },
  };
}

/** What a page reads from its own origin: status, body and header names of each route, and how each
    WebSocket ended. */
async function readEverything(routes: string[], sockets: string[]) {
  const answers: Record<string, { status: number; body: string; headers: string[] }> = {};
  for (const route of routes) {
    const [method, path] = route.split(' ');
    const reply = await fetch(path, {
      method,
      ...(method === 'POST' ? { body: '{"message":"hello"}', headers: { 'Content-Type': 'application/json' } } : {}),
    });
    answers[route] = { status: reply.status, body: await reply.text(), headers: [...reply.headers.keys()] };
  }
  const upgrades: Record<string, { opened: boolean; messages: number; code: number; reason: string }> = {};
  for (const path of sockets) {
    upgrades[path] = await new Promise(resolve => {
      const socket = new WebSocket(`ws://${location.host}${path}`);
      let opened = false;
      let messages = 0;
      socket.onopen = () => { opened = true; socket.close(); };
      socket.onmessage = () => { messages += 1; };
      socket.onclose = event => resolve({ opened, messages, code: event.code, reason: event.reason });
    });
  }
  return { answers, upgrades };
}

const PROBES = ['GET /healthz', 'GET /readyz'];
const REFUSED = ['GET /metrics', 'GET /status', 'GET /', 'GET /v2/', 'GET /openapi.json', 'GET /api/admin/mcp',
  'GET /api/admin/settings', 'GET /api/hooks', 'GET /api/no-such-route', 'POST /chat'];
const SOCKETS = ['/api/kanban/events', '/api/hermes/ws', '/api/no-such-socket'];

// The Kanban socket is off by default and would then refuse every name. It is on here, so its refusal
// can only come from the name. The Hermes socket needs a running Hermes and stays shut in this lane;
// tests/test_h510_rebound_host_probes_and_upgrades.py pairs that one with an accepted name.
const LLM_SETTINGS = '/api/admin/settings/llm';
let kanbanBefore = false;

test.beforeAll(async ({ request }) => {
  const saved = await request.get(LLM_SETTINGS);
  expect(saved.ok()).toBe(true);
  const rows = (await saved.json()).llm as { key: string; value: unknown }[];
  kanbanBefore = rows.find(row => row.key === 'kanban')?.value === true;
  expect((await request.put(LLM_SETTINGS, { data: { values: { kanban: true } } })).ok()).toBe(true);
  expect((await request.get('/api/kanban/board')).ok()).toBe(true);   // creates the board the socket reads
});
test.afterAll(async ({ request }) => {
  expect((await request.put(LLM_SETTINGS, { data: { values: { kanban: kanbanBefore } } })).ok()).toBe(true);
});

test('a page whose name is rebound to the hub learns only that something is alive', async ({ page, baseURL }) => {
  test.setTimeout(180_000);
  const server = await attacker(Number(new URL(baseURL!).port));
  try {
    await page.goto(`http://${NAME}:${server.port}/`);
    await expect(page).toHaveTitle(ATTACKER);
    server.rebind();
    // From here on the same page's requests must reach the hub.
    await expect.poll(() => page.evaluate(async mark => {
      const reply = await fetch('/healthz', { cache: 'no-store' });
      return !(await reply.text()).includes(mark);
    }, ATTACKER), { timeout: 150_000, intervals: [500, 2_000, 5_000] }).toBe(true);

    const seen = await page.evaluate(`(${readEverything})(${JSON.stringify([...PROBES, ...REFUSED])}, ${JSON.stringify(SOCKETS)})`) as
      Awaited<ReturnType<typeof readEverything>>;
    expect(await page.evaluate(() => location.hostname)).toBe(NAME);
    expect(seen.answers['GET /healthz']).toMatchObject({ status: 200, body: '{"status":"ok"}' });
    expect(['{"ready":true}', '{"ready":false}']).toContain(seen.answers['GET /readyz'].body);
    for (const route of REFUSED) {
      expect(seen.answers[route], route).toMatchObject({ status: 400, body: '{"error":"host not allowed","code":400}' });
    }
    // Not in a header either: every answer carries the same ones, and none is the hub's own.
    for (const [route, answer] of Object.entries(seen.answers)) {
      expect(answer.headers.filter(name => /nerva|jarvis|version|token|cookie/.test(name)), route).toEqual([]);
    }
    for (const path of SOCKETS) {
      expect(seen.upgrades[path], path).toEqual({ opened: false, messages: 0, code: 1006, reason: '' });
    }
  } finally {
    await server.close();
  }
});

test('the same page under the hub\'s own name is answered in full', async ({ page, baseURL }) => {
  // The control: the refusals above come from the name, not from the way there.
  await page.goto('/healthz');
  const seen = await page.evaluate(`(${readEverything})(${JSON.stringify([...PROBES, 'GET /status', 'GET /api/admin/mcp'])}, ${JSON.stringify(['/api/kanban/events'])})`) as
    Awaited<ReturnType<typeof readEverything>>;
  expect(JSON.parse(seen.answers['GET /healthz'].body)).toHaveProperty('uptime_seconds');
  expect(JSON.parse(seen.answers['GET /readyz'].body)).toHaveProperty('checks');
  expect(seen.answers['GET /status'].status).toBe(200);
  expect(seen.answers['GET /api/admin/mcp'].status).toBe(200);
  expect(seen.upgrades['/api/kanban/events'].opened).toBe(true);
  expect(new URL(page.url()).origin).toBe(new URL(baseURL!).origin);
});
