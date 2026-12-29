/** Opens a chat in a window of its own.
 *
 *  A browser opens a new window. The desktop app opens none: its shell denies every new window,
 *  and its floating window is the separate one. The main window shows it and offers it the chat;
 *  the floating window then loads that chat exactly as a new browser window would. The offer names
 *  a conversation and carries no text: the hub checks the floating window's own sign-in. */
import { bindPopout, CHAT_RECIPIENT_KEY, openChatWindow, pinChat } from './chat-window';
import { hasDesktopBridge, isFloatingDesktop, showFloatingChat } from './desktop';
import { gatewayChannel } from './gateway';

export type PopoutProblem = 'blocked' | 'busy' | 'unavailable';
interface Held { readonly session: string; readonly instance: string }
interface Offer extends Held { readonly recipient: string | null }
/** `load`: nothing would be lost, so this window becomes that chat. `keep`: it shows that chat
 *  already and holds something. `busy`: it holds something of another chat. */
type Accept = (offer: Offer) => 'load' | 'keep' | 'busy';

const CHANNEL = 'nerva-desktop-popout';
const ANSWER_MS = 4000;
const HOLDS_MS = 1500;

export function popoutProblem(problem: PopoutProblem, ro: boolean): string {
  return {
    blocked: ro ? 'Permite ferestrele noi și stocarea locală, apoi încearcă din nou.' : 'Allow pop-ups and local storage, then try again.',
    busy: ro ? 'Fereastra plutitoare are text netrimis, un atașament sau un răspuns în curs în altă conversație. Termină acolo, apoi încearcă din nou.'
      : 'The floating window has unsent text, an attachment or a running reply in another chat. Finish there, then try again.',
    unavailable: ro ? 'Fereastra plutitoare nu a răspuns sau este deschisă pe alt gateway. Conversația rămâne aici.' : 'The floating window did not answer, or it is open on another gateway. The chat stays here.',
  }[problem];
}

function load(offer: Offer): 'opened' | 'blocked' {
  try { sessionStorage.removeItem(CHAT_RECIPIENT_KEY); bindPopout(sessionStorage, offer.session, offer.instance, offer.recipient); } catch { return 'blocked'; }
  setTimeout(() => window.location.reload(), 0);
  return 'opened';
}

let accept: Accept | null = null;
function answer(offer: Offer): 'opened' | PopoutProblem {
  const decision = accept?.(offer) ?? 'busy';
  if (decision === 'load') return load(offer);
  if (decision === 'keep') return 'opened';
  return 'busy';
}

/** The floating window's side. `holds` names the chat that was moved into it, if any. */
export function receivePopout(handler: Accept, holds: () => Held | null): () => void {
  accept = handler;
  const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel(gatewayChannel(CHANNEL));
  if (channel) channel.onmessage = ({ data }) => {
    if (typeof data?.holding === 'string') {
      const held = holds();
      if (held) channel.postMessage({ holds: data.holding, ...held });
      return;
    }
    if (typeof data?.offer !== 'string' || typeof data.session !== 'string' || !data.session || typeof data.instance !== 'string' || !data.instance) return;
    channel.postMessage({ answered: data.offer, result: answer({ session: data.session, instance: data.instance,
      recipient: typeof data.recipient === 'string' ? data.recipient : null }) });
  };
  return () => { if (accept === handler) accept = null; channel?.close(); };
}

/** The chat that was moved into the floating window, asked by the main one. */
export async function floatingChat(): Promise<Held | null> {
  if (typeof BroadcastChannel === 'undefined') return null;
  const channel = new BroadcastChannel(gatewayChannel(CHANNEL)), id = crypto.randomUUID();
  try {
    return await new Promise(resolve => {
      setTimeout(() => resolve(null), HOLDS_MS);
      channel.onmessage = ({ data }) => {
        if (data?.holds !== id) return;
        const { session, instance } = data;
        resolve(typeof session === 'string' && session && typeof instance === 'string' && instance ? { session, instance } : null);
      };
      channel.postMessage({ holding: id });
    });
  } finally { channel.close(); }
}

async function offerToFloating(offer: Offer, bindParent: boolean): Promise<'opened' | PopoutProblem> {
  if (typeof BroadcastChannel === 'undefined') return 'unavailable';
  try { await showFloatingChat(); } catch { return 'unavailable'; }
  const channel = new BroadcastChannel(gatewayChannel(CHANNEL)), id = crypto.randomUUID();
  try {
    return await new Promise(resolve => {
      const timer = setTimeout(() => resolve('unavailable'), ANSWER_MS);
      channel.onmessage = ({ data }) => {
        if (data?.answered !== id) return;
        clearTimeout(timer);
        const result = data.result === 'opened' || data.result === 'blocked' || data.result === 'busy' ? data.result : 'unavailable';
        if (result === 'opened' && bindParent) pinChat(offer.session, offer.instance);
        resolve(result);
      };
      channel.postMessage({ ...offer, offer: id });
    });
  } finally { channel.close(); }
}

/** Runs its browser half inside the click, or the browser blocks the window. */
export function popOutChat(session: string, instance: string, recipient: string | null, bindParent = true): Promise<'opened' | PopoutProblem> {
  const offer = { session, instance, recipient };
  if (isFloatingDesktop()) return Promise.resolve(answer(offer));
  if (hasDesktopBridge()) return offerToFloating(offer, bindParent);
  return Promise.resolve(openChatWindow(session, instance, recipient, bindParent) ? 'opened' : 'blocked');
}
