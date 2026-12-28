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
