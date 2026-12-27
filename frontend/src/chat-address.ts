/* H129 — the address of one conversation: /v2/chat?session=<id>&instance=<birth>[&hub=<gateway>].

   A conversation is named with its instance, so a bookmark never opens another conversation that
   later took the same id. `hub` names the gateway a window was opened on (gateway.ts): the same id
   on another hub is another conversation, and an address never moves a window between hubs. */
import { appUrl, logicalPath } from './base-path';
import { currentGateway } from './gateway';

export const CHAT_PATH = '/v2/chat';
const PARAMS = ['session', 'instance', 'hub'] as const;
const ID = /^[A-Za-z0-9_-]{1,128}$/;   // agents/core/validation.py is_valid_session_id
const INSTANCE = /^[\x21-\x7e]{1,200}$/;

export type ChatAddress = { session: string; instance: string | null };
/** `malformed`: the address names no conversation. `otherHub`: it names one of another hub. */
export type ChatAddressProblem = 'malformed' | 'otherHub';

const thisHub = () => currentGateway()?.id ?? '';

/** The conversation a URL names; null when it names none (the window's own one is shown). With a
 *  `problem` the address cannot be followed and `session` is empty. */
export function readChatAddress(href = window.location.href): ChatAddress & { problem?: ChatAddressProblem } | null {
  const url = new URL(href, window.location.origin);
  if ((logicalPath(url.pathname) ?? '').replace(/\/$/, '') !== CHAT_PATH || !url.searchParams.has('session')) return null;
  const session = url.searchParams.get('session')!, instance = url.searchParams.get('instance');
  if (!ID.test(session) || (instance !== null && !INSTANCE.test(instance))) return { session: '', instance: null, problem: 'malformed' };
  return (url.searchParams.get('hub') ?? '') === thisHub() ? { session, instance } : { session: '', instance: null, problem: 'otherHub' };
}

/** Takes the conversation out of a URL: another page, or another conversation, is being addressed. */
export function withoutChatAddress(url: URL): URL {
  for (const name of PARAMS) if (url.searchParams.has(name)) url.searchParams.delete(name);
  return url;
}

/** The ready href of a conversation (base path, ?demo and the like kept). */
export function chatHref(address: ChatAddress, href = window.location.href): string {
  const url = withoutChatAddress(new URL(href, window.location.origin));
  url.pathname = appUrl(CHAT_PATH);
  url.searchParams.set('session', address.session);
  if (address.instance) url.searchParams.set('instance', address.instance);
  if (thisHub()) url.searchParams.set('hub', thisHub());
  return `${url.pathname}${url.search}${url.hash}`;
}
