import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { InputBar } from '../cockpit';
import { V2 } from '../data';
import { savedChatWire } from '../api/chat-wire';
import { openComposerMenu } from '../home/talk/test-support';

afterEach(() => { cleanup(); localStorage.clear(); });

const composer = (reconnectChat: boolean, lang = 'en') => render(<InputBar t={V2.I18N[lang]} lang={lang} selectedTurn
  reconnectChat={reconnectChat} onReconnectChatChange={vi.fn()} onSubmit={vi.fn()} />);

it('offers the two-way connection, off until chosen and remembered in this browser', () => {
  composer(true);
  const menu = openComposerMenu('options');
  const choice = screen.getByRole('button', { name: 'Use a two-way connection' });
  expect(choice.getAttribute('aria-pressed')).toBe('false');
  expect(menu.textContent).toMatch(/Chat uses the ordinary connection/);
  expect(savedChatWire()).toBe(false);
  fireEvent.click(choice);
  expect(choice.getAttribute('aria-pressed')).toBe('true');
  expect(savedChatWire()).toBe(true);
  cleanup();
  composer(true, 'ro');
  openComposerMenu('options');
  expect(screen.getByRole('button', { name: 'Folosește o conexiune în două sensuri' }).getAttribute('aria-pressed')).toBe('true');
});

it('does not offer it while replies end with their connection', () => {
  composer(false);
  openComposerMenu('options');
  expect(screen.queryByRole('button', { name: 'Use a two-way connection' })).toBeNull();
});
