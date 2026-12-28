// @ts-nocheck
/* H209 — one registry for every HUD shortcut; a panel (mod+/) lists, searches and rebinds
   them; no chord can reach an approval or a decision. A page load picks its registry from the
   frame; since the cutover that is the Ledger's (PHASE_B_PLAN.md §3.6): the nine areas on 1–9 in
   masthead order, 0 the conversation, the backtick the panels, a Glance. */
import { describe, it, expect, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, cleanup, fireEvent, within } from '@testing-library/react';
import {
  ACTIONS, CATEGORIES, FORBIDDEN_TARGET, STORAGE_KEY, bindings, chordFromEvent, chordOf, conflictsFor, defineActions,
  displayChord, firesInInputs, loadOverrides, matchAction, normalizeChord, readOverrides, rebind, resetBinding,
  saveOverrides, searchBindings,
} from '../shortcuts';
import { ShortcutsPanel } from '../shortcuts-panel';

beforeEach(() => { cleanup(); localStorage.clear(); });

const ev = (key, mods = {}) => ({ key, ...mods });

describe('the registry — H209', () => {
  it('holds every HUD shortcut with its default chord', () => {
    const defaults = Object.fromEntries(ACTIONS.map((a) => [a.id, a.chord]));
    expect(defaults).toEqual({
      'mode.cockpit': '1', 'mode.work': '2', 'mode.agents': '3', 'mode.memory': '4', 'mode.trust': '5',
      'mode.build': '6', 'mode.interop': '7', 'mode.observe': '8', 'mode.admin': '9', 'mode.chat': '0',
      'view.console': '`', 'view.ambient': 'a', 'view.cinema': 'm',
      'cinema.orb': 'o', 'cinema.mesh': 'n', 'cinema.brain': 'b',
      'composer.focus': '/', 'session.palette': 'mod+k', 'session.shortcuts': 'mod+/', 'session.screen': 'mod+shift+x', 'voice.talk': 'mod+shift+space',
      'terminal.toggle': 'mod+`', 'terminal.new': 'mod+~', 'terminal.previous': 'mod+shift+arrowup', 'terminal.next': 'mod+shift+arrowdown',
      'terminal.close': 'mod+shift+w',
    });
    expect(CATEGORIES).toEqual(['Navigation', 'View', 'Composer', 'Session']);
    for (const c of CATEGORIES) expect(ACTIONS.some((a) => a.category === c)).toBe(true);
    expect(ACTIONS.filter((a) => a.scope === 'cinema').map((a) => a.id)).toEqual(['cinema.orb', 'cinema.mesh', 'cinema.brain']);
    expect(STORAGE_KEY).toBe('hud.shortcuts');
  });

  it('refuses an action that targets an approval or a decision', () => {
    for (const bad of [
      { id: 'inbox.approve', category: 'Session', label: 'x', chord: 'y', scope: 'global' },
      { id: 'x.y', category: 'Session', label: 'Accept the card', chord: 'y', scope: 'global' },
      { id: 'decision.next', category: 'Session', label: 'x', chord: 'y', scope: 'global' },
      { id: 'x.reject', category: 'Session', label: 'x', chord: 'y', scope: 'global' },
      { id: 'x.z', category: 'Session', label: 'Deny it', chord: 'y', scope: 'global' },
      { id: 'x.w', category: 'Session', label: 'Give consent', chord: 'y', scope: 'global' },
      { id: 'x.v', category: 'Session', label: 'Decide now', chord: 'y', scope: 'global' },
    ]) expect(() => defineActions([bad])).toThrow(/approval or decision/);
    for (const a of ACTIONS) expect(FORBIDDEN_TARGET.test(`${a.id} ${a.category} ${a.label}`)).toBe(false);
  });

  it('refuses duplicates, unknown categories and a default that is not normal', () => {
    const ok = { id: 'x.one', category: 'View', label: 'One', chord: 'q', scope: 'global' };
    expect(defineActions([ok])).toEqual([ok]);
    expect(() => defineActions([ok, ok])).toThrow(/duplicate/);
    expect(() => defineActions([{ ...ok, category: 'Other' }])).toThrow(/category/);
    expect(() => defineActions([{ ...ok, chord: 'Ctrl+Q' }])).toThrow(/not normal/);
  });
});

describe('chords', () => {
  it('have one spelling', () => {
    expect(normalizeChord('Ctrl+K')).toBe('mod+k');
    expect(normalizeChord('shift+alt+cmd+P')).toBe('mod+alt+shift+p');
    expect(normalizeChord('meta+/')).toBe('mod+/');
    expect(normalizeChord('mod++')).toBe('mod++');
    expect(normalizeChord('space')).toBe('space');
    expect(normalizeChord('')).toBe('');
  });

  it('spell Space one way, so a recorded Space stays a key (F1)', () => {
    expect(chordFromEvent(ev(' '))).toBe('space');
    expect(chordFromEvent(ev(' ', { ctrlKey: true }))).toBe('mod+space');
    for (const raw of [' ', 'space', 'Space', 'space ']) expect(normalizeChord(raw)).toBe('space');
    expect(normalizeChord('mod+ ')).toBe('mod+space');
    for (const raw of [' ', 'mod+ ', 'space', 'mod++', '+']) expect(normalizeChord(normalizeChord(raw))).toBe(normalizeChord(raw));
    expect(displayChord('mod+space', false)).toBe('Ctrl+Space');
  });

  it('are read from key events', () => {
    expect(chordFromEvent(ev('k', { ctrlKey: true }))).toBe('mod+k');
    expect(chordFromEvent(ev('K', { metaKey: true, shiftKey: true }))).toBe('mod+shift+k');
    expect(chordFromEvent(ev('?', { shiftKey: true }))).toBe('?');           // the shift is in the symbol
    expect(chordFromEvent(ev('ArrowUp', { shiftKey: true, altKey: true }))).toBe('alt+shift+arrowup');
    expect(chordFromEvent(ev('1'))).toBe('1');
    for (const key of ['Shift', 'Control', 'Meta', 'Alt', 'Dead', 'Unidentified', '', undefined]) {
      expect(chordFromEvent(ev(key, { ctrlKey: true }))).toBeNull();
    }
  });

  it('are shown the platform way', () => {
    expect(displayChord('mod+k', true)).toBe('⌘K');
    expect(displayChord('mod+alt+shift+p', false)).toBe('Ctrl+Alt+Shift+P');
    expect(displayChord('space', false)).toBe('Space');
    expect(displayChord('arrowup', false)).toBe('arrowup');
    expect(displayChord('alt+x', true)).toBe('⌥X');
    expect(displayChord('shift+x', true)).toBe('⇧X');
  });

  it('show the + key on a Mac (F11)', () => {
    expect(displayChord('+', true)).toBe('+');
    expect(displayChord('mod++', true)).toBe('⌘+');
    expect(displayChord('mod++', false)).toBe('Ctrl++');
  });
});

describe('overrides', () => {
  it('keep only known actions and normal chords', () => {
    expect(readOverrides({ 'view.ambient': 'Ctrl+J', 'nope': 'x', 'view.cinema': 3, 'mode.chat': '', 'mode.trust': 'x'.repeat(41) }))
      .toEqual({ 'view.ambient': 'mod+j' });
    for (const raw of [null, 'x', [], 7]) expect(readOverrides(raw)).toEqual({});
  });

  it('drop a chord with no key, so a stored "mod+" cannot lock the panel out (F1)', () => {
    expect(readOverrides({ 'session.shortcuts': 'mod+', 'view.ambient': ' ', 'view.cinema': 'ctrl', 'mode.chat': 'shift+' }))
      .toEqual({ 'view.ambient': 'space' });
    expect(rebind({}, 'session.shortcuts', 'mod+')).toEqual({});
    expect(rebind({}, 'view.ambient', 'alt')).toEqual({});
  });

  it('give the palette, the panel and the screen question only a chord held with Ctrl/⌘ or Alt (F3)', () => {
    expect(rebind({}, 'session.palette', 'p')).toEqual({});
    expect(rebind({}, 'session.shortcuts', 'shift+/')).toEqual({});
    expect(rebind({}, 'session.screen', 'x')).toEqual({});
    expect(rebind({}, 'session.palette', 'Alt+P')).toEqual({ 'session.palette': 'alt+p' });
    expect(rebind({}, 'session.shortcuts', 'Ctrl+Space')).toEqual({ 'session.shortcuts': 'mod+space' });
    expect(readOverrides({ 'session.palette': 'p', 'session.shortcuts': 'mod+j', 'view.ambient': 'p' }))
      .toEqual({ 'session.shortcuts': 'mod+j', 'view.ambient': 'p' });
    const list = bindings({});
    expect(list.filter(firesInInputs).map((b) => b.id)).toEqual(['session.palette', 'session.shortcuts', 'session.screen',
      'terminal.toggle', 'terminal.new', 'terminal.previous', 'terminal.next', 'terminal.close']);
    expect(firesInInputs(bindings({ 'view.ambient': 'mod+j' }).find((b) => b.id === 'view.ambient'))).toBe(false);
    // A bare key handed straight to bindings() (never through readOverrides or rebind) still
    // does not answer inside a field.
    expect(firesInInputs(bindings({ 'session.palette': 'p' }).find((b) => b.id === 'session.palette'))).toBe(false);
  });

  it('name the chord an action answers now, for its hint', () => {
    expect(chordOf({}, 'view.ambient')).toBe('a');
    expect(chordOf({ 'view.ambient': 'y' }, 'view.ambient')).toBe('y');
    expect(chordOf({}, 'no.such.action')).toBe('');
  });

  it('persist per viewer and survive storage that is off or broken', () => {
    saveOverrides({ 'view.ambient': 'j' });
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY))).toEqual({ 'view.ambient': 'j' });
    expect(loadOverrides()).toEqual({ 'view.ambient': 'j' });
    saveOverrides({});
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
    localStorage.setItem(STORAGE_KEY, '{broken');
    expect(loadOverrides()).toEqual({});
    const throwing = { getItem: () => { throw new Error('off'); }, setItem: () => { throw new Error('off'); }, removeItem: () => { throw new Error('off'); } };
    expect(loadOverrides(throwing)).toEqual({});
    expect(() => saveOverrides({ 'view.ambient': 'j' }, throwing)).not.toThrow();
  });

  it('rebind, reset one, and a rebind back to the default is no override', () => {
    let o = rebind({}, 'view.ambient', 'Ctrl+J');
    expect(o).toEqual({ 'view.ambient': 'mod+j' });
    expect(rebind(o, 'view.ambient', 'a')).toEqual({});
    expect(rebind(o, 'no.such', 'x')).toBe(o);
    o = rebind(o, 'view.cinema', 'z');
    expect(resetBinding(o, 'view.ambient')).toEqual({ 'view.cinema': 'z' });
    const list = bindings(o);
    expect(list.find((b) => b.id === 'view.ambient')).toMatchObject({ current: 'mod+j', custom: true, chord: 'a' });
    expect(list.find((b) => b.id === 'mode.chat')).toMatchObject({ current: '0', custom: false });
  });
});

describe('dispatch', () => {
  it('matches the first action on a chord, in its scope only', () => {
    const list = bindings({});
    expect(matchAction(ev('2'), list, 'global').id).toBe('mode.work');
    expect(matchAction(ev('3'), list, 'global').id).toBe('mode.agents');
    expect(matchAction(ev('k', { metaKey: true }), list, 'global').id).toBe('session.palette');
    expect(matchAction(ev('/', { ctrlKey: true }), list, 'global').id).toBe('session.shortcuts');
    expect(matchAction(ev('o'), list, 'global')).toBeNull();
    expect(matchAction(ev('o'), list, 'cinema').id).toBe('cinema.orb');
    expect(matchAction(ev('3'), list, 'cinema')).toBeNull();
    expect(matchAction(ev('Shift'), list, 'global')).toBeNull();
    const moved = bindings({ 'mode.agents': 'x' });
    expect(matchAction(ev('3'), moved, 'global')).toBeNull();
    expect(matchAction(ev('x'), moved, 'global').id).toBe('mode.agents');
    const clash = bindings({ 'view.cinema': 'a' });
    expect(matchAction(ev('a'), clash, 'global').id).toBe('view.ambient');
    expect(conflictsFor('view.cinema', 'a', clash).map((b) => b.id)).toEqual(['view.ambient']);
    expect(conflictsFor('view.cinema', 'm', bindings({}))).toEqual([]);
  });

  it('answers Shift+letter with the bare letter unless shift+letter is bound (F9)', () => {
    const list = bindings({});
    expect(matchAction(ev('O', { shiftKey: true }), list, 'cinema').id).toBe('cinema.orb');
    expect(matchAction(ev('W', { shiftKey: true }), list, 'global')).toBeNull();
    expect(matchAction(ev('A', { shiftKey: true }), list, 'global').id).toBe('view.ambient');
    expect(matchAction(ev('K', { shiftKey: true, ctrlKey: true }), list, 'global')).toBeNull();
    expect(matchAction(ev('A', { shiftKey: true }), bindings({ 'view.cinema': 'shift+a' }), 'global').id).toBe('view.cinema');
  });

  it('searches by label, category, id and chord', () => {
    const list = bindings({});
    expect(searchBindings(list, '').length).toBe(ACTIONS.length);
    expect(searchBindings(list, 'palette').map((b) => b.id)).toEqual(['session.palette']);
    expect(searchBindings(list, 'COMPOSER').map((b) => b.id)).toEqual(['composer.focus']);
    expect(searchBindings(list, 'cinema.').map((b) => b.id)).toEqual(['cinema.orb', 'cinema.mesh', 'cinema.brain']);
    expect(searchBindings(list, 'ctrl+k').map((b) => b.id)).toEqual(['session.palette']);
    expect(searchBindings(list, '`').map((b) => b.id)).toEqual(['view.console', 'terminal.toggle']);
  });
});

describe('the Keyboard Shortcuts panel', () => {
  function setup(initial = {}) {
    let overrides = initial;
    const changes = [];
    let closed = 0;
    const view = render(<ShortcutsPanel overrides={overrides} onChange={(n) => { changes.push(n); overrides = n; view.rerender(<ShortcutsPanel overrides={n} onChange={(m) => { changes.push(m); }} onClose={() => { closed += 1; }} />); }} onClose={() => { closed += 1; }} />);
    return { view, changes, closed: () => closed };
  }

  it('lists every action by category', () => {
    setup();
    for (const c of CATEGORIES) expect(screen.getByRole('region', { name: c })).toBeTruthy();
    expect(screen.getAllByRole('button', { name: /^Rebind / }).length).toBe(ACTIONS.length);
    expect(screen.getByText(/Approvals and decisions have no shortcut/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reset all' }).disabled).toBe(true);
  });

  it('searches', () => {
    setup();
    fireEvent.change(screen.getByLabelText('Search shortcuts'), { target: { value: 'cinema' } });
    expect(screen.getAllByRole('button', { name: /^Rebind / }).length).toBe(4);
    expect(screen.queryByRole('region', { name: 'Session' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Search shortcuts'), { target: { value: 'zzz' } });
    expect(screen.getByText(/No shortcut matches/)).toBeTruthy();
  });

  it('records a new chord, ignoring lone modifiers, and Escape cancels', () => {
    const { changes, closed } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Rebind Glance' }));
    expect(screen.getByRole('button', { name: 'Rebind Glance' }).textContent).toBe('Press a key…');
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(changes).toEqual([]);
    expect(closed()).toBe(0);                                  // Escape cancelled the recording only
    fireEvent.click(screen.getByRole('button', { name: 'Rebind Glance' }));
    fireEvent.keyDown(window, { key: 'Control', ctrlKey: true });
    expect(changes).toEqual([]);
    fireEvent.keyDown(window, { key: 'j', ctrlKey: true });
    expect(changes).toEqual([{ 'view.ambient': 'mod+j' }]);
  });

  it('records Space and Ctrl+Space, and those keys then answer (F1)', () => {
    const first = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Rebind Glance' }));
    fireEvent.keyDown(window, { key: ' ' });
    expect(first.changes).toEqual([{ 'view.ambient': 'space' }]);
    expect(screen.getByRole('button', { name: 'Rebind Glance' }).textContent).toBe('Space');
    expect(matchAction(ev(' '), bindings(first.changes[0]), 'global').id).toBe('view.ambient');
    cleanup();
    const second = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Rebind Keyboard shortcuts' }));
    fireEvent.keyDown(window, { key: ' ', ctrlKey: true });
    expect(second.changes).toEqual([{ 'session.shortcuts': 'mod+space' }]);
    expect(screen.getByRole('button', { name: 'Rebind Keyboard shortcuts' }).textContent).toBe('Ctrl+Space');
    expect(matchAction(ev(' ', { ctrlKey: true }), bindings(second.changes[0]), 'global').id).toBe('session.shortcuts');
  });

  it('keeps listening when the palette is given a bare key (F3)', () => {
    const { changes } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Rebind Command palette' }));
    fireEvent.keyDown(window, { key: 'p' });
    expect(changes).toEqual([]);
    expect(screen.getByRole('button', { name: 'Rebind Command palette' }).textContent).toMatch(/Ctrl.*Alt/);
    fireEvent.keyDown(window, { key: 'p', ctrlKey: true });
    expect(changes).toEqual([{ 'session.palette': 'mod+p' }]);
  });

  it('names a clash, resets one binding and resets all', () => {
    const { changes } = setup({ 'view.cinema': 'a', 'mode.chat': 'q' });
    const row = document.querySelector('[data-action="view.cinema"]');
    expect(within(row).getByRole('note').textContent).toBe('Also bound to Glance');
    expect(within(document.querySelector('[data-action="mode.cockpit"]')).queryByRole('note')).toBeNull();
    expect(screen.getByRole('button', { name: 'Reset Go to Home' }).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Reset Cinema mode' }));
    expect(changes[0]).toEqual({ 'mode.chat': 'q' });
    fireEvent.click(screen.getByRole('button', { name: 'Reset all' }));
    expect(changes[1]).toEqual({});
  });

  it('closes on Escape and on the backdrop, not on a click inside', () => {
    const { closed } = setup();
    fireEvent.click(screen.getByRole('dialog'));
    expect(closed()).toBe(0);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(closed()).toBe(1);
    fireEvent.click(screen.getByRole('dialog').parentElement);
    expect(closed()).toBe(2);
  });

  it('keeps the Escape that closes it from the overlay beneath (F8)', () => {
    const beneath = [];
    const listen = (e) => beneath.push(e.key);
    window.addEventListener('keydown', listen);
    document.addEventListener('keydown', listen);
    try {
      const { closed } = setup();
      fireEvent.keyDown(document.body, { key: 'Escape' });
      expect(closed()).toBe(1);
      expect(beneath).toEqual([]);
    } finally {
      window.removeEventListener('keydown', listen);
      document.removeEventListener('keydown', listen);
    }
  });
});
