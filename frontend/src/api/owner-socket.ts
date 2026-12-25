/** The owner's WebSockets (H159). A page can add no header to an upgrade, only protocol names, and
 * proxies log those. So the page asks for a ticket that opens this socket once, and neither the
 * owner token nor the session's value is ever in that list. */
import { appUrl } from '../base-path';
import { apiFetchOnce } from './client';
import { isNetworkedOrigin, loadOwnerSession, ownerSession } from './owner-session';

async function dial(path: string, ticketPath: string, query: string, protocol: string): Promise<WebSocket> {
  if (isNetworkedOrigin() && !ownerSession()) await loadOwnerSession();
  const response = await apiFetchOnce(ticketPath, { method: 'POST', admin: true });
  const ticket: unknown = response.ok ? (await response.json())?.ticket : null;
  if (typeof ticket !== 'string' || !/^[0-9a-f]{64}$/.test(ticket)) throw new Error('no ticket');
  const url = new URL(appUrl(path), window.location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.search = query;
  return new WebSocket(url.toString(), [protocol, 'nerva-ticket.' + ticket]);
}

/** Opens a socket and hands it to `opened`; `failed` when there is none to open. Call the result to
 * give up: a socket that is still on its way is then never handed over. */
export function openOwnerSocket(path: string, ticketPath: string, query: string, protocol: string,
  opened: (ws: WebSocket) => void, failed: () => void): () => void {
  let wanted = true;
  let socket: WebSocket | null = null;
  dial(path, ticketPath, query, protocol).then((ws) => {
    if (!wanted) { ws.close(); return; }
    socket = ws;
    opened(ws);
  }).catch(() => { if (wanted && !socket) failed(); });
  return () => { wanted = false; socket?.close(); };
}
