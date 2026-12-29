/* H602 — an open microphone is named on the page, with a stop that reaches it. */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()), apiGet: (...a: any[]) => apiGet(...a), apiPost: (...a: any[]) => apiPost(...a),
}));

import { micClientId } from '../mic-lease';
import { LOOK_MS, MicrophoneBar } from './MicrophoneBar';

const held = (...surfaces: string[]) => ({ devices: surfaces.map((surface) => ({ device: surface, holder: { surface } })) });
const closed = { open: false, waiting: false, stop: () => {} };

beforeEach(() => { apiGet.mockReset(); apiPost.mockReset(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('the bar of open microphones', () => {
  it('names the microphone of Nerva’s computer in a plain browser and stops it', async () => {
    apiGet.mockResolvedValueOnce(held('host:hub')).mockResolvedValue(held());
    apiPost.mockResolvedValue({ ok: true, stopped: true });
    render(<MicrophoneBar lang="en" state="armed" own={closed} />);
    await screen.findByText('Nerva’s computer is listening for the wake word');
    fireEvent.click(screen.getByRole('button', { name: /^Stop/ }));
    expect(apiPost).toHaveBeenCalledWith('/api/voice/mic/stop', { surface: 'host:hub' });
    await waitFor(() => expect(screen.queryByRole('region')).toBeNull());
  });

  it('says when it could not be stopped, and keeps the button', async () => {
    apiGet.mockResolvedValue(held('host:hub'));
    apiPost.mockRejectedValue(new Error('offline'));
    render(<MicrophoneBar lang="ro" state="listening" own={closed} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Oprește: Calculatorul Nervei înregistrează ce se spune' }));
    await screen.findByRole('alert');
    expect((screen.getByRole('button', { name: /^Oprește/ }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('does not call the microphone of Nerva’s computer open while the hub says that it is not', async () => {
    apiGet.mockResolvedValue(held('host:hub'));                      // allowed to listen, and the device is unplugged
    render(<MicrophoneBar lang="en" state="off" own={closed} />);
    const bar = await screen.findByRole('region');
    expect(bar.textContent).toContain('Nerva’s computer is trying to listen for the wake word');
    expect(bar.textContent).not.toMatch(/is open/);
    expect(screen.getByRole('button', { name: /^Stop/ })).toBeTruthy();
  });

  it('closes this page’s own microphone here, and does not list it twice', async () => {
    apiGet.mockResolvedValue(held(`hud:${micClientId()}`));
    const stop = vi.fn();
    render(<MicrophoneBar lang="en" state="off" own={{ open: false, waiting: true, stop }} />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getAllByRole('button')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Stop: This page is listening for the wake word' }));
    expect(stop).toHaveBeenCalledOnce();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it('finds another page and a phone by itself; only the phone can close its own', async () => {
    vi.useFakeTimers();
    apiGet.mockResolvedValue(held());
    render(<MicrophoneBar lang="en" state="off" own={closed} />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByRole('region')).toBeNull();
    apiGet.mockResolvedValue(held('hud:other', 'mobile:a1'));
    await act(async () => { await vi.advanceTimersByTimeAsync(LOOK_MS); });
    expect(screen.getByText(/Somebody talks to Nerva on a phone/)).toBeTruthy();
    expect(screen.getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual(['Stop: Another Nerva page has its microphone open']);
  });
});
