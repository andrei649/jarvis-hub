import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { InputBar } from '../cockpit';
import { openComposerMenu } from '../home/talk/test-support';

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ jobs: [], blueprints: [], scheduler: { alive: true } })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it.each([['en', 'Scheduled jobs', 'chat'], ['ro', 'Sarcini programate', 'chat'], ['en', 'Scheduled jobs', 'floating']] as const)
  ('opens scheduled jobs in %s/%s/%s without losing the draft', async (lang, label, variant) => {
  const send = vi.fn();
  render(<InputBar selectedTurn agent="jarvis" variant={variant} lang={lang} onSubmit={send} />);
  const draft = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(draft, { target: { value: 'Keep this draft' } });
  openComposerMenu('options');
  const trigger = screen.getByRole('button', { name: label });
  expect(trigger.getAttribute('aria-haspopup')).toBe('dialog');
  fireEvent.click(trigger);
  const dialog = await screen.findByRole('dialog', { name: label });
  expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: lang === 'ro' ? 'Închide' : 'Close' }));
  const customJob = await within(dialog).findByRole('button', { name: 'custom job' });
  expect(draft.value).toBe('Keep this draft');
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(customJob);
  const child = await screen.findByRole('dialog', { name: 'Create scheduled job' });
  fireEvent.keyDown(child, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Create scheduled job' })).toBeNull());
  expect(screen.getByRole('dialog', { name: label })).toBeTruthy();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog', { name: label })).toBeNull());
  expect(draft.value).toBe('Keep this draft');
  expect(document.activeElement).toBe(screen.getByRole('button', { name: lang === 'ro' ? 'Opțiuni' : 'Options' }));
  expect(send).not.toHaveBeenCalled();
});

it('omits scheduled jobs from demo Chat', () => {
  render(<InputBar selectedTurn demo agent="jarvis" variant="chat" />);
  openComposerMenu('options');
  expect(screen.queryByRole('button', { name: 'Scheduled jobs' })).toBeNull();
});
