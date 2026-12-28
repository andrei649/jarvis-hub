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
let list: any[] = PLACES;
let answer: { status: number; body: any };

beforeEach(() => {
  sent = [];
  list = PLACES;
  answer = { status: 200, body: { ok: true, from: 'sqlite', to: 'qdrant', copied: 8, asked: 8, same: 8, erased: true, still_there: '' } };
  vi.stubGlobal('fetch', vi.fn(async (url: any, init: any = {}) => {
    if (init.method === 'POST' || init.method === 'PUT') { sent.push([String(url), JSON.parse(init.body)]); return new Response(JSON.stringify(answer.body), { status: answer.status }); }
    return new Response(JSON.stringify({ in_use: 'sqlite', providers: list }), { status: 200 });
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

  it('takes the agreement back in one click, says what stays there, and offers it only where there is one to take back', async () => {
    const [here, , there] = PLACES;
    list = [{ ...here, in_use: false }, { ...there, in_use: true, agreed: 'setting' }];
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    const stop = await screen.findByRole('button', { name: 'withdraw agreement for nas.example:6333' });
    list = [{ ...here, in_use: false }, { ...there, in_use: true, agreed: '' }];
    fireEvent.click(stop);
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/^Nothing more is sent to nas\.example:6333\. What it already holds stays there/));
    expect(sent).toEqual([['/api/admin/settings/memory', { values: { provider_consent: '' } }]]);
    await screen.findByText(/without your agreement: nothing is sent to it/);
    expect(screen.queryByRole('button', { name: /withdraw agreement/ })).toBeNull();
  });

  it('does not say it stopped when the hub refused, and names an agreement only the environment can take back', async () => {
    list = [{ ...PLACES[2], in_use: true, agreed: 'setting' }];
    answer = { status: 409, body: { error: 'an administrator pinned this setting' } };
    const { unmount } = render(<SearchMemoryPlaces onMoved={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /withdraw agreement/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('an administrator pinned this setting');
    unmount();
    list = [{ ...PLACES[2], in_use: true, agreed: 'environment' }];
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    await screen.findByText(/agreed in the hub's own environment/);
    expect(screen.queryByRole('button', { name: /withdraw agreement/ })).toBeNull();
  });

  it('speaks Romanian', async () => {
    document.documentElement.lang = 'ro';
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'mută în qdrant' }));
    expect(screen.getByLabelText('Sunt de acord ca textele mele să fie trimise la nas.example:6333')).toBeTruthy();
    expect(screen.getByText('folosit acum')).toBeTruthy();
  });

  it('gives up a service that is gone only after the owner confirms, and says why when the hub refuses', async () => {
    const moved = vi.fn();
    answer = { status: 200, body: { ok: true, given_up: [{ address: 'nas.example:6333/jarvis_memory', deletions_owed: 1 }] } };
    render(<SearchMemoryPlaces onMoved={moved} />);
    const gone = { name: 'nas.example:6333/jarvis_memory is gone for good' };
    fireEvent.click(await screen.findByRole('button', gone));
    expect(sent).toEqual([]);
    expect(screen.getByText(/it has every text it had, and you have to delete them/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'yes, it is gone' }));
    await waitFor(() => expect(moved).toHaveBeenCalledTimes(1));
    expect(sent).toEqual([['/api/memory/provider/gone', { address: 'nas.example:6333/jarvis_memory' }]]);
    expect(screen.getByRole('status').textContent).toMatch(/does not wait for .* any more\. What was there was not erased/);
    answer = { status: 409, body: { ok: false, reason: 'answers', error: 'Qdrant at nas.example:6333 answers, so it was not given up.' } };
    fireEvent.click(screen.getByRole('button', gone));
    fireEvent.click(screen.getByRole('button', { name: 'yes, it is gone' }));
    expect((await screen.findByRole('alert')).textContent).toContain('answers, so it was not given up');
  });

  it('does not offer to give up the service in use', async () => {
    list = [{ ...PLACES[2], in_use: true }];
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    await screen.findByText('in use');
    expect(screen.queryByRole('button', { name: /gone for good/ })).toBeNull();
  });

  it('offers to give up an older service while another one of the same kind is in use', async () => {
    list = [{ ...PLACES[2], in_use: true, holds: [...PLACES[2].holds!, { address: 'old.example:6333/jarvis_memory', deletions_owed: 2 }] }];
    render(<SearchMemoryPlaces onMoved={() => {}} />);
    await screen.findByText('in use');
    expect(screen.getAllByRole('button', { name: /gone for good/ }).map((b) => b.textContent)).toEqual(['old.example:6333/jarvis_memory is gone for good']);
  });
});
