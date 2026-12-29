// @ts-nocheck
/* H525: each voice that can sound like a person is listed with what it is and why it is not spoken, a consent is
   asked for by the digest that was shown, and a revoke ends it. What the page says is what the hub answered. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('../api/client', async (real) => ({ ...(await real()), apiGet: (...a) => apiGet(...a), apiPost: (...a) => apiPost(...a) }));
import { VoiceConsent } from './voice-consent';
import { VoiceCommandCard, voiceLine } from './voice-commands';

const KEY = 'a'.repeat(64);
const stock = { voice: 'en-GB-RyanNeural', selector: 'en-GB-RyanNeural', capability: 'stock', why: 'a voice Microsoft Edge publishes', source: '', key: null, allowed: true, waiting_task: null };
const mine = { voice: 'provider:mine', selector: 'provider:mine', capability: 'unclassified', why: 'nobody has said', source: 'the approved program /opt/say.sh', key: KEY, allowed: false, waiting_task: null };
const state = (over = {}) => ({ ok: true, switch: true, voices: [stock, mine], history: [], ...over });

beforeEach(() => { apiGet.mockReset(); apiPost.mockReset(); });

describe('consent for each voice', () => {
  it('asks for the voice that was shown and says it is not spoken yet', async () => {
    apiGet.mockResolvedValue(state());
    apiPost.mockResolvedValue({ ok: true, task_id: 31 });
    render(<VoiceConsent />);
    await screen.findByText('not spoken');
    screen.getByText('no consent needed');
    expect(screen.getAllByRole('button', { name: /^Ask for consent/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Ask for consent to provider:mine' }));
    await screen.findByText('Card #31 waits in the Decision Inbox. provider:mine is not spoken until you approve it.');
    expect(apiPost).toHaveBeenCalledWith('/api/permissions/voices', { voice: 'provider:mine', key: KEY }, { admin: true });
  });

  it('shows the hub\'s own reason when it files no card, and offers none while the switch is off', async () => {
    apiGet.mockResolvedValue(state());
    apiPost.mockRejectedValue({ status: 409, body: { message: 'That voice changed since this page showed it.' } });
    const { unmount } = render(<VoiceConsent />);
    fireEvent.click(await screen.findByRole('button', { name: 'Ask for consent to provider:mine' }));
    await screen.findByText('No card was filed: That voice changed since this page showed it.');
    unmount();
    apiGet.mockResolvedValue(state({ switch: false }));
    render(<VoiceConsent />);
    await screen.findByText(/The switch above is off/);
    expect(screen.queryByRole('button', { name: /^Ask for consent/ })).toBeNull();
  });

  it('revokes one consent and keeps the ended ones in sight', async () => {
    const row = { voice: 'provider:mine', source: 'the approved program /opt/say.sh', granted_by: 'admin', granted_at: 1766620800 };
    apiGet.mockResolvedValue(state({ voices: [{ ...mine, allowed: true }], history: [
      { ...row, id: 'g2', status: 'active', ended_at: null }, { ...row, id: 'g1', status: 'revoked', ended_at: 1766624400, ended_by: 'hud' }] }));
    apiPost.mockResolvedValue({ ok: true });
    render(<VoiceConsent />);
    await screen.findByText('consented');
    screen.getByText(/ended by hud/);
    fireEvent.click(screen.getByRole('button', { name: 'Revoke the consent to provider:mine' }));
    await screen.findByText('Revoked. provider:mine is not spoken any more.');
    expect(apiPost.mock.calls[0][0]).toBe('/api/permissions/g2/revoke');
  });

  it('looks up a voice the hub does not list', async () => {
    apiGet.mockResolvedValue(state());
    render(<VoiceConsent />);
    fireEvent.change(await screen.findByLabelText('another voice'), { target: { value: ' elevenlabs:abc ' } });
    fireEvent.click(screen.getByRole('button', { name: 'look up' }));
    await waitFor(() => expect(apiGet.mock.calls.at(-1)[0]).toBe('/api/permissions/voices?voice=elevenlabs%3Aabc'));
  });
});

describe('the card of a TTS command', () => {
  it('says what its voice is and that it still needs a consent', () => {
    const voice = { capability: 'cloning', why: 'it names xtts, an engine that copies voices', needs_consent: true };
    render(<VoiceCommandCard task={{ payload: { preview: { kind: 'tts', files: [], argv: ['/opt/xtts'], voice } } }} />);
    expect(within(screen.getByTestId('voice-command-card')).getByTestId('voice-command-voice').textContent)
      .toBe('speaks in a cloned or persona voice: it names xtts, an engine that copies voices. It needs your consent too: Console, Admin, Support Voice');
    expect(voiceLine({ capability: 'stock', why: 'you declared so', needs_consent: false })).toBe('speaks in a stock voice: you declared so');
    expect(voiceLine(undefined)).toBe('');
  });
});
