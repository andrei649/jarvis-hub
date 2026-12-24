/** The chat wire (docs/chat-wire.md) behind the same two requests Chat already makes: a question and
 * its continuation. The answer is a `Response` with the hub's numbered events, so everything that
 * knows how to resume a reply stays in one place, in `postReconnectStream`. */
import { appUrl, goesToGateway } from '../base-path';

const PROTOCOL = 'nerva.chat.v1';
const OPEN_MS = 5000;
const choiceKey = 'nerva.chat.wire';

/** Chat uses the ordinary stream unless this browser was told to use the two-way connection. */
export function savedChatWire(): boolean {
  try { return localStorage.getItem(choiceKey) === 'on'; } catch { return false; }
}

export function saveChatWire(enabled: boolean) {
  try { if (enabled) localStorage.setItem(choiceKey, 'on'); else localStorage.removeItem(choiceKey); }
  catch { /* Chat stays on the ordinary stream. */ }
}

/** An open socket that has said hello, or null when this hub or network has none to give. */
async function open(headers: Record<string, string>, signal?: AbortSignal | null): Promise<WebSocket | null> {
  const target = new URL(appUrl('/chat/wire'), window.location.href);
  if (typeof WebSocket === 'undefined' || goesToGateway(target.pathname)) return null;
  target.protocol = target.protocol === 'https:' ? 'wss:' : 'ws:';
  const expired = AbortSignal.timeout(OPEN_MS);
  let ticket: unknown;
  try {
    const { 'Content-Type': _type, 'Last-Event-ID': _cursor, 'X-Nerva-Reconnect': _key, ...identity } = headers;
    const response = await fetch(appUrl('/chat/wire/ticket'), { method: 'POST', headers: { ...identity, Accept: 'application/json' },
      signal: signal ? AbortSignal.any([signal, expired]) : expired, redirect: 'error', credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) { void response.body?.cancel().catch(() => {}); return null; }
    ticket = (await response.json())?.ticket;
  } catch (error) { if (signal?.aborted) throw error; return null; }
  if (typeof ticket !== 'string' || !/^[0-9a-f]{64}$/.test(ticket)) return null;
  let ws: WebSocket;
  try { ws = new WebSocket(target.toString(), [PROTOCOL, 'nerva-ticket.' + ticket]); } catch { return null; }
  return new Promise(resolve => {
    const done = (value: WebSocket | null) => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', giveUp);
      ws.onmessage = ws.onclose = ws.onerror = null;
      if (!value) ws.close();
      resolve(value);
    };
    const giveUp = () => done(null);
    const timer = setTimeout(giveUp, OPEN_MS);
    signal?.addEventListener('abort', giveUp, { once: true });
    ws.onclose = ws.onerror = giveUp;
    ws.onmessage = event => { try { done(JSON.parse(event.data).method === 'wire.ready' ? ws : null); } catch { giveUp(); } };
  });
}

/** `POST /chat/stream` or `/chat/stream/resume` over the wire. Where there is no wire to open, the same
 * request goes over HTTP. Once a question has been sent it is never sent a second time. */
export async function wireFetch(path: '/chat/stream' | '/chat/stream/resume', init: RequestInit): Promise<Response> {
  const headers = init.headers as Record<string, string>;
  const signal = init.signal;
  const ws = await open(headers, signal);
  if (signal?.aborted) { ws?.close(); throw new DOMException('Aborted', 'AbortError'); }
  if (!ws) return fetch(appUrl(path), init);
  const turn = headers['X-Nerva-Turn-Id'], key = headers['X-Nerva-Reconnect'];
  const say = (frame: object) => { if (ws.readyState === 1) ws.send(JSON.stringify({ jsonrpc: '2.0', ...frame })); };
  const encoder = new TextEncoder();
  let events!: ReadableStreamDefaultController<Uint8Array>;
  let received = 0, confirmed = 0, over = false;
  let ackTimer: ReturnType<typeof setTimeout> | undefined;
  const ack = () => {
    clearTimeout(ackTimer);
    ackTimer = undefined;
    if (received > confirmed) say({ method: 'turn.ack', params: { turn, seq: confirmed = received } });
  };
  return new Promise<Response>((resolve, reject) => {
    /** The reply's end, or the loss of the socket. What already arrived is still read: a loss just ends
     * the Response before the `end` event, which is how the caller sees that it has to resume. */
    const finish = (error?: Error) => {
      if (over) return;
      over = true;
      signal?.removeEventListener('abort', aborted);
      if (!error) ack();
      clearTimeout(ackTimer);
      ws.close();
      reject(error ?? new TypeError('chat connection closed'));      // no effect once answered
      try { if (error?.name === 'AbortError') events.error(error); else events.close(); } catch { /* already closed */ }
    };
    const aborted = () => finish(new DOMException('Aborted', 'AbortError'));
    const body = new ReadableStream<Uint8Array>({ start: controller => { events = controller; }, cancel: () => finish() });
    signal?.addEventListener('abort', aborted, { once: true });
    ws.onclose = ws.onerror = () => finish(new TypeError('chat connection lost'));
    ws.onmessage = message => {
      let frame: any;
      try { frame = JSON.parse(message.data); } catch { finish(new TypeError('invalid chat frame')); return; }
      const params = frame?.params;
      if (frame?.method === 'wire.ping') {
        say({ method: 'wire.pong', params });
        events.enqueue(encoder.encode(': ping\n\n'));
      } else if (frame?.method === 'turn.event' && params?.turn === turn) {
        events.enqueue(encoder.encode(`id: ${params.seq}\ndata: ${JSON.stringify(params.event)}\n\n`));
        received = params.seq;
        ackTimer ??= setTimeout(ack, 50);
      } else if (frame?.method === 'turn.detached' && params?.turn === turn) {
        finish();
      } else if (frame?.id === 1 && frame.result) {
        resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream', 'X-Nerva-Reconnect': '1',
          'X-Nerva-Reconnect-Window': String(frame.result.replay_seconds), 'X-Nerva-Hub-Run': String(frame.result.run || '') } }));
      } else if (frame?.id === 1) {
        const refusal = frame.error?.data;
        const status = Number(refusal?.status);
        resolve(Response.json(refusal?.body ?? { error: 'refused' }, { status: status >= 400 && status < 600 ? status : 502,
          headers: refusal?.retry_after ? { 'Retry-After': refusal.retry_after } : {} }));
        finish();
      }
    };
    say(path === '/chat/stream'
      ? { id: 1, method: 'turn.start', params: { turn, key, request: JSON.parse(String(init.body)),
        ...(headers['X-Nerva-Save-Partial'] ? { save_partial: headers['X-Nerva-Save-Partial'] === '0' ? false : 'auto' } : {}) } }
      : { id: 1, method: 'turn.attach', params: { turn, key, after: Number(headers['Last-Event-ID']) } });
  });
}
