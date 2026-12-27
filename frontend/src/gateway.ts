/* H175 — which hub this window talks to.

   A window is opened on this hub, or on one gateway the owner saved, tested and chose. The
   choice is kept for the window (sessionStorage: an id and a name, never an access key). The
   page always comes from this hub; on a gateway its requests go to
   /api/gateways/<id>/hub/..., where this hub adds the access key and passes them on
   (agents/core/routers/gateways.py).

   Switching reloads the page: every stream, socket and timer of the old hub ends with it, and
   no half of the screen can be left talking to the wrong one. What the page keeps in the
   browser (drafts, the selected chat, unsent copies) is kept per gateway, so one hub's words
   are never offered to, or sent to, another. */
import { basePath, goesToGateway, setGatewayRoot } from './base-path';

export const LOCAL = 'local';
export type GatewayChoice = { id: string; label: string };

const CHOICE = 'nerva.gateway';
const ADMIN_KEY = 'hud.admin_token';
// This hub judges every request, also those it passes on, so its own sign-in is shared.
const SHARED = new Set([CHOICE, ADMIN_KEY, 'hud.user_token']);
const ID = /^gw_[0-9a-f]{16}$/;

declare global { interface Window { __NERVA_ASK_GATEWAY__?: boolean } }

let current: GatewayChoice | null = null;
let ownLocal: Storage | null = null;
let ownSession: Storage | null = null;
try { ownLocal = window.localStorage; ownSession = window.sessionStorage; } catch { /* storage is off: this hub only */ }

const prefixOf = (id: string) => `gw:${id}:`;

function savedChoice(): GatewayChoice | null {
  try {
    const saved = JSON.parse(ownSession?.getItem(CHOICE) || 'null');
    if (saved?.id === LOCAL || ID.test(saved?.id)) return { id: saved.id, label: String(saved.label || '') };
  } catch { /* damaged or unavailable: undecided */ }
  return null;
}

function saveChoice(choice: GatewayChoice): boolean {
  try { ownSession!.setItem(CHOICE, JSON.stringify(choice)); return true; } catch { return false; }
}

/** The gateway this window is opened on; null on this hub. */
export function currentGateway(): GatewayChoice | null { return current; }

// ---- boot --------------------------------------------------------------------------------------

/** Runs before any other module reads storage or sends a request. */
export function bootGateway(): void {
  const choice = savedChoice();
  if (!choice || choice.id === LOCAL) return;
  current = choice;
  setGatewayRoot(choice.id);
  const prefix = prefixOf(choice.id);
  for (const [name, store] of [['localStorage', ownLocal], ['sessionStorage', ownSession]] as const) {
    if (store) Object.defineProperty(window, name, { value: scopedStorage(store, prefix), configurable: true });
  }
  window.addEventListener('storage', (event) => rescope(event, prefix), true);
  const send = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname : input.url;
    if (!goesToGateway(url)) return send(input, init);
    // Passing a request on is an owner action, also where the page's own call needs less.
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    const key = ownLocal?.getItem(ADMIN_KEY);
    if (key && !headers.has('X-Admin-Token')) headers.set('X-Admin-Token', key);
    const response = await send(input, { ...init, headers });
    void note(response);
    return response;
  };
}

/** True when a new window should ask this hub which gateway it opens on. */
export function gatewayUndecided(): boolean {
  return window.__NERVA_ASK_GATEWAY__ === true && !!ownSession && !savedChoice();
}

/** Ask once. True: the choice is another gateway, and the page must load again on it. */
export async function chooseGateway(): Promise<boolean> {
  try {
    const key = ownLocal?.getItem(ADMIN_KEY);
    const answer = await fetch(basePath() + '/api/gateways/launch', {
      headers: key ? { 'X-Admin-Token': key } : {}, credentials: 'same-origin', cache: 'no-store',
      redirect: 'error', signal: AbortSignal.timeout(4000) });
    if (!answer.ok) return false;   // not signed in: this hub's page asks first, and loads again after
    const { gateway } = await answer.json();
    if (gateway && ID.test(gateway.id)) return saveChoice({ id: gateway.id, label: String(gateway.label || '') });
    saveChoice({ id: LOCAL, label: '' });
  } catch { /* no answer: this hub */ }
  return false;
}

/** Open this window on *choice* (LOCAL: back to this hub). Loads the page again. */
export function openGateway(choice: GatewayChoice): void {
  if (!saveChoice(choice)) return;
  // The chat in the address is one of the hub left behind, unless it names the chosen one (H129).
  const url = new URL(window.location.href);
  if (url.searchParams.has('session') && (url.searchParams.get('hub') ?? LOCAL) !== choice.id) {
    for (const name of ['session', 'instance', 'hub']) url.searchParams.delete(name);
    window.history.replaceState(window.history.state, '', url);
  }
  window.location.reload();
}

/** A removed gateway's drafts and selections go with it. */
export function forgetGateway(id: string): void {
  for (const store of [ownLocal, ownSession]) {
    if (store) Object.keys(store).filter((key) => key.startsWith(prefixOf(id))).forEach((key) => store.removeItem(key));
  }
}

/** Give a window opened from this one the same hub; returns how to name its storage keys. */
export function inheritGateway(child: Storage): (key: string) => string {
  const choice = savedChoice();
  if (choice) child.setItem(CHOICE, JSON.stringify(choice));
  return (key) => (current ? prefixOf(current.id) + key : key);
}

/** Windows on different hubs do not refresh each other. */
export function gatewayChannel(name: string): string { return current ? `${name}:${current.id}` : name; }

// ---- what the wire says ------------------------------------------------------------------------

export type GatewayTrouble = { code: string; message: string };
let trouble: GatewayTrouble | null = null;
const listeners = new Set<() => void>();

export function gatewayTrouble(): GatewayTrouble | null { return trouble; }
export function onGatewayTrouble(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** This hub marks each passed-on answer: `ok`, or why it could not pass the request on. */
async function note(response: Response): Promise<void> {
  const code = response.headers.get('X-Nerva-Gateway');
  if (!code || code === 'page_stays_there' || code === 'invalid_path') return;
  let next: GatewayTrouble | null = null;
  if (code !== 'ok') {
    if (trouble?.code === code) return;
    let message = '';
    try { message = String((await response.clone().json())?.message || ''); } catch { /* the code is enough */ }
    next = { code, message };
  }
  if (next === trouble) return;
  trouble = next;
  listeners.forEach((listener) => listener());
}

// ---- storage per gateway -----------------------------------------------------------------------

function scopedStorage(store: Storage, prefix: string): Storage {
  const real = (key: unknown) => (SHARED.has(String(key)) ? String(key) : prefix + String(key));
  const names = () => Object.keys(store).flatMap((key) => (
    SHARED.has(key) ? [key] : key.startsWith(prefix) ? [key.slice(prefix.length)] : []));
  const methods: Record<string, unknown> = { __proto__: null,
    getItem: (key: string) => store.getItem(real(key)),
    setItem: (key: string, value: string) => store.setItem(real(key), value),
    removeItem: (key: string) => store.removeItem(real(key)),
    key: (index: number) => names()[index] ?? null,
    clear: () => names().filter((key) => !SHARED.has(key)).forEach((key) => store.removeItem(real(key))),
  };
  return new Proxy(Object.create(Storage.prototype), {
    get: (_t, key) => (key === 'length' ? names().length
      : typeof key === 'symbol' ? undefined
        : key in methods ? methods[key] : store.getItem(real(key)) ?? undefined),
    set: (_t, key, value) => { store.setItem(real(key), String(value)); return true; },
    deleteProperty: (_t, key) => { store.removeItem(real(key)); return true; },
    has: (_t, key) => key === 'length' || key in methods || store.getItem(real(key)) !== null,
    ownKeys: names,
    getOwnPropertyDescriptor: (_t, key) => {
      const value = store.getItem(real(key));
      return value === null ? undefined : { value, writable: true, enumerable: true, configurable: true };
    },
  }) as Storage;
}

const passedOn = new WeakSet<Event>();

/** Another window's change reaches the page under the key the page uses, or not at all. */
function rescope(event: StorageEvent, prefix: string): void {
  if (passedOn.has(event) || event.key === null || SHARED.has(event.key)) return;
  event.stopImmediatePropagation();
  if (event.key.startsWith(prefix)) {
    const own = new StorageEvent('storage', {
      key: event.key.slice(prefix.length), oldValue: event.oldValue, newValue: event.newValue, url: event.url });
    passedOn.add(own);
    window.dispatchEvent(own);
  }
}
