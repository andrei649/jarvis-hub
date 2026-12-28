/** One window writes in a conversation at a time.
 *
 *  Windows of the same sign-in that show the same conversation agree through a Web Lock: the one
 *  holding it sends, steers and stops, the others read. The browser frees the lock when its window
 *  closes or crashes, so a conversation is never left without an owner. The windows talk over a
 *  BroadcastChannel whose name is a digest of the hub, the sign-in, the conversation and its instance:
 *  another account, or a conversation replaced under the same id, never hears a draft.
 *
 *  Without Web Locks (an ordinary http address on the local network has none) nothing is claimed
 *  and the state says so. The hub still lets only one window read a reply that is being written. */
import { gatewayChannel } from './gateway';

export type Ownership = 'unmanaged' | 'owner' | 'peer';

export interface ChatClaim {
  /** Resolves once this window knows its first state. */
  readonly ready: Promise<Ownership>;
  /** Asks the owner for the conversation. `soft` accepts a refusal; otherwise a window that does
   *  not answer loses it. `draft` brings its unsent text along. */
  take(options?: { soft?: boolean; draft?: boolean }): Promise<boolean>;
  /** Lets go of the running replies for a window that was just opened for them. A browser has few
   *  connections for one hub: a page that kept its replies open could keep that window from
   *  loading. They are picked up here again if it does not take over. */
  handOver(): void;
  /** Tells the other windows that something new was saved. */
  changed(): void;
  stop(): void;
}

export interface ChatClaimHooks {
  onState(state: Ownership): void;
  /** Whether this window may be asked to give way without the owner's explicit choice. */
  yields(): boolean;
  /** False while this window does something that would be lost if another one took over. */
  canMove(): boolean;
  /** This window stops reading its replies; the hub keeps them for the next one. */
  release(): void;
  /** The unsent text, and what to do once another window has it. Text that came from a separate
   *  window stands below what was typed here, and only that part leaves again. */
  draft(): string;
  /** The agent that text is written to, or '' while none is chosen. */
  recipient?(): string;
  draftMoved(text: string): void;
  /** `recipient` is '' when the other window did not say whom its text was written to. */
  onDraft(text: string, recipient: string): void;
  onChanged(): void;
}

const ANSWER_MS = 700;
const GRANT_MS = 3000;
/** How long a window just opened has to load and take over. */
const OPENING_MS = 10_000;
/** How long a separate window that is reloaded can ask for the text it left. */
const RELOAD_MS = 30_000;
/** How far apart the text of a closing window and its freed lock can arrive. */
const CLOSING_MS = 5000;

export function ownershipSupported(): boolean {
  return typeof navigator !== 'undefined' && !!navigator.locks && typeof BroadcastChannel !== 'undefined'
    && typeof crypto !== 'undefined' && !!crypto.subtle && typeof crypto.randomUUID === 'function';
}

const named = (value: unknown) => typeof value === 'string' ? value : '';

async function digest(parts: readonly string[]): Promise<string> {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(parts)));
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
}

export function claimChat(scope: { principal: string; session: string; instance: string; popout: boolean; hadIt?: boolean; preferred?: boolean },
  hooks: ChatClaimHooks): ChatClaim {
  if (!ownershipSupported()) {
    let back: ReturnType<typeof setTimeout>;
    hooks.onState('unmanaged');
    return { ready: Promise.resolve('unmanaged'), take: async () => true, changed: () => {}, stop: () => clearTimeout(back),
      handOver: () => {
        if (!hooks.canMove()) return;
        hooks.release();
        clearTimeout(back);
        back = setTimeout(() => hooks.onState('unmanaged'), OPENING_MS);
      } };
  }
  const me = crypto.randomUUID();
  let state: Ownership | null = null;
  let stopped = false, queued = false, serial = 0, sentDraft = '';
  let free: (() => void) | null = null;
  let name = '';
  let channel: BroadcastChannel | null = null;
  let answer: ((reply: { refused: boolean; draft: string; recipient: string }) => void) | null = null;
  let freedAt = -Infinity;
  let left: { text: string; recipient: string; at: number } | null = null;   // text of a separate window that closed
  let given = left;                                       // the same text, once it is in the message box here
  const leaveQueue = new AbortController();
  let known!: (state: Ownership) => void;
  const ready = new Promise<Ownership>(resolve => { known = resolve; });
  const set = (next: Ownership) => {
    if (stopped || state === next) return;
    state = next;
    known(next);
    hooks.onState(next);
  };
  const owns = () => state === 'owner';
  const receive = (text: string, recipient: string) => { given = { text, recipient, at: Date.now() }; hooks.onDraft(text, recipient); };
  const recipient = () => hooks.recipient?.() ?? '';
  /** What a separate window left here, unless it was edited or sent since. */
  const unread = () => {
    const last = given && Date.now() - given.at < RELOAD_MS ? given : null, now = hooks.draft();
    given = null;
    return last?.text && (now === last.text || now.endsWith(`\n${last.text}`)) ? last : null;
  };
  const post = (message: Record<string, unknown>) => { try { channel?.postMessage({ ...message, from: me }); } catch { /* closed */ } };
  const lost = () => {
    free = null;
    if (sentDraft) { hooks.draftMoved(sentDraft); sentDraft = ''; }
    if (stopped) return;
    set('peer');
    queue();
  };
  /** Holds the lock until another window takes it or this one stops. */
  const hold = (granted: () => void) => {
    if (stopped) return undefined;
    const token = ++serial;
    granted();
    set('owner');
    return new Promise<void>(resolve => { free = () => { if (serial === token) free = null; resolve(); }; });
  };
  const request = (options: LockOptions, granted: () => void) => {
    let token = 0;
    return navigator.locks.request(name, options, lock => {
      if (!lock) return undefined;
      const held = hold(granted);
      token = serial;
      return held;
    }).catch(() => { if (token && token === serial) lost(); });
  };
  /** Waits for the owner to close. */
  function queue() {
    if (queued || stopped) return;
    queued = true;
    void request({ signal: leaveQueue.signal }, () => {
      queued = false;
      freedAt = Date.now();
      const last = left && freedAt - left.at < CLOSING_MS ? left : null;
      left = null;
      if (last?.text) receive(last.text, last.recipient);
    });
  }
  const take = async ({ soft = false, draft = false, reloaded = false } = {}) => {
    if (stopped) return false;
    if (owns()) return true;
    if (answer) return false;
    const reply = await new Promise<{ refused: boolean; draft: string; recipient: string } | null>(resolve => {
      const timer = setTimeout(() => { answer = null; resolve(null); }, ANSWER_MS);
      answer = value => { clearTimeout(timer); answer = null; resolve(value); };
      post({ type: 'take', soft, draft, reloaded });
    });
    // No answer: the owner is frozen, or it is closing and the queue hands the lock over.
    if (stopped || reply?.refused || (soft && !reply)) return owns();
    if (owns()) return true;
    await new Promise<void>(resolve => {
      void request({ steal: true }, resolve).finally(resolve);
    });
    if (reply?.draft) hooks.onDraft(reply.draft, reply.recipient);
    return owns();
  };
  /** Gives the replies up, and goes on with them if nobody takes the lock. */
  const release = (waitMs: number) => {
    hooks.release();
    const token = serial;
    setTimeout(() => { if (!stopped && owns() && serial === token) { sentDraft = ''; hooks.onState('owner'); } }, waitMs);
  };
  const hear = (event: MessageEvent) => {
    const message = event.data;
    if (stopped || !message || message.from === me) return;
    if (message.type === 'take' && owns()) {
      if (!hooks.canMove() || (message.soft && !hooks.yields())) { post({ type: 'refused', to: message.from }); return; }
      const back = message.draft !== true && message.reloaded === true ? unread() : null;
      sentDraft = message.draft === true ? hooks.draft() : back?.text ?? '';
      release(GRANT_MS);   // the window that asked can close before it takes the lock
      post({ type: 'granted', to: message.from, draft: sentDraft, recipient: back ? back.recipient : recipient() });
    } else if (message.to === me && (message.type === 'granted' || message.type === 'refused')) {
      answer?.({ refused: message.type === 'refused', draft: named(message.draft), recipient: named(message.recipient) });
    } else if (message.type === 'left' && typeof message.draft === 'string') {
      if (owns() && Date.now() - freedAt < CLOSING_MS) receive(message.draft, named(message.recipient));
      else left = { text: message.draft, recipient: named(message.recipient), at: Date.now() };
    } else if (message.type === 'changed' && state === 'peer') hooks.onChanged();
  };
  const leaving = () => {
    if (scope.popout && owns()) { const text = hooks.draft(); if (text.trim()) post({ type: 'left', draft: text, recipient: recipient() }); }
  };
  void digest([gatewayChannel('nerva.chat'), scope.principal, scope.session, scope.instance]).then(async key => {
    if (stopped) return;
    name = `nerva.chat.${key}`;
    channel = new BroadcastChannel(name);
    channel.onmessage = hear;
    window.addEventListener('pagehide', leaving);
    await new Promise<void>(resolve => {
      void request({ ifAvailable: true }, resolve).finally(resolve);
    });
    // A window opened for this conversation, or one that had it before it was reloaded, is given it.
    // The text a separate window left on its way out comes back with it.
    if (!state && (scope.popout || scope.hadIt)) await take({ reloaded: scope.popout && scope.hadIt === true });
    // The desktop app loads its hidden floating window at the same time as the main one.
    if (!state && scope.preferred) await take({ soft: true });
    if (!state && !stopped) { set('peer'); queue(); }
  }).catch(() => set('unmanaged'));
  return {
    ready, take, handOver: () => { if (owns() && hooks.canMove()) release(OPENING_MS); }, changed: () => post({ type: 'changed' }),
    stop: () => {
      stopped = true;
      window.removeEventListener('pagehide', leaving);
      leaveQueue.abort();
      free?.();
      channel?.close();
      known(state ?? 'unmanaged');
    },
  };
}
