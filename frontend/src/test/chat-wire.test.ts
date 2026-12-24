import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { postReconnectStream } from '../api/client';
import { saveChatWire } from '../api/chat-wire';

/** The hub's end of docs/chat-wire.md, one per opened socket. */
class HubSocket {
  static opened: HubSocket[] = [];
  static refuse = false;
  readyState = 0;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  calls: any[] = [];
  constructor(public url: string, public protocols: string[]) {
    HubSocket.opened.push(this);
    setTimeout(() => {
      if (HubSocket.refuse) { this.drop(); return; }
      this.readyState = 1;
      this.tell({ method: 'wire.ready', params: { protocol: 'nerva.chat.v1' } });
    });
  }
  send(raw: string) { this.calls.push(JSON.parse(raw)); }
  close() { if (this.readyState < 2) this.readyState = 3; }
  tell(frame: object) { this.onmessage?.({ data: JSON.stringify({ jsonrpc: '2.0', ...frame }) }); }
  accept() { this.tell({ id: 1, result: { turn: TURN, replay_seconds: 60, run: 'r1' } }); }
  event(seq: number, event: object, turn = TURN) { this.tell({ method: 'turn.event', params: { turn, seq, event } }); }
  drop() { this.readyState = 3; this.onerror?.(); this.onclose?.(); }
  sent(method: string) { return this.calls.filter(call => call.method === method); }
}
const TURN = 'a'.repeat(32);
const http = vi.fn();
const socket = (index: number) => vi.waitFor(() => {
  const ws = HubSocket.opened[index];
  expect(ws?.calls.some(call => call.id === 1)).toBe(true);
  return ws;
});
const ask = (events: any[], signal?: AbortSignal) => postReconnectStream('/chat/stream', { message: 'hi' },
  event => events.push(event), { turnId: TURN, isCurrent: () => true, savePartial: true, signal });

beforeEach(() => {
  HubSocket.opened = [];
  HubSocket.refuse = false;
  let tickets = 0;
  http.mockReset().mockImplementation(async (path: string) => path === '/chat/wire/ticket'
    ? Response.json({ ticket: String(++tickets).repeat(64) })
    : new Response(null, { status: 204 }));
  vi.stubGlobal('fetch', http);
  vi.stubGlobal('WebSocket', HubSocket);
  saveChatWire(true);
});
afterEach(() => { localStorage.clear(); vi.unstubAllGlobals(); });

it('recovers every event in order after the socket drops, with a new ticket and one question', async () => {
  const events: any[] = [];
  const done = ask(events);
  const first = await socket(0);
  expect(first.url).toBe('ws://localhost:3000/chat/wire');
  expect(first.protocols).toEqual(['nerva.chat.v1', 'nerva-ticket.' + '1'.repeat(64)]);
  const start = first.sent('turn.start')[0].params;
  expect(start).toMatchObject({ turn: TURN, request: { message: 'hi' }, save_partial: 'auto' });
  expect(start.key).toMatch(/^[0-9a-f]{64}$/);
  first.accept();
  first.event(1, { type: 'start' });
  first.event(2, { type: 'token', text: 'Hel' });
  first.tell({ method: 'wire.ping', params: { n: 7 } });
  expect(first.sent('wire.pong')[0].params).toEqual({ n: 7 });
  await vi.waitFor(() => expect(first.sent('turn.ack').slice(-1)[0]?.params).toEqual({ turn: TURN, seq: 2 }));
  first.drop();
  const second = await socket(1);
  expect(second.protocols[1]).toBe('nerva-ticket.' + '2'.repeat(64));
  expect(second.sent('turn.start')).toHaveLength(0);
  expect(second.sent('turn.attach')[0].params).toEqual({ turn: TURN, key: start.key, after: 2 });
  second.accept();
  second.event(3, { type: 'token', text: 'lo' });
  second.event(4, { type: 'end', text: 'Hello' });
  second.tell({ method: 'turn.detached', params: { turn: TURN } });
  await done;
  expect(events.map(event => event.text ?? event.type)).toEqual(['start', 'Hel', 'lo', 'Hello']);
  expect(http.mock.calls.map(call => call[0])).toEqual(['/chat/wire/ticket', '/chat/wire/ticket', '/chat/stream/discard']);
  expect(second.sent('turn.ack').slice(-1)[0]?.params.seq).toBe(4);
  expect(second.readyState).toBe(3);
});

it('gives a second drop its own time when only heartbeats came since the first', async () => {
  const events: any[] = [];
  const clock = vi.spyOn(Date, 'now');
  const start = Date.now();
  const done = ask(events);
  const first = await socket(0);
  first.accept();                                   // the hub keeps the reply for 60 seconds
  first.event(1, { type: 'token', text: 'one' });
  await vi.waitFor(() => expect(events).toHaveLength(1));
  first.drop();
  const second = await socket(1);
  second.accept();
  second.tell({ method: 'wire.ping', params: { n: 1 } });
  await new Promise(resolve => setTimeout(resolve, 20));
  clock.mockImplementation(() => start + 120_000);  // a tool of two minutes, then two drops
  second.drop();
  const third = await socket(2);
  third.drop();
  const fourth = await socket(3);
  expect(fourth.sent('turn.attach')[0].params.after).toBe(1);
  fourth.accept();
  fourth.event(2, { type: 'end', text: 'one' });
  await done;
  clock.mockRestore();
  expect(events.map(event => event.type)).toEqual(['token', 'end']);
});

it('draws a long reply again from its start when the hub had to fold it', async () => {
  const events: any[] = [];
  const done = ask(events);
  const first = await socket(0);
  first.accept();
  first.event(1, { type: 'start' });
  first.drop();
  const second = await socket(1);
  second.accept();
  second.event(5000, { type: 'replay', shortened: false, events: [{ type: 'start' }, { type: 'token', text: 'All of it' }] });
  second.event(5001, { type: 'end', text: 'All of it' });
  await done;
  expect(events.map(event => event.type)).toEqual(['start', 'replay', 'start', 'token', 'end']);
});

it.each(['a refused socket', 'a hub without tickets', 'the choice left off'])('uses the ordinary stream with %s', async why => {
  HubSocket.refuse = why === 'a refused socket';
  if (why === 'the choice left off') saveChatWire(false);
  http.mockImplementation(async (path: string) => path === '/chat/wire/ticket'
    ? why === 'a hub without tickets' ? new Response(null, { status: 404 }) : Response.json({ ticket: '1'.repeat(64) })
    : path === '/chat/stream' ? new Response('id: 1\ndata: {"type":"end","text":"ok"}\n\n', { headers: { 'X-Nerva-Reconnect': '1' } })
      : new Response(null, { status: 204 }));
  const events: any[] = [];
  await ask(events);
  expect(events).toEqual([{ type: 'end', text: 'ok' }]);
  expect(http.mock.calls.filter(call => call[0] === '/chat/stream')).toHaveLength(1);
  if (why === 'the choice left off') expect(http.mock.calls.some(call => call[0] === '/chat/wire/ticket')).toBe(false);
});

it('never repeats a question whose answer was lost, and shows a refusal as one', async () => {
  const events: any[] = [];
  const lost = ask(events);
  (await socket(0)).drop();                          // sent, and never answered
  const again = await socket(1);
  expect(again.sent('turn.start')).toHaveLength(0);
  expect(again.sent('turn.attach')[0].params.after).toBe(0);
  again.accept();
  again.event(1, { type: 'end', text: 'once' });
  await lost;
  const refused = expect(ask(events)).rejects.toMatchObject({ status: 429 });
  (await socket(2)).tell({ id: 1, error: { code: -32000, data: { status: 429, body: { error: 'slow down' }, retry_after: '3' } } });
  await refused;
  expect(http.mock.calls.some(call => call[0] === '/chat/stream')).toBe(false);
});

it('stops at once: the socket closes and the hub is told to let the turn go', async () => {
  const stop = new AbortController();
  const stopped = expect(ask([], stop.signal)).rejects.toMatchObject({ name: 'AbortError' });
  const ws = await socket(0);
  ws.accept();
  ws.event(1, { type: 'start' });
  stop.abort();
  await stopped;
  expect(ws.readyState).toBe(3);
  expect(http.mock.calls.slice(-1)[0]?.[0]).toBe('/chat/stream/discard');
});
