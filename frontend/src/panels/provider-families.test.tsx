// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { FAMILIES_PATH, ProviderFamilies } from './provider-families';

const provider = (over) => ({ name: 'sqlite', source: 'nerva', place: 'a file in this profile', ready: true, reason: '', in_use: true, ...over });
const FAMILIES = [
  { family: 'memory', chosen: 'sqlite', problem: '', change: 'nerva memory move', providers: [
    provider(), provider({ name: 'qdrant', in_use: false, ready: false, reason: 'You have not agreed to that address.' })] },
  { family: 'web', chosen: 'nowhere', problem: "There is no search backend called 'nowhere', so nothing is searched.", change: 'Connect, Integrations',
    providers: [provider({ name: 'finder', source: 'yours', in_use: false, place: 'http://127.0.0.1:8030/search' })] },
];

function hub(status = 200) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    calls.push(`${init.method || 'GET'} ${url}`);
    return { ok: status < 400, status, json: async () => (status < 400 ? { families: FAMILIES } : { detail: 'no' }) };
  });
  return calls;
}

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Who does what', () => {
  it('asks the hub nothing until it is opened, then shows who is in use and what keeps the others from it', async () => {
    const calls = hub();
    render(<ProviderFamilies />);
    expect(calls).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'show who does what' }));
    const memory = await screen.findByRole('region', { name: 'Search memory' });
    expect(within(within(memory).getByRole('listitem', { name: 'sqlite' })).getByText('in use')).toBeTruthy();
    const qdrant = within(memory).getByRole('listitem', { name: 'qdrant' });
    expect(within(qdrant).getByText('not ready')).toBeTruthy();
    expect(within(qdrant).getByText('You have not agreed to that address.')).toBeTruthy();
    expect(within(memory).getByText('Change it: nerva memory move')).toBeTruthy();
    expect(calls).toEqual([`GET ${FAMILIES_PATH}`]);
  });

  it('says that a chosen name does not exist, and marks a program of your own', async () => {
    hub();
    render(<ProviderFamilies />);
    fireEvent.click(screen.getByRole('button', { name: 'show who does what' }));
    const web = await screen.findByRole('region', { name: 'Web search' });
    expect(within(web).getByRole('note').textContent).toContain('nothing is searched');
    expect(within(web).getByText('yours')).toBeTruthy();
    expect(within(web).queryByText('in use')).toBeNull();
  });

  it('says so when the list cannot be loaded', async () => {
    hub(503);
    render(<ProviderFamilies />);
    fireEvent.click(screen.getByRole('button', { name: 'show who does what' }));
    expect((await screen.findByRole('alert')).textContent).toContain('could not be loaded');
  });
});
