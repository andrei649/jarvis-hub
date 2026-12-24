import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SearchMemoryPlaces } from './search-memory';

const PLACES = [
  { name: 'sqlite', place: 'a file in this profile, on this computer', kept_after_restart: true, service: false, in_use: true },
  { name: 'memory', place: "this hub's memory, empty after a restart", kept_after_restart: false, service: false, in_use: false },
  { name: 'qdrant', place: 'a Qdrant service', kept_after_restart: true, service: true, in_use: false, address: 'nas.example:6333',
    other_computer: true, holds: [{ address: 'nas.example:6333/jarvis_memory', deletions_owed: 0 }] },
];
let sent: any[] = [];
let answer: { status: number; body: any };

beforeEach(() => {
  sent = [];
  answer = { status: 200, body: { ok: true, from: 'sqlite', to: 'qdrant', copied: 8, asked: 8, same: 8, erased: true, still_there: '' } };
  vi.stubGlobal('fetch', vi.fn(async (url: any, init: any = {}) => {
    if (init.method === 'POST') { sent.push([String(url), JSON.parse(init.body)]); return new Response(JSON.stringify(answer.body), { status: answer.status }); }
    return new Response(JSON.stringify({ in_use: 'sqlite', providers: PLACES }), { status: 200 });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); document.documentElement.lang = ''; });

const open = async () => fireEvent.click(await screen.findByRole('button', { name: 'move to qdrant' }));

describe('where search memory is kept', () => {
  it('names each place, offers no move to one that forgets, and sends nothing before the owner agrees to the address', async () => {
    const moved = vi.fn();
    render(<SearchMemoryPlaces onMoved={moved} />);
    await open();
    expect(screen.queryByRole('button', { name: 'move to memory' })).toBeNull();
    expect(screen.getByText(/nas\.example:6333 · another computer/)).toBeTruthy();
    const go = screen.getByRole('button', { name: /move now to qdrant/ }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('I agree that my texts are sent to nas.example:6333'));
    fireEvent.click(screen.getByRole('button', { name: /move now to qdrant/ }));
    await waitFor(() => expect(moved).toHaveBeenCalledTimes(1));
    expect(sent).toEqual([['/api/memory/provider/move', { provider: 'qdrant', allow: 'nas.example:6333' }]]);
    expect(screen.getByRole('status').textContent).toBe('Moved 8 texts, 8 of 8 searches answered the same. The old copy is erased.');
  });

  it('says why nothing was moved, and when the old copy is still there', async () => {
    answer = { status: 502, body: { ok: false, reason: 'not_moved', error: 'Nothing was changed: 3 of 8 texts did not arrive' } };
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    await open();
    fireEvent.click(screen.getByLabelText(/I agree/));
    fireEvent.click(screen.getByRole('button', { name: /move now to qdrant/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('Nothing was changed: 3 of 8 texts did not arrive');
    answer = { status: 200, body: { ok: true, copied: 8, asked: 0, same: 0, erased: false, still_there: 'Qdrant does not answer' } };
    fireEvent.click(screen.getByRole('button', { name: /move now to qdrant/ }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Moved 8 texts, but the old copy is not gone yet: Qdrant does not answer'));
  });

  it('speaks Romanian', async () => {
    document.documentElement.lang = 'ro';
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'mută în qdrant' }));
    expect(screen.getByLabelText('Sunt de acord ca textele mele să fie trimise la nas.example:6333')).toBeTruthy();
    expect(screen.getByText('folosit acum')).toBeTruthy();
  });
});
