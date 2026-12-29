/** H180 — a chat popped out to another window has one owner, and comes back without a second one. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { claimChat, type ChatClaim, type Ownership } from '../chat-ownership';
import { installWindows } from './chat-windows-support';

let windows: ReturnType<typeof installWindows>;
let open: ChatClaim[];
const scope = { principal: 'owner', session: 'chat-1', instance: 'instance-1', popout: false, hadIt: false, preferred: false };

beforeEach(() => { windows = installWindows(); open = []; });
afterEach(() => { for (const claim of open) claim.stop(); windows.remove(); });

function view(changes: Partial<typeof scope> = {}, options: { yields?: boolean; canMove?: boolean; draft?: string } = {}) {
  const seen = { states: [] as Ownership[], released: 0, text: options.draft ?? '', changed: 0 };
  const claim = claimChat({ ...scope, ...changes }, {
    onState: state => { seen.states.push(state); }, yields: () => options.yields ?? true, canMove: () => options.canMove ?? true,
    release: () => { seen.released++; }, draft: () => seen.text, draftMoved: text => { seen.text = seen.text === text ? '' : seen.text.endsWith(`\n${text}`) ? seen.text.slice(0, -text.length - 1) : seen.text; },
    onDraft: text => { seen.text = seen.text ? `${seen.text}\n${text}` : text; }, onChanged: () => { seen.changed++; },
  });
  open.push(claim);
  return { claim, seen, now: () => seen.states[seen.states.length - 1] };
}

it('a popped-out window becomes the only owner and the original waits', async () => {
  const parent = view({}, { draft: 'parent draft', yields: false });
  expect(await parent.claim.ready).toBe('owner');
  const child = view({ popout: true });
  expect(await child.claim.ready).toBe('owner');
  await vi.waitFor(() => expect(parent.now()).toBe('peer'));
  expect(parent.seen.released).toBe(1);
  expect(windows.owners()).toBe(1);
  // Popping out does not carry the original's text along.
  expect([parent.seen.text, child.seen.text]).toEqual(['parent draft', '']);
});

it('closing the popped-out window restores the original with the text left in it', async () => {
  const parent = view();
  await parent.claim.ready;
  const child = view({ popout: true });
  await child.claim.ready;
  await vi.waitFor(() => expect(parent.now()).toBe('peer'));
  child.seen.text = 'half a thought';
  window.dispatchEvent(new Event('pagehide'));
  child.claim.stop();
  await vi.waitFor(() => expect(parent.now()).toBe('owner'));
  await vi.waitFor(() => expect(parent.seen.text).toBe('half a thought'));
  expect(windows.owners()).toBe(1);
});

it('a reloaded pop-out has its own text back, unless it was edited in the meantime', async () => {
  for (const edited of [false, true]) {
    const parent = view({}, { draft: 'mine' });
    await parent.claim.ready;
    const child = view({ popout: true }, { draft: 'half a thought' });
    await child.claim.ready;
    await vi.waitFor(() => expect(parent.now()).toBe('peer'));
    window.dispatchEvent(new Event('pagehide'));
    child.claim.stop();
    await vi.waitFor(() => expect(parent.seen.text).toBe('mine\nhalf a thought'));
    if (edited) parent.seen.text += ', finished';
    const reloaded = view({ popout: true, hadIt: true });
    expect(await reloaded.claim.ready).toBe('owner');
    await vi.waitFor(() => expect(parent.now()).toBe('peer'));
    await vi.waitFor(() => expect([parent.seen.text, reloaded.seen.text]).toEqual(edited
      ? ['mine\nhalf a thought, finished', ''] : ['mine', 'half a thought']));
    parent.claim.stop(); reloaded.claim.stop();
  }
});

it('a pop-out opened later is not given text an earlier one left', async () => {
  const parent = view();
  await parent.claim.ready;
  const child = view({ popout: true }, { draft: 'half a thought' });
  await child.claim.ready;
  await vi.waitFor(() => expect(parent.now()).toBe('peer'));
  window.dispatchEvent(new Event('pagehide'));
  child.claim.stop();
  await vi.waitFor(() => expect(parent.seen.text).toBe('half a thought'));
  const later = view({ popout: true });
  await later.claim.ready;
  await vi.waitFor(() => expect(parent.now()).toBe('peer'));
  expect([parent.seen.text, later.seen.text]).toEqual(['half a thought', '']);
});

it('bringing the chat back moves its draft once and the popped-out window stops owning it', async () => {
  const parent = view();
  await parent.claim.ready;
  const child = view({ popout: true }, { yields: false });
  await child.claim.ready;
  await vi.waitFor(() => expect(parent.now()).toBe('peer'));
  child.seen.text = 'typed in the pop-out';
  expect(await parent.claim.take({ draft: true })).toBe(true);
  await vi.waitFor(() => expect(child.now()).toBe('peer'));
  expect([parent.seen.text, child.seen.text]).toEqual(['typed in the pop-out', '']);
  expect(child.seen.released).toBe(1);
  expect(windows.owners()).toBe(1);
  // The window that gave it up gets it back when the other one closes.
  parent.claim.stop();
  await vi.waitFor(() => expect(child.now()).toBe('owner'));
});

it('a reloaded window has its chat back although another tab got it in between', async () => {
  const writing = view();
  await writing.claim.ready;
  const other = view();
  await other.claim.ready;
  writing.claim.stop();   // the page unloads
  await vi.waitFor(() => expect(other.now()).toBe('owner'));
  const reloaded = view({ hadIt: true });
  expect(await reloaded.claim.ready).toBe('owner');
  await vi.waitFor(() => expect(other.now()).toBe('peer'));
  expect(windows.owners()).toBe(1);
});

it('a crashed or frozen owner does not keep the chat', async () => {
  const frozen = view();
  await frozen.claim.ready;
  const other = view();
  expect(await other.claim.ready).toBe('peer');
  (windows.Channel.prototype as any).postMessage = () => {};   // nobody answers any more
  expect(await other.claim.take()).toBe(true);
  await vi.waitFor(() => expect(frozen.now()).toBe('peer'));
  expect(windows.owners()).toBe(1);
});

it('a window with unsent text or work that cannot move is not interrupted', async () => {
  const typing = view({}, { yields: false });
  await typing.claim.ready;
  const other = view();
  await other.claim.ready;
  expect(await other.claim.take({ soft: true })).toBe(false);
  expect(typing.now()).toBe('owner');
  typing.claim.stop();
  await vi.waitFor(() => expect(other.now()).toBe('owner'));
  const working = view({ instance: 'instance-2' }, { canMove: false });
  await working.claim.ready;
  const popped = view({ instance: 'instance-2', popout: true });
  expect(await popped.claim.ready).toBe('peer');
  expect(working.seen.released).toBe(0);
});

it('another sign-in or a replaced conversation shares neither the lock nor the draft', async () => {
  const mine = view({}, { draft: 'private words' });
  await mine.claim.ready;
  const others = [view({ principal: 'guest' }), view({ instance: 'instance-2' }), view({ session: 'chat-2' })];
  for (const other of others) {
    expect(await other.claim.ready).toBe('owner');
    expect(await other.claim.take({ draft: true })).toBe(true);
    expect(other.seen.text).toBe('');
  }
  expect(mine.now()).toBe('owner');
  mine.claim.changed();
  await new Promise(resolve => setTimeout(resolve, 10));
  expect(others.map(other => other.seen.changed)).toEqual([0, 0, 0]);
  expect(windows.heard.every(message => /^nerva\.chat\.[0-9a-f]{64}$/.test(message.name))).toBe(true);
});

it('two windows taking at the same time leave exactly one owner', async () => {
  const first = view();
  await first.claim.ready;
  const second = view(), third = view();
  await Promise.all([second.claim.ready, third.claim.ready]);
  await Promise.all([second.claim.take(), third.claim.take()]);
  await vi.waitFor(() => expect([first, second, third].filter(item => item.now() === 'owner')).toHaveLength(1));
  expect(windows.owners()).toBe(1);
});

it('says it cannot coordinate where the browser has no locks', async () => {
  windows.remove();
  const lone = view();
  expect(await lone.claim.ready).toBe('unmanaged');
  expect(await lone.claim.take()).toBe(true);
});

it('the preferred window gets the chat from an idle one that loaded first, never from one at work', async () => {
  const floating = view();
  expect(await floating.claim.ready).toBe('owner');
  const main = view({ preferred: true });
  expect(await main.claim.ready).toBe('owner');
  await vi.waitFor(() => expect(floating.now()).toBe('peer'));
  main.claim.stop();
  await vi.waitFor(() => expect(floating.now()).toBe('owner'));
  floating.claim.stop();
  view({}, { yields: false });
  await vi.waitFor(() => expect(windows.owners()).toBe(1));
  expect(await view({ preferred: true }).claim.ready).toBe('peer');
});

it.each([true, false])('replies let go for a window that never loads are picked up again (locks: %s)', async locks => {
  if (!locks) { windows.remove(); vi.stubGlobal('navigator', {}); }
  vi.useFakeTimers();
  try {
    const parent = view(), busy = view({ session: 'chat-2' }, { canMove: false });
    const state = await parent.claim.ready;
    await busy.claim.ready;
    parent.claim.handOver(); busy.claim.handOver();
    expect([parent.seen.released, busy.seen.released]).toEqual([1, 0]);
    expect(parent.seen.states).toEqual([state]);
    await vi.advanceTimersByTimeAsync(11_000);
    expect(parent.seen.states).toEqual([state, state]);
  } finally { vi.useRealTimers(); vi.unstubAllGlobals(); }
});
