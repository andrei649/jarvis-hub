import {apiGet, getAdminToken, getToken} from './api/client';
import {appUrl} from './base-path';
import {inheritGateway} from './gateway';
import type {CurrentSessionSnapshot} from './session-recovery';

export function windowCommand(text:string) {
  return /^\/(open|branch)(?:\s+([\s\S]*))?$/i.exec(text.trim());
}

/** What a chat command that moves the conversation to another session leaves to show:
 * `fresh` starts empty, `copy` holds earlier messages the page has to read again. */
export function sessionChange(text:string): 'fresh' | 'copy' | null {
  const [, name = '', args = ''] = /^\/(\w+)(?:\s+([\s\S]*))?$/.exec(text.trim()) || [];
  switch (name.toLowerCase()) {
    case 'new': case 'reset': return 'fresh';
    case 'topic': return /^new(\s|$)/i.test(args) ? 'fresh' : null;
    case 'undo': case 'retry': return 'copy';
    case 'compress': return /--preview/i.test(args) ? null : 'copy';
    default: return null;
  }
}

/** `/new` leaves the conversation for a fresh one, so it needs no turn in the current one. */
export function startsNewChat(text:string) {
  return sessionChange(text) === 'fresh';
}

export const CHAT_SESSION_KEY = 'nerva.chat.session_id';
export const CHAT_RECIPIENT_KEY = 'nerva.chat.recipient';
const bindingKey = 'nerva.chat.window';
const popoutKey = 'nerva.chat.popout';
const reconnectKey = 'nerva.chat.reconnect';

/** Replies survive a lost connection unless this browser was told otherwise. */
export function savedReconnect(): boolean {
  try { return localStorage.getItem(reconnectKey) !== 'off'; } catch { return true; }
}

export function saveReconnect(enabled: boolean) {
  try { if (enabled) localStorage.removeItem(reconnectKey); else localStorage.setItem(reconnectKey, 'off'); }
  catch { /* The choice still holds until this page closes. */ }
}

const cutOffKey = 'nerva.chat.keep_cut_off';

/** H678 — whether the hub keeps the words of a reply that was cut off. It does so for its owner unless
 *  this browser was told otherwise; for another sign-in only when it was asked to here. */
export function savedCutOff(): boolean {
  let chosen: string | null = null;
  try { chosen = localStorage.getItem(cutOffKey); } catch { /* the default applies */ }
  return chosen === null ? !getToken() || !!getAdminToken() : chosen === 'on';
}

export function saveCutOff(enabled: boolean) {
  try { localStorage.setItem(cutOffKey, enabled ? 'on' : 'off'); } catch { /* The choice still holds until this page closes. */ }
}

/** Whether this window was opened to hold its conversation, until another window takes it back. */
export function isPopout(): boolean {
  try { return sessionStorage.getItem(popoutKey) === '1'; } catch { return false; }
}

const ownerKey = 'nerva.chat.owner';

/** Whether this window wrote in the conversation before it was reloaded. */
export function hadChat(id: string): boolean {
  try { return sessionStorage.getItem(ownerKey) === id; } catch { return false; }
}

export function noteChatOwner(id: string | null) {
  try { if (id) sessionStorage.setItem(ownerKey, id); else sessionStorage.removeItem(ownerKey); }
  catch { /* storage unavailable */ }
}

export function endPopout() {
  try { sessionStorage.removeItem(popoutKey); } catch { /* storage unavailable */ }
}

export function windowInstance(id:string): string | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(bindingKey) || 'null');
    return saved?.id === id && typeof saved.instance === 'string' ? saved.instance : null;
  } catch { return null; }
}

export function saveSelection(id:string, instance:string|null) {
  try {
    sessionStorage.setItem(CHAT_SESSION_KEY, id);
    if (sessionStorage.getItem(bindingKey) && instance)
      sessionStorage.setItem(bindingKey, JSON.stringify({id,instance}));
  } catch { /* The in-memory selection still works without storage. */ }
}

/** What a page needs to load as the separate window of one conversation. */
export function bindPopout(storage: Storage, id: string, instance: string, recipient: string | null, key = (name: string) => name): string {
  const binding = JSON.stringify({id,instance});
  storage.setItem(key(CHAT_SESSION_KEY),id);
  storage.setItem(key(bindingKey),binding);
  storage.setItem(key(popoutKey),'1');
  if (recipient) storage.setItem(key(CHAT_RECIPIENT_KEY),recipient);
  return binding;
}

/** Keeps this window on the exact conversation it moved into a separate one. */
export function pinChat(id: string, instance: string) {
  try { sessionStorage.setItem(bindingKey, JSON.stringify({id,instance})); } catch { /* the selection in memory still holds */ }
}

export function openChatWindow(id:string, instance:string, recipient:string|null, bindParent = true): boolean {
  let child: Window | null;
  try { child = window.open('about:blank', '_blank'); }
  catch { return false; }
  if (!child || child === window) return false;
  try {
    // A blank child inherits a copy of tab storage. Remove it before loading the app.
    child.opener = null;
    child.sessionStorage.clear();
    const binding = bindPopout(child.sessionStorage,id,instance,recipient,inheritGateway(child.sessionStorage));
    if (bindParent) sessionStorage.setItem(bindingKey,binding);
    child.location.replace(appUrl('/v2/chat'));
    return true;
  } catch {
    child.close();
    return false;
  }
}

export async function readChatView(id:string, expected=windowInstance(id)) {
  const query = expected ? '?expected_session_instance=' + encodeURIComponent(expected) : '';
  const view = await apiGet<CurrentSessionSnapshot>('/sessions/' + encodeURIComponent(id) + '/view' + query, {admin:true});
  if (view?.session !== id || !Array.isArray(view.turns)) throw new Error('Invalid conversation view');
  if (expected && view.session_instance !== expected)
    throw Object.assign(new Error('Conversation replaced'), {status:409,body:{error:'session_replaced'}});
  return view;
}
