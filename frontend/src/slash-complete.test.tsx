// @ts-nocheck
/* H243: a slash line completes in the message box and in the quickbar, from the hub's live catalog.
   The real client runs over a stub hub that answers as POST /api/commands/complete does. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { InputBar } from './cockpit';
import { V2 } from './data';
import { composerField } from './home/talk/test-support';
import { QuickbarPanel } from './panels/quickbar';
import { acceptWord } from './slash-complete';

const item = (value, description = '', kind = 'argument') => ({ value, description, kind, usage: '' });
const HUB = {
  '/voi': [item('/voice', 'spoken replies in this chat', 'command')],
  '/voice ': [item('off'), item('voice'), item('always')],
  '/voice al': [item('always')],
  '/s': [item('/sessions', '', 'command'), item('/status', '', 'command')],
};
let asked, sent, answer;

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  asked = []; sent = vi.fn();
  answer = async (body) => Response.json({ ok: true, items: HUB[body.line] ?? [] });
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (String(url).endsWith('/api/commands/complete')) { const body = JSON.parse(init.body); asked.push({ ...body, owner: init.headers['X-Admin-Token'] }); return answer(body); }
    return Response.json({});
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const composer = (props = {}) => render(<InputBar t={V2.I18N.en} lang="en" agent="jarvis"
  agents={[{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api', chat_routing: 'orchestrated', enabled: true }]} selectedTurn sessionId="s"
  recipientStatus="ready" onSubmit={sent} variant="home" {...props} />);
const type = (field, value) => fireEvent.change(field, { target: { value } });
const rows = () => screen.queryAllByRole('option').map((row) => row.textContent.replace('  ⇥', ''));

describe.each([
  ['the message box', () => { composer(); return composerField(); }],
  ['the quickbar', () => { render(<QuickbarPanel />); return screen.getByLabelText('quickbar line'); }],
])('in %s', (_name, open) => {
  it('takes the name and then the argument with Tab, and sends nothing', async () => {
    localStorage.setItem('hud.admin_token', 'owner-token');
    const field = open();
    type(field, '/voi');
    await waitFor(() => expect(rows()).toEqual(['/voicespoken replies in this chat']));
    expect(field.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option').id);
    fireEvent.keyDown(field, { key: 'Tab' });
    expect(field.value).toBe('/voice ');
    await waitFor(() => expect(rows()).toEqual(['off', 'voice', 'always']));
    type(field, '/voice al');
    await waitFor(() => expect(rows()).toEqual(['always']));
    fireEvent.keyDown(field, { key: 'Tab' });
    expect(field.value).toBe('/voice always ');
    expect(sent).not.toHaveBeenCalled();
    expect(asked.map((ask) => ask.owner)).toEqual(asked.map(() => 'owner-token'));
    expect(fetch.mock.calls.filter(([url]) => /\/(chat|resolve)/.test(String(url)))).toEqual([]);
  });

  it('marks another row with the arrow keys and takes it with Enter', async () => {
    const field = open();
    type(field, '/s');
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.keyDown(field, { key: 'ArrowDown' });
    expect(screen.getAllByRole('option').map((row) => row.getAttribute('aria-selected'))).toEqual(['false', 'true']);
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(field.value).toBe('/status ');
    expect(sent).not.toHaveBeenCalled();
  });

  it('closes on Esc, and Tab then leaves the box', async () => {
    const field = open();
    type(field, '/s');
    await waitFor(() => expect(rows()).toHaveLength(2));
    const page = vi.fn(); document.body.addEventListener('keydown', page);
    fireEvent.keyDown(field, { key: 'Escape' });
    document.body.removeEventListener('keydown', page);
    expect(page).not.toHaveBeenCalled();                     // Esc was for the list, not for the reply being written
    expect(rows()).toEqual([]);
    expect(fireEvent.keyDown(field, { key: 'Tab' })).toBe(true);     // not prevented: the focus moves on
    expect(field.value).toBe('/s');
  });

  it('asks nothing for words that are no command', async () => {
    const field = open();
    type(field, 'what is /voi');
    type(field, '/voice always\nand more');
    type(field, `/goal ${'a'.repeat(400)}`);
    await act(async () => { await new Promise((done) => setTimeout(done, 200)); });
    expect(asked).toEqual([]);
  });
});

describe('the message box', () => {
  it('sends what is typed on Enter when no row was chosen', async () => {
    composer();
    type(composerField(), '/s');
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.keyDown(composerField(), { key: 'Enter' });
    expect(sent.mock.calls[0][0]).toBe('/s');
  });

  it('never shows an answer for a line that is no longer there, and stays usable without one', async () => {
    let late;
    answer = (body) => (body.line === '/s' ? new Promise((done) => { late = () => done(Response.json({ ok: true, items: HUB['/s'] })); })
      : Promise.resolve(new Response('{}', { status: 503 })));
    composer();
    type(composerField(), '/s');
    await waitFor(() => expect(late).toBeTruthy());
    type(composerField(), '/st');
    late();
    await waitFor(() => expect(asked).toHaveLength(2));
    await act(async () => { await new Promise((done) => setTimeout(done, 20)); });
    expect(rows()).toEqual([]);
    fireEvent.keyDown(composerField(), { key: 'Enter' });
    expect(sent.mock.calls[0][0]).toBe('/st');
  });

  it('asks for the agent the message goes to, and not in the demo', async () => {
    composer();
    type(composerField(), '/voi');
    await waitFor(() => expect(asked).toEqual([{ line: '/voi', agent: 'jarvis', owner: undefined }]));
    cleanup();
    composer({ demo: true, selectedTurn: false });
    type(composerField(), '/voi');
    await act(async () => { await new Promise((done) => setTimeout(done, 200)); });
    expect(asked).toHaveLength(1);
  });
});

it('replaces only the word being typed', () => {
  expect(acceptWord('/tidy sort the draw', 'drawer')).toBe('/tidy sort the drawer ');
  expect(acceptWord('/voice ', 'off')).toBe('/voice off ');
});
