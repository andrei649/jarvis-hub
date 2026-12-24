import { appUrl } from '../base-path';

export function backupSaveWorker(): ServiceWorker | null {
  try {
    const worker = navigator.serviceWorker?.controller;
    return worker?.scriptURL === new URL(appUrl('/sw-v2.js'), location.origin).href ? worker : null;
  } catch {
    return null; // Browser storage policy can deny service worker access.
  }
}

// A form navigation gives the browser ownership of the attachment. No hub
// credential, archive name or transfer identifier goes in the navigation URL.
export function saveBackup(worker: ServiceWorker, response: Response, filename: string): Promise<void> {
  const stream = response.body!;
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
  const {port1, port2} = new MessageChannel();
  const frame = document.createElement('iframe');
  frame.hidden = true;
  frame.name = 'backup-' + id;
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => finish(false), 12000);
    function finish(started: boolean) {
      clearTimeout(timer);
      port1.close();
      if (started) {
        // Let the browser process the attachment response before removing its frame.
        setTimeout(() => frame.remove(), 30000);
        resolve();
      } else {
        frame.remove();
        if (!stream.locked) void stream.cancel().catch(() => {});
        reject(Object.assign(new Error('stream_unavailable'), {body:{error:
          'Cannot start this download. Reload the page and retry, or copy the archive from the backups folder.'}}));
      }
    }
    port1.onmessage = ({data}) => {
      if (data === 'started') return finish(true);
      if (data !== 'ready' || frame.isConnected) return finish(false);
      const form = document.createElement('form');
      form.method = 'post';
      form.action = appUrl('/_backup-save');
      form.target = frame.name;
      const field = document.createElement('input');
      field.type = 'hidden';
      field.name = 'id';
      field.value = id;
      form.append(field);
      document.body.append(frame, form);
      try { form.submit(); } catch { finish(false); } finally { form.remove(); }
    };
    port1.onmessageerror = () => finish(false);
    const size = response.headers.has('Content-Encoding') ? null : response.headers.get('Content-Length');
    try { worker.postMessage({type:'backup-save', id, filename, size, stream}, [port2, stream]); }
    catch { port2.close(); finish(false); }
  });
}

const TICKET_WAIT_MS = 3000;
const TICKET_FRAME_MS = 10 * 60 * 1000;

/** Post a one-use ticket in a form and let the browser save the answer itself. The ticket goes
 *  in the body, never in the address. An attachment never loads a page into the frame, so a page
 *  that does load there is the hub's refusal. One that comes within three seconds rejects; a
 *  later one, from a busy hub, goes to `onRefused`. The frame stays long enough for the answer:
 *  taking it away ends a request that is still waiting. */
export function saveBackupWithTicket(ticket: string, onRefused?: (error: Error) => void): Promise<void> {
  const frame = document.createElement('iframe');
  frame.hidden = true;
  frame.name = 'backup-ticket-' + Date.now().toString(36);
  const form = document.createElement('form');
  form.method = 'post';
  form.action = appUrl('/api/backup/download');
  form.target = frame.name;
  const field = document.createElement('input');
  field.type = 'hidden';
  field.name = 'ticket';
  field.value = ticket;
  form.append(field);
  document.body.append(frame, form);
  return new Promise<void>((resolve, reject) => {
    let waiting = true;
    const asked = setTimeout(() => { waiting = false; resolve(); }, TICKET_WAIT_MS);
    const gone = setTimeout(() => frame.remove(), TICKET_FRAME_MS);
    frame.addEventListener('load', () => {
      if (frame.contentDocument?.URL === 'about:blank') return;   // the empty frame itself
      clearTimeout(asked);
      clearTimeout(gone);
      let why = '';
      try {
        const said = JSON.parse(frame.contentDocument?.body?.textContent || '');
        why = [said.error, said.detail].find((text) => typeof text === 'string') || '';
      } catch { /* not the hub's JSON */ }
      frame.remove();
      const refusal = Object.assign(new Error('download_refused'), {body:{error: why ||
        'The hub did not start this download. Retry, or copy the archive from the backups folder.'}});
      if (waiting) reject(refusal); else onRefused?.(refusal);
    });
    try { form.submit(); } finally { form.remove(); }
  });
}
