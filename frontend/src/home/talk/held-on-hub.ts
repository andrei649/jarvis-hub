import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetchOnce } from '../../api/client';

/* H060 — what waits unsent in this conversation, as the hub keeps it. Every window, device,
   terminal and chat of the same person reads this list, so nothing of it is kept in the page. */

export interface HubHeldItem {
  readonly id: string; readonly number: number; readonly text: string; readonly agent: string;
  /** Where it was written: `web`, `telegram`. */
  readonly surface: string;
  /** `unconfirmed`: it was sent, and its reply was cut off. It is never sent again from here. */
  readonly state: 'held' | 'unconfirmed';
}
export interface HubHeldList { readonly session: string; readonly instance: string | null; readonly paused: boolean; readonly items: readonly HubHeldItem[] }

export interface HubHeld {
  readonly list: HubHeldList | null;
  refresh(): void;
  /** Keeps *text* on the hub: true once it is stored, null when this hub cannot (an older one, or
      out of reach), false when it refused. */
  hold(text: string, agent: string): Promise<boolean | null>;
  resume(): Promise<boolean>;
  drop(id: string): Promise<boolean>;
  /** H193: new words for one that waits. `changed` when it no longer holds *was*: the list then
      shows what it holds, or that it is gone. */
  edit(id: string, was: string, text: string): Promise<'saved' | 'changed' | 'failed'>;
}

const EVERY = 10_000;

/** The hub's answer, or null for anything else (an older hub, a refusal). */
export function heldList(value: any, session: string): HubHeldList | null {
  if (!value || value.session_id !== session || typeof value.paused !== 'boolean' || !Array.isArray(value.items)) return null;
  const items = value.items.filter((item: any) => item && typeof item.id === 'string' && Number.isInteger(item.number)
    && typeof item.text === 'string' && typeof item.agent === 'string' && (item.state === 'held' || item.state === 'unconfirmed'));
  return { session, instance: typeof value.session_instance === 'string' ? value.session_instance : null, paused: value.paused,
    items: items.map((item: any) => ({ id: item.id, number: item.number, text: item.text, agent: item.agent || 'jarvis',
      surface: typeof item.surface === 'string' ? item.surface : '', state: item.state })) };
}

const requestId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');

/** *identity* changes with the sign-in: one person's list is never left on screen for the next. */
export function useHeldOnHub(session: string | null, instance: string | null, enabled: boolean, identity: unknown = null): HubHeld {
  const [list, setList] = useState<HubHeldList | null>(null);
  const at = useRef({ session, instance, enabled });
  at.current = { session, instance, enabled };
  const asked = useRef(0);
  const take = useCallback((value: unknown, from: string | null, turn: number) => {
    // An answer that a later question or another conversation overtook is not the state any more.
    if (!from || from !== at.current.session || turn !== asked.current) return false;
    const next = heldList(value, from);
    if (next) setList(next);
    return !!next;
  }, []);
  const refresh = useCallback(() => {
    const { session: from, enabled: on } = at.current;
    if (!on || !from) return;
    const turn = ++asked.current;
    apiFetchOnce(`/chat/held?session_id=${encodeURIComponent(from)}`)
      .then(async answer => { if (answer.ok) take(await answer.json(), from, turn); })
      .catch(() => {});             // the last known list stays on screen
  }, [take]);
  const change = useCallback(async (path: string, body: Record<string, unknown>) => {
    const from = at.current.session, turn = ++asked.current;
    const answer = await apiFetchOnce(path, { method: 'POST', body: { session_id: from, ...body } });
    const value = await answer.json().catch(() => null);
    const shown = take(value, from, turn);
    if (!shown) refresh();
    return { status: answer.status, ok: answer.ok && value?.ok === true && !!heldList(value, from || ''),
      state: typeof value?.held?.state === 'string' ? value.held.state as string : '' };
  }, [take, refresh]);
  const hold = useCallback(async (text: string, agent: string) => {
    const { session: from, instance: bound, enabled: on } = at.current;
    if (!on || !from || !bound) return null;
    const request = { text, agent, expected_session_instance: bound, request_id: requestId() };
    // The same request again after a lost answer: the hub keeps it once.
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const { ok, status } = await change('/chat/held', request);
        return ok ? true : status === 409 ? false : null;
      } catch { /* the connection broke; ask once more */ }
    }
    return null;
  }, [change]);
  const resume = useCallback(() => change('/chat/held/resume', {}).then(done => done.ok, () => false), [change]);
  const drop = useCallback((id: string) => change(`/chat/held/${id}/drop`, {}).then(done => done.ok, () => false), [change]);

  const edit = useCallback((id: string, was: string, text: string) => change(`/chat/held/${id}/edit`, { was, text }).then(
    (done): 'saved' | 'changed' | 'failed' => done.ok ? 'saved' : done.status === 409 && done.state !== 'refused' ? 'changed' : 'failed',
    () => 'failed' as const), [change]);

  useEffect(() => { setList(null); refresh(); }, [session, instance, enabled, identity, refresh]);
  const shown = list && list.session === session && enabled ? list : null;
  const busy = !!shown && (shown.paused || shown.items.length > 0);
  useEffect(() => {
    if (!enabled || !session) return;
    const look = () => { if (document.visibilityState !== 'hidden') refresh(); };
    window.addEventListener('focus', look);
    document.addEventListener('visibilitychange', look);
    // Another window or the phone may send one: looked at only while something waits.
    const timer = busy ? window.setInterval(look, EVERY) : undefined;
    return () => { window.removeEventListener('focus', look); document.removeEventListener('visibilitychange', look); window.clearInterval(timer); };
  }, [enabled, session, busy, refresh]);
  return { list: shown, refresh, hold, resume, drop, edit };
}
