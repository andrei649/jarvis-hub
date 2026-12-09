import { apiFetchOnce } from './api/client';

// Only an authenticated, explicit missing result can offer recovery. An older
// hub, a proxy error or loss of access says nothing about the selected chat.
async function presence(id: string, signal: AbortSignal) {
  if (!/^[a-zA-Z0-9_-]{1,128}$/.test(id)) return 'unsupported';
  try {
    const response = await apiFetchOnce(`/sessions/${encodeURIComponent(id)}/presence?wait=0`,
      {admin: true, signal});
    if ([401, 403, 404, 405].includes(response.status)) return 'unsupported';
    if (!response.ok) return 'unknown';
    const data = await response.json();
    if (signal.aborted) return 'unknown';
    if (data?.state === 'missing' && data.instance === null) return 'missing';
    return data?.state === 'present' && typeof data.instance === 'string' && data.instance
      ? {instance: data.instance} : 'unknown';
  } catch {
    return 'unknown';
  }
}

export async function chatIsMissing(id: string): Promise<boolean> {
  const request = new AbortController();
  const timeout = setTimeout(() => request.abort(), 10_000);
  try { return await presence(id, request.signal) === 'missing'; }
  finally { clearTimeout(timeout); }
}

export function watchChat(id: string, missing: () => void, present?: (instance: string) => void): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout>;
  let request: AbortController;
  const poll = async () => {
    request = new AbortController();
    timer = setTimeout(() => request.abort(), 30_000);
    // Several windows share the browser's HTTP connection limit. Leave room for chat.
    const state = await presence(id, request.signal);
    clearTimeout(timer);
    if (stopped || state === 'unsupported') return;
    if (state === 'missing') { missing(); return; }
    if (typeof state === 'object') present?.(state.instance);
    timer = setTimeout(poll, typeof state === 'object' ? 4000 : 30_000);
  };
  void poll();
  return () => { stopped = true; clearTimeout(timer); request.abort(); };
}
