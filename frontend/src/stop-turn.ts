import { apiFetchOnce } from './api/client';

/* H060 — Stop for one reply. The hub also holds what is written in that chat afterwards. */

/** The hub answered, and it did not take the Stop. */
export class HubRefusal extends Error {}

const AGAIN_MS = 3_000;
/** The hub keeps a reply nobody reads for at most an hour (channels.web_detached_seconds). */
const GIVE_UP_MS = 3_600_000;

/** `hold`: what is written there afterwards waits until it is sent by hand. Somebody who talks over an
    answer has the next message ready, so theirs does not (H611). */
export async function postStop(turnId: string, admin: boolean, signal?: AbortSignal, hold = true): Promise<{ stopped: boolean; held: boolean }> {
  const ask = (body: Record<string, unknown>) => apiFetchOnce('/chat/interrupt', { method: 'POST', body, admin, signal });
  let response = await ask({ turn_id: turnId, ...(hold ? { hold: true } : {}) });
  if (hold && response.status === 422) response = await ask({ turn_id: turnId });   // a hub from before the hold
  if ([502, 503, 504].includes(response.status)) throw new Error('unreachable');   // a proxy in front of the hub
  if (!response.ok) throw new HubRefusal(String(response.status));
  const answer = await response.json();
  return { stopped: answer?.ok === true && Number.isInteger(answer.interrupted) && answer.interrupted > 0, held: answer?.held === true };
}

/** Offers the Stop again until the hub answers: whether it stopped something, or null when it
    refused or never came back. Coming back online asks at once. */
export async function stopWhenBack(stop: () => Promise<boolean>): Promise<boolean | null> {
  const until = Date.now() + GIVE_UP_MS;
  while (Date.now() < until) {
    await new Promise<void>(resolve => {
      const go = () => { clearTimeout(timer); window.removeEventListener('online', go); resolve(); };
      const timer = setTimeout(go, AGAIN_MS);
      window.addEventListener('online', go);
    });
    try { return await stop(); } catch (error) { if (error instanceof HubRefusal) return null; }
  }
  return null;
}
