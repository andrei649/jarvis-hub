import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ChatBackground } from '../chat-background';

/* H241: the Background work window of a chat lists that conversation's programs and stops one of them. */

const current = { session_id: 'current', session_instance: 'one', title: 'Current chat', task: null, notice: null };
const agents = [{ id: 'jarvis', name: 'Jarvis', rosterSource: 'api' }];
const program = { id: 'proc_aa11', status: 'running', why: '', command: 'npm run dev', cwd: '/work', agent: 'jarvis', exit_code: null,
  started_at: 1700000000, ends_at: 1700003600, ended_at: null, minutes: 60, ready_port: null, ready_at: null };

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function hub(stop: () => Response) {
  const asked: string[] = [];
  let programs: unknown[] = [program];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    if (!String(path).includes('/api/processes')) return Response.json({ items: [], more: false, current, scheduler_running: true });
    asked.push(`${init?.method ?? 'GET'} ${path}`);
    if (init?.method !== 'POST') return Response.json({ processes: programs });
    const answer = stop();
    if (answer.ok) programs = [{ ...program, status: 'stopped', why: 'owner', ended_at: 1700000010 }];
    return answer;
  }));
  return asked;
}

const open = async (lang = 'en') => {
  render(<ChatBackground lang={lang} sessionId="current" instance="one" agents={agents} turnActive={false} />);
  fireEvent.click(await screen.findByRole('button', { name: lang === 'ro' ? /^Activitate în fundal/ : /^Background work/ }));
  return screen.findByRole('region', { name: lang === 'ro' ? 'Programele acestei conversații' : 'Programs of this conversation' });
};

it('asks for this conversation alone and stops one program in its name', async () => {
  const asked = hub(() => Response.json({ ok: true }));
  const list = await open();
  await within(list).findByText('npm run dev');
  fireEvent.click(within(list).getByRole('button', { name: 'Stop proc_aa11' }));
  await within(list).findByText('Stopped, with everything it started: proc_aa11');
  await within(list).findByText(/you stopped it/);
  expect(within(list).queryByRole('button', { name: 'Stop proc_aa11' })).toBeNull();
  expect(asked).toEqual(['GET /api/processes?limit=20&session_id=current',
    'POST /api/processes/proc_aa11/stop?session_id=current', 'GET /api/processes?limit=20&session_id=current']);
});

it('says why a stop was refused and keeps the button', async () => {
  hub(() => Response.json({ ok: false, reason: 'process_unknown', detail: 'This conversation has no background program with that id.' }, { status: 404 }));
  const list = await open('ro');
  fireEvent.click(await within(list).findByRole('button', { name: 'Oprește proc_aa11' }));
  await waitFor(() => expect(within(list).getByRole('alert').textContent).toBe('Programul acela nu mai este al acestei conversații.'));
  expect(within(list).getByRole('button', { name: 'Oprește proc_aa11' })).toBeTruthy();
});

it('does not say that a program on a machine that does not answer has stopped', async () => {
  const far = { ...program, elsewhere: true, target: 'far', unreachable: { since: 1700000100, code: 'ssh_error', why: 'x', stopping: 'you stopped it' } };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => (!String(path).includes('/api/processes')
    ? Response.json({ items: [], more: false, current, scheduler_running: true })
    : Response.json(init?.method === 'POST' ? { ok: true, ...far } : { processes: [program] }))));
  const list = await open();
  fireEvent.click(await within(list).findByRole('button', { name: 'Stop proc_aa11' }));
  expect((await within(list).findByRole('alert')).textContent).toMatch(/^proc_aa11: Not known since .*the machine does not answer.*It is ended as soon as far answers\.$/);
  expect(within(list).queryByText(/Stopped, with everything it started/)).toBeNull();
});
