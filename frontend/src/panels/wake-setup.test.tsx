/* H602 — the check, the opt-in model and the start and stop of the hub's microphone, on the Voice support page. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiGet = vi.fn();
const apiPost = vi.fn();
const apiDelete = vi.fn();
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  apiGet: (...a: any[]) => apiGet(...a), apiPost: (...a: any[]) => apiPost(...a), apiDelete: (...a: any[]) => apiDelete(...a),
}));

import { WakeSetup } from './wake-setup';

const model = { id: 'any-word', title: 'Any wake word', about: 'A small speech model.', source: 'https://models.example/base', licence: 'MIT',
  bytes: 147_882_941, folder: '<data>/voice/wake/whisper-base', files: ['config.json', 'model.bin'], state: 'absent' };
const answer = (over: object = {}) => ({ ready: false, listening: false, stopped: false,
  words: [{ word: 'nerva', heard: false, message: 'No model here knows this word.' }, { word: 'jarvis', heard: true, say: 'Hey Jarvis' }],
  checks: [{ id: 'microphone', ok: false, says: 'This computer cannot record.', fix: 'Install pyaudio.' }, { id: 'free', ok: true, says: 'Nobody else has the microphone.' }],
  models: [model], ...over });

describe('the wake word card', () => {
  beforeEach(() => { apiGet.mockReset(); apiPost.mockReset(); apiDelete.mockReset(); });

  it('says what is missing and downloads nothing before the button is pressed', async () => {
    apiGet.mockResolvedValue(answer());
    apiPost.mockResolvedValue({ ok: true });
    render(<WakeSetup />);
    const ready = within(await screen.findByRole('group', { name: 'is it ready' }));
    expect(ready.getByText('Install pyaudio.')).toBeTruthy();
    expect(within(screen.getByRole('group', { name: 'wake words' })).getByText(/Hey Jarvis/)).toBeTruthy();
    expect(screen.getByText(/licence MIT/).textContent).toContain('copy config.json, model.bin from there into <data>/voice/wake/whisper-base');
    expect(apiPost).not.toHaveBeenCalled();
    apiGet.mockResolvedValue(answer({ models: [{ ...model, state: 'downloading', done: 40_000_000 }] }));
    fireEvent.click(screen.getByRole('button', { name: 'set up (148 MB)' }));
    expect(apiPost).toHaveBeenCalledWith('/api/voice/wake/models/any-word', {}, { admin: true });
    await screen.findByText('40 of 148 MB');
    apiGet.mockResolvedValue(answer({ models: [{ ...model, state: 'ready' }] }));
    await screen.findByText('set up', {}, { timeout: 4000 });                  // it looks again by itself
  });

  it('shows why a download was refused', async () => {
    apiGet.mockResolvedValue(answer());
    apiPost.mockRejectedValue(Object.assign(new Error('403'), { body: { detail: 'It is one of your refused websites.' } }));
    render(<WakeSetup />);
    fireEvent.click(await screen.findByRole('button', { name: /^set up/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('It is one of your refused websites.');
  });

  it('stops the hub’s microphone and starts it again', async () => {
    apiGet.mockResolvedValue(answer({ listening: true, ready: true }));
    apiPost.mockResolvedValue({ ok: true });
    render(<WakeSetup />);
    const stop = await screen.findByRole('button', { name: 'stop listening' });
    apiGet.mockResolvedValue(answer({ stopped: true, ready: true }));
    fireEvent.click(stop);
    expect(apiPost).toHaveBeenLastCalledWith('/api/voice/mic/stop', { surface: 'host:hub' });
    fireEvent.click(await screen.findByRole('button', { name: 'start listening' }));
    await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith('/api/voice/wake/listen', {}));
  });
});
