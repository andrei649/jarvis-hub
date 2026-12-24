import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiFetchOnce } from './api/client';
import { boardPath, kanbanEventsQuery, uploadAttachment, downloadAttachment, createKanbanSocket } from './panels/kanban/api';

vi.mock('./api/client', () => ({
  apiFetchOnce: vi.fn(), apiGet: vi.fn(), apiPost: vi.fn(), apiPatch: vi.fn(), apiDelete: vi.fn(), getAdminToken: () => 'test-admin', getToken: () => 'test-user',
  editedProfileHeader: () => ({}), profileReading: () => null, namedWrite: (_method: string, _path: string, sent: unknown) => sent,
}));
vi.mock('./base-path', () => ({ appUrl: (path: string) => `/v2${path}` }));

describe('Kanban transport', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('scopes board and event URLs to the selected slug and snapshot cursor', () => {
    expect(boardPath('team one')).toBe('/api/kanban/board?board=team+one');
    expect(kanbanEventsQuery('team one', 43)).toBe('board=team+one&since=43');
  });

  it('opens each board with a ticket of its own, never the owner token, and rejects stale frames', async () => {
    const sockets: FakeSocket[] = [];
    vi.stubGlobal('WebSocket', class extends FakeSocket { constructor(url: string, protocols: string[]) { super(url, protocols); sockets.push(this); } });
    let issued = 0;
    vi.mocked(apiFetchOnce).mockImplementation(async () => Response.json({ ticket: String(++issued).repeat(64) }));
    const onFrame = vi.fn();
    const first = createKanbanSocket('alpha', 7, onFrame);
    await vi.waitFor(() => expect(sockets).toHaveLength(1));
    first.close();
    const second = createKanbanSocket('beta', 9, onFrame);
    await vi.waitFor(() => expect(sockets).toHaveLength(2));
    sockets[0].emit({ events: [{ id: 8 }] });
    sockets[1].emit({ events: [{ id: 10 }] });
    expect(sockets[0].closed).toBe(true);
    expect(onFrame).toHaveBeenCalledTimes(1);
    expect(sockets[1].url).toBe('ws://localhost:3000/v2/api/kanban/events?board=beta&since=9');
    expect(sockets[1].protocols).toEqual(['nerva-kanban', 'nerva-ticket.' + '2'.repeat(64)]);
    expect(apiFetchOnce).toHaveBeenCalledWith('/api/kanban/events/ticket', { method: 'POST', admin: true });
    second.close();
  });

  it('tries again later when the hub gives no ticket, and opens nothing once the board was left', async () => {
    const sockets: FakeSocket[] = [];
    vi.stubGlobal('WebSocket', class extends FakeSocket { constructor(url: string, protocols: string[]) { super(url, protocols); sockets.push(this); } });
    vi.mocked(apiFetchOnce).mockImplementation(async () => new Response('{}', { status: 401 }));
    const lost = vi.fn();
    createKanbanSocket('alpha', 7, vi.fn(), lost);
    await vi.waitFor(() => expect(lost).toHaveBeenCalledTimes(1));
    expect(sockets).toHaveLength(0);
    let answer!: (r: Response) => void;
    vi.mocked(apiFetchOnce).mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    const left = createKanbanSocket('alpha', 7, vi.fn(), lost);
    left.close();
    answer(Response.json({ ticket: '3'.repeat(64) }));
    await vi.waitFor(() => expect(sockets[0]?.closed).toBe(true));
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('uploads exactly one multipart file and downloads by integer attachment ID with admin auth', async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ attachment: { id: 3 } }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    vi.stubGlobal('fetch', fetcher);
    await uploadAttachment('alpha', 't_1', new File(['hello'], 'note.txt', { type: 'text/plain' }));
    const [uploadUrl, uploadInit] = fetcher.mock.calls[0] as [string, RequestInit];
    expect(uploadUrl).toBe('/v2/api/kanban/tasks/t_1/attachments?board=alpha');
    expect((uploadInit.body as FormData).getAll('file')).toHaveLength(1);
    expect((uploadInit.headers as Record<string, string>)['X-Admin-Token']).toBe('test-admin');
    await downloadAttachment('alpha', 3);
    expect(fetcher.mock.calls[1][0]).toBe('/v2/api/kanban/attachments/3?board=alpha');
    await expect(downloadAttachment('alpha', '3/../../bad' as unknown as number)).rejects.toThrow('integer attachment ID');
  });
});

class FakeSocket {
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  closed = false;
  constructor(public url: string, public protocols: string[]) {}
  close() { this.closed = true; this.onclose?.(); }
  emit(value: unknown) { this.onmessage?.({ data: JSON.stringify(value) }); }
}
