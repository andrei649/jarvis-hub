// @ts-nocheck
/* SW-02: Long-Term Memory shows each fact `nerva import` queued with the file it came from,
   says how many more wait, and never reports an approval that saved nothing as saved. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { CORE_PATH, LongTermMemoryPanel, PROPOSALS_PATH, STATUS_PATH, decidePath, importsWaiting } from '../panels/long-term-memory';

const FILE = '/home/someone/.hermes/memories/MEMORY.md';
const fact = {
  id: 'mp-7', origin: 'memory_import', session_id: '', reason: 'imported_memory', tainted: true, status: 'pending', ts: 1,
  card: 'c7', imported: [{ source: 'hermes', file: FILE }],
  operations: [{ target: 'memory', text: 'Favourite editor: Vim' }],
};
let imports;
let answer;
let sent;

const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data, text: async () => JSON.stringify(data) });

beforeEach(() => {
  cleanup();
  localStorage.setItem('hud.admin_token', 'adm');
  imports = { waiting: 4 };
  sent = [];
  answer = { ok: true, applied: true, status: 'applied', written: 1,
    proposal: { ...fact, status: 'applied', operations: [{ ...fact.operations[0], outcome: 'added' }] } };
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith(decidePath('mp-7'))) { sent.push(JSON.parse(init.body)); return reply(answer); }
    if (u.endsWith(PROPOSALS_PATH)) return reply({ available: true, write_approval: false, pending: [fact], decided: [], imports });
    if (u.endsWith(CORE_PATH)) return reply({ enabled: true, memory: [], user: [], undoable: [] });
    if (u.endsWith(STATUS_PATH)) return reply({ available: true, enabled: true, switch: true, stores: {} });
    return reply({}, 404);
  });
});

describe('LongTermMemoryPanel: imported facts', () => {
  it('shows the fact, the file it came from and how many more wait, and sends the decision', async () => {
    render(<LongTermMemoryPanel />);
    await waitFor(() => expect(screen.getByText('Favourite editor: Vim')).toBeTruthy());
    expect(screen.getByText(`from hermes: ${FILE}`)).toBeTruthy();
    expect(screen.getByText(/another assistant kept it: read it as a claim/)).toBeTruthy();
    expect(screen.queryByText(/from a conversation that read untrusted content/)).toBeNull();
    expect(screen.getByLabelText('imported facts').textContent).toBe('4 more imported facts wait: listed as you decide these');
    fireEvent.click(screen.getByLabelText('reject mp-7'));
    await waitFor(() => expect(sent).toEqual([{ approved: false }]));
  });

  it('says that an approval saved nothing and the fact still waits', async () => {
    answer = { ok: false, applied: false, status: 'failed', written: 0,
      proposal: { ...fact, status: 'failed', operations: [{ ...fact.operations[0], outcome: 'memory_off' }] } };
    render(<LongTermMemoryPanel />);
    await waitFor(() => expect(screen.getByLabelText('approve mp-7')).toBeTruthy());
    fireEvent.click(screen.getByLabelText('approve mp-7'));
    await waitFor(() => expect(screen.getByRole('status').textContent)
      .toBe('approved, nothing written · not written: memory is off · the fact still waits here'));
  });

  it('says when the import file cannot be read', () => {
    expect(importsWaiting({ error: 'unreadable' })).toContain('could not be read');
    expect(importsWaiting({ waiting: 1 })).toBe('1 more imported fact waits: listed as you decide these');
    expect(importsWaiting({ waiting: 0 })).toBe('');
    expect(importsWaiting(undefined)).toBe('');
  });
});
