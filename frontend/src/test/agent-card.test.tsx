// @ts-nocheck
/* H244 — an agent's picture, folder and skill count in its Dossier: the picture is asked for only
   when the roster row names one, a chosen file goes to the admin route as a data address, and the
   hub's refusal is shown in its own words. fetch is mocked. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { AgentCard, AgentPicture } from '../agent-card';

const PNG = 'data:image/png;base64,iVBORw0KGgo=';
let calls;
let routes;

beforeEach(() => {
  cleanup();
  try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); } catch { /* ignore */ }
  calls = [];
  routes = {
    'GET /api/agents/friday/picture': [200, { agent: 'friday', picture: { digest: 'd1', data_url: PNG } }],
    'PUT /api/admin/agents/friday/picture': [200, { agent: 'friday', picture: 'd2' }],
    'DELETE /api/admin/agents/friday/picture': [200, { agent: 'friday', removed: true, picture: null }],
  };
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined, admin: (init.headers || {})['X-Admin-Token'] });
    const [status, body] = routes[`${method} ${path}`] || [404, { error: 'no route' }];
    return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) };
  });
});

const show = (digest) => <AgentPicture id="friday" digest={digest} size={46}><b>glyph</b></AgentPicture>;

describe('AgentPicture', () => {
  it('asks for nothing without a picture, and once for each picture there is', async () => {
    const view = render(show(null));
    expect(screen.getByText('glyph')).toBeTruthy();
    expect(calls).toHaveLength(0);
    view.rerender(show('d1'));
    await waitFor(() => expect(document.querySelector('img')?.getAttribute('src')).toBe(PNG));
    view.rerender(show('d1'));
    expect(calls).toHaveLength(1);
    view.rerender(show(null));
    await screen.findByText('glyph');
  });

  it.each([['an address', 'https://example.com/x.png'], ['another type', 'data:image/svg+xml;base64,PHN2Zz4='], ['nothing', null]])(
    'keeps the glyph when the answer holds %s', async (_what, data_url) => {
      routes['GET /api/agents/friday/picture'] = [200, { agent: 'friday', picture: data_url && { digest: 'd1', data_url } }];
      render(show('d1'));
      await waitFor(() => expect(calls).toHaveLength(1));
      expect(screen.getByText('glyph')).toBeTruthy();
      expect(document.querySelector('img')).toBeNull();
    });
});

describe('AgentCard', () => {
  const agent = { id: 'friday', path: '/home/me/nerva/agents/friday', skill_count: 3, picture: null };
  const choose = (file) => fireEvent.change(screen.getByLabelText('Picture file'), { target: { files: [file] } });

  it('shows the folder and the skills, and sends a chosen picture', async () => {
    const onPicture = vi.fn();
    render(<AgentCard agent={agent} onPicture={onPicture} />);
    expect(screen.getByText('3 skills')).toBeTruthy();
    expect(screen.getByText('/home/me/nerva/agents/friday')).toBeTruthy();
    expect(screen.queryByText('Remove picture')).toBeNull();
    choose(new File([new Uint8Array([1, 2, 3])], 'me.png', { type: 'image/png' }));
    await screen.findByText('picture saved');
    expect(calls).toEqual([{ method: 'PUT', path: '/api/admin/agents/friday/picture', body: { data_url: 'data:image/png;base64,AQID' }, admin: 'adm' }]);
    expect(onPicture).toHaveBeenCalledWith('d2');
  });

  it("says the hub's reason, refuses a large file by itself, and removes a picture", async () => {
    const onPicture = vi.fn();
    routes['PUT /api/admin/agents/friday/picture'] = [422, { detail: 'that file is not a PNG, JPEG or WebP picture' }];
    render(<AgentCard agent={{ ...agent, picture: 'd1' }} onPicture={onPicture} />);
    choose(new File([new Uint8Array([1])], 'note.png', { type: 'image/png' }));
    await screen.findByText('not changed: that file is not a PNG, JPEG or WebP picture');
    const large = new File([new Uint8Array(1)], 'big.png', { type: 'image/png' });
    Object.defineProperty(large, 'size', { value: 5 * 1024 * 1024 });
    choose(large);
    await screen.findByText('not changed: choose a picture under 4 MB');
    expect(calls).toHaveLength(1);
    expect(onPicture).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Remove picture'));
    await screen.findByText('picture removed');
    expect(onPicture).toHaveBeenCalledWith(null);
  });
});
