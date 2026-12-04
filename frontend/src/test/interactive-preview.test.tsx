import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { InteractivePreview, parseInteractivePreview } from '../workshop-studio/InteractivePreview';

const source = JSON.stringify({ nerva_preview: 1, title: 'Local demo',
  requests: ['network', 'local_files', 'secrets', 'navigation'],
  counters: [{ id: 'clicks', label: 'Clicks', initial: 0 }],
  sections: [{ id: 'details', text: 'A hidden note', visible: false }],
  buttons: [
    { label: 'Count', action: { kind: 'increment', target: 'clicks', amount: 1 } },
    { label: 'Details', action: { kind: 'toggle', target: 'details' } },
  ],
});

it('runs only declared local state, shows denied access, resets and closes', () => {
  const fetchSpy = vi.spyOn(globalThis, 'fetch');
  render(<InteractivePreview source={source} lang="en" />);
  fireEvent.click(screen.getByRole('button', { name: 'Open preview' }));
  expect(screen.getByText(/network.*denied/)).toBeTruthy();
  expect(screen.getByText(/local_files.*denied/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Count' }));
  expect(screen.getByText('Clicks: 1')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Details' }));
  expect(screen.getByText('A hidden note')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Reset preview' }));
  expect(screen.getByText('Clicks: 0')).toBeTruthy();
  expect(screen.queryByText('A hidden note')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
  expect(screen.queryByText('Count')).toBeNull();
  expect(fetchSpy).not.toHaveBeenCalled();
  fetchSpy.mockRestore();
});

it('rejects executable markup, invalid targets and oversized input without running it', () => {
  expect(parseInteractivePreview('<script>alert(1)</script>').ok).toBe(false);
  expect(parseInteractivePreview('x'.repeat(8193)).ok).toBe(false);
  expect(parseInteractivePreview(JSON.stringify({ nerva_preview: 1, title: 'Bad',
    counters: [], sections: [], buttons: [{ label: 'Oops', action: { kind: 'increment', target: 'absent', amount: 1 } }],
  })).ok).toBe(false);
  render(<InteractivePreview source={'<script>alert(1)</script>'} lang="ro" />);
  expect(screen.getByRole('alert').textContent).toContain('Formatul');
  expect(screen.queryByRole('button', { name: 'Deschide previzualizarea' })).toBeNull();
});
it('renames the chosen rendered control without running it or changing its sibling', async () => {
  const initial = JSON.parse(source);
  initial.buttons[1].label = 'Count';
  const save = vi.fn().mockResolvedValue(true);
  render(<InteractivePreview source={JSON.stringify(initial)} lang="en" onSave={save} />);
  fireEvent.click(screen.getByRole('button', { name: 'Open preview' }));
  fireEvent.click(screen.getByRole('button', { name: 'Rename a button' }));
  fireEvent.click(screen.getByRole('button', { name: 'Count · details' }));
  expect(screen.queryByText('A hidden note')).toBeNull();
  const field = screen.getByRole('textbox', { name: 'Button label' });
  expect(screen.getByRole('button', { name: 'Save label' })).toHaveProperty('disabled', true);
  fireEvent.change(field, { target: { value: 'Show details' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save label' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const result = JSON.parse(save.mock.calls[0][0]);
  expect(result).toEqual({ ...initial, buttons: [initial.buttons[0], { ...initial.buttons[1], label: 'Show details' }] });
});

it('cancels a label edit locally and keeps an unsuccessful save editable', async () => {
  const save = vi.fn().mockResolvedValue(false);
  render(<InteractivePreview source={source} lang="ro" onSave={save} />);
  fireEvent.click(screen.getByRole('button', { name: 'Deschide previzualizarea' }));
  fireEvent.click(screen.getByRole('button', { name: 'Redenumește un buton' }));
  fireEvent.click(screen.getByRole('button', { name: 'Details · details' }));
  const field = screen.getByRole('textbox', { name: 'Eticheta butonului' });
  fireEvent.change(field, { target: { value: '   ' } });
  expect(screen.getByRole('button', { name: 'Salvează eticheta' })).toHaveProperty('disabled', true);
  fireEvent.change(field, { target: { value: 'Arată detalii' } });
  fireEvent.click(screen.getByRole('button', { name: 'Salvează eticheta' }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(screen.getByDisplayValue('Arată detalii')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Anulează' }));
  fireEvent.click(screen.getByRole('button', { name: 'Details' }));
  expect(screen.getByText('A hidden note')).toBeTruthy();
  expect(save).toHaveBeenCalledTimes(1);
});
