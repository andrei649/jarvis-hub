import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { BrowserBrokerPanel } from '../panels/browser-broker';

beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner-f58');
  localStorage.setItem('hud.user_token', 'owner-f58');
  document.documentElement.lang = 'en';
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.lang = 'en';
  vi.unstubAllGlobals();
});

describe('F58 BrowserBrokerPanel takeover lease & password-blind vault fill', () => {
  it('toggles human takeover banner, submits handback note, and dispatches password-blind vault fill', async () => {
    let takeoverActive = false;
    let handbackNote = '';
    const calls: { method: string; url: string; body: any }[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({ method, url, body });

        if (method === 'GET' && url.endsWith('/api/browser/broker')) {
          return new Response(
            JSON.stringify({
              ok: true,
              principal_id: 'owner',
              sessions: [
                {
                  session_id: 'bctl_0123456789abcdef',
                  principal_id: 'owner',
                  label: 'remote-chromium',
                  capabilities: ['navigate', 'snapshot', 'type'],
                  allow_private_urls: false,
                  transport: 'queue',
                  live: true,
                  expires_at: 1999999999,
                  current_url: 'https://portal.example.com/login',
                  takeover_active: takeoverActive,
                  handback_note: handbackNote,
                },
              ],
              artifacts: [],
              recent_commands: [],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (method === 'POST' && url.endsWith('/takeover')) {
          takeoverActive = true;
          return new Response(
            JSON.stringify({
              ok: true,
              session: { session_id: 'bctl_0123456789abcdef', takeover_active: true },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (method === 'POST' && url.endsWith('/handback')) {
          takeoverActive = false;
          handbackNote = body?.note || '';
          return new Response(
            JSON.stringify({
              ok: true,
              session: {
                session_id: 'bctl_0123456789abcdef',
                takeover_active: false,
                handback_note: handbackNote,
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (method === 'POST' && url.endsWith('/vault-fill')) {
          return new Response(
            JSON.stringify({
              ok: true,
              command_id: 'bcmd_vault1',
              filled: true,
              redacted: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );

    render(<BrowserBrokerPanel />);
    const takeBtn = await screen.findByRole('button', { name: 'Take over browser' });
    fireEvent.click(takeBtn);

    expect(await screen.findAllByText(/Human takeover active/)).toBeTruthy();

    fireEvent.change(screen.getByRole('textbox', { name: 'Handback note (optional)' }), {
      target: { value: '2FA completed by owner' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Hand back to Nerva' }));
    expect(await screen.findByText('2FA completed by owner')).toBeTruthy();

    fireEvent.change(screen.getByRole('textbox', { name: 'Vault secret key' }), {
      target: { value: 'portal_pw' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: 'Expected HTTPS origin' }), {
      target: { value: 'https://portal.example.com' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Fill from vault' }));

    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.method === 'POST' &&
            c.url.endsWith('/api/browser/broker/sessions/bctl_0123456789abcdef/vault-fill') &&
            c.body.vault_key === 'portal_pw',
        ),
      ).toBe(true),
    );
    expect(await screen.findByText(/0 secret bytes exposed/)).toBeTruthy();
  });

  it('localizes BrowserBrokerPanel takeover and blind vault controls in Romanian', async () => {
    document.documentElement.lang = 'ro';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: true,
            principal_id: 'owner',
            sessions: [
              {
                session_id: 'bctl_ro12345678',
                principal_id: 'owner',
                label: 'chromium-ro',
                capabilities: ['navigate', 'type'],
                allow_private_urls: false,
                transport: 'queue',
                live: true,
                expires_at: 1999999999,
                takeover_active: false,
              },
            ],
            artifacts: [],
            recent_commands: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      ),
    );

    render(<BrowserBrokerPanel />);
    expect(await screen.findByRole('button', { name: 'Preia browserul' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Completează din seif' })).toBeTruthy();
  });
});
