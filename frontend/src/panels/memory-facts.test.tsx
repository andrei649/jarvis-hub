/* H447 — the facts panel, over the real API client; only `fetch` is a double. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryFacts } from './memory-facts';

const REVIEW = 'a'.repeat(64);
const row = (id: number, object: string, more = {}) => ({ id, subject: 'Dana', predicate: 'lives_in', object, valid_from: 1, valid_to: null,
  ingested_at: 1, trust: 0.6, source: 'conversation', seen: 1, ...more });

type Reply = { status?: number; body: unknown };
let calls: { method: string; path: string; body: any }[];
let replies: Record<string, Reply>;

beforeEach(() => {
  calls = [];
  replies = {
    'GET /api/kg/facts/as-of': { body: { facts: [row(7, 'Oradea', { seen: 2 }), row(3, 'Iasi', { subject: 'Radu', trust: 0.2, source: 'capture:files' })], clipped: false } },
    'GET /api/kg/facts/proposals': { body: { proposals: [{ ...row(1, 'Sibiu'), reason: 'contradicts_confirmed', contradicts: [row(7, 'Oradea')] }], full: [] } },
    'GET /api/kg/facts/7/affected': { body: { ok: true, fact: row(7, 'Oradea'), restores: row(2, 'Cluj'), also: [row(1, 'Oradea')], review: REVIEW, relation_on_map: true, stays: 'Chats keep their text.' } },
  };
  global.fetch = vi.fn(async (url: any, init: any = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    const method = init.method || 'GET';
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined });
    const { status = 200, body } = replies[`${method} ${path}`] ?? { status: 404, body: { error: 'not found' } };
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
  }) as any;
});
const posts = () => calls.filter(call => call.method === 'POST');

describe('What Nerva holds true', () => {
  it('shows each fact with its trust and where it came from', async () => {
    render(<MemoryFacts />);
    const facts = await screen.findByRole('list', { name: 'Facts' });
    await waitFor(() => expect(within(facts).getAllByRole('listitem')).toHaveLength(2));
    const [first, second] = within(facts).getAllByRole('listitem');
    expect(first.textContent).toContain('Dana lives in Oradea · trust 60% · heard in chat · heard 2 times');
    expect(second.textContent).toContain('from a capture · not recalled');
    fireEvent.change(screen.getByLabelText('Filter facts'), { target: { value: 'radu' } });
    expect(within(facts).getAllByRole('listitem')).toHaveLength(1);
  });

  it('sends the verdict on one fact and says when it stops being recalled', async () => {
    replies['POST /api/kg/facts/7/feedback'] = { body: { ok: true, fact: row(7, 'Oradea'), recalled: false } };
    render(<MemoryFacts />);
    fireEvent.click(await screen.findByRole('button', { name: 'Wrong: Dana lives in Oradea' }));
    await screen.findByText('Marked wrong. It is no longer recalled.');
    expect(posts()).toEqual([{ method: 'POST', path: '/api/kg/facts/7/feedback', body: { helpful: false } }]);
  });

  it('shows what a retraction touches and retracts only on the second step', async () => {
    replies['POST /api/kg/facts/7/retract'] = { body: { ok: true, map_updated: true } };
    render(<MemoryFacts />);
    fireEvent.click(await screen.findByRole('button', { name: 'Correct or retract: Dana lives in Oradea' }));
    const review = await screen.findByRole('group', { name: 'Retract: Dana lives in Oradea' });
    expect(review.textContent).toContain('Comes back: Dana lives in Cluj');
    expect(review.textContent).toContain('One other time it was held true goes too.');
    expect(review.textContent).toContain('Chats keep their text.');
    fireEvent.click(within(review).getByRole('button', { name: 'Retract fact' }));
    expect(posts()).toEqual([]);
    fireEvent.click(within(review).getByRole('button', { name: /confirm/i }));
    await screen.findByText('Retracted.');
    expect(posts()[0].body).toEqual({ review: REVIEW });
  });

  it('corrects a fact with what is true instead, and says when the graph is behind', async () => {
    replies['POST /api/kg/facts/7/retract'] = { body: { ok: true, map_updated: false } };
    render(<MemoryFacts />);
    fireEvent.click(await screen.findByRole('button', { name: 'Correct or retract: Dana lives in Oradea' }));
    const review = await screen.findByRole('group', { name: 'Retract: Dana lives in Oradea' });
    fireEvent.change(within(review).getByRole('textbox'), { target: { value: ' Arad ' } });
    expect(review.textContent).toContain('Replaced by: Dana lives in Arad');
    fireEvent.click(within(review).getByRole('button', { name: 'Correct fact' }));
    fireEvent.click(within(review).getByRole('button', { name: /confirm/i }));
    await screen.findByText(/^Corrected\. The memory graph could not be updated/);
    expect(posts()[0].body).toEqual({ review: REVIEW, replacement: 'Arad' });
  });

  it('asks about a held change and says what it would replace', async () => {
    replies['POST /api/kg/facts/proposals/1/decide'] = { body: { ok: true, map_updated: true } };
    render(<MemoryFacts />);
    const held = await screen.findByRole('list', { name: 'Held changes' });
    expect(held.textContent).toContain('It would replace a fact you confirmed. Now: Dana lives in Oradea.');
    fireEvent.click(within(held).getByRole('button', { name: 'Decline: Dana lives in Sibiu' }));
    await screen.findByText(/^Declined\./);
    expect(posts()[0]).toEqual({ method: 'POST', path: '/api/kg/facts/proposals/1/decide', body: { approve: false } });
  });

  it('says since when a change about the past would hold', async () => {
    const since = 1_000_000_000;
    replies['GET /api/kg/facts/proposals'] = { body: { proposals: [{ ...row(1, 'Sibiu'), starts: since, proposed_at: since + 9e7, reason: 'contradicts_confirmed', contradicts: [row(7, 'Oradea')] }], full: [] } };
    render(<MemoryFacts />);
    const held = await screen.findByRole('list', { name: 'Held changes' });
    expect(held.textContent).toContain(`Said to be true from ${new Date(since * 1000).toLocaleDateString()}. Replaces from then: Dana lives in Oradea.`);
  });

  it('says when the list is full and for whom', async () => {
    replies['GET /api/kg/facts/proposals'] = { body: { proposals: [{ ...row(1, 'Sibiu'), reason: 'unclear_time', contradicts: [] }], full: ['user', 'capture'] } };
    render(<MemoryFacts />);
    await screen.findByText(/^The list is full for other users, captures\. New changes from there are dropped/);
    expect(screen.getByRole('list', { name: 'Held changes' }).textContent).toContain('It may be about the past.');
  });

  it('shows what a merge closes and sets aside, then merges only that', async () => {
    const outcome = { ok: true, preview: true, into: 'Dana Pop', facts_moved: 3, closed: [row(4, 'Cluj')], restored: [],
      held: [{ ...row(2, 'Arad'), status: 'pending' }, { ...row(5, 'Iasi'), status: 'declined' }], review: REVIEW };
    replies['POST /api/kg/entities/merge'] = { body: outcome };
    render(<MemoryFacts />);
    fireEvent.change(await screen.findByLabelText('Name to merge'), { target: { value: 'Dana' } });
    fireEvent.change(screen.getByLabelText('Name to keep'), { target: { value: 'Dana Pop' } });
    fireEvent.click(screen.getByRole('button', { name: 'Review merge' }));
    const review = await screen.findByRole('group', { name: 'Merge review' });
    expect(review.textContent).toContain('3 facts move to Dana Pop.');
    expect(review.textContent).toContain('No longer true now, a newer fact takes over: Dana lives in Cluj');
    expect(review.textContent).toContain('Set aside until you approve it: Dana lives in Arad');
    expect(review.textContent).toContain('Dropped, you declined it before: Dana lives in Iasi');
    expect(posts().map(call => call.body)).toEqual([{ name: 'Dana', into: 'Dana Pop', preview: true }]);
    replies['POST /api/kg/entities/merge'] = { body: { ok: true, into: 'Dana Pop', facts_moved: 3, map_updated: true } };
    fireEvent.click(screen.getByText('Merge names'));
    fireEvent.click(screen.getByText('Move Dana to Dana Pop'));
    await screen.findByText('3 facts now belong to Dana Pop.');
    expect(posts()[1].body).toEqual({ name: 'Dana', into: 'Dana Pop', review: REVIEW });
  });

  it('drops a merge review when a name is changed', async () => {
    replies['POST /api/kg/entities/merge'] = { body: { ok: true, preview: true, into: 'Dana Pop', facts_moved: 1, closed: [], restored: [], held: [], review: REVIEW } };
    render(<MemoryFacts />);
    fireEvent.change(await screen.findByLabelText('Name to merge'), { target: { value: 'Dana' } });
    fireEvent.change(screen.getByLabelText('Name to keep'), { target: { value: 'Dana Pop' } });
    fireEvent.click(screen.getByRole('button', { name: 'Review merge' }));
    await screen.findByRole('group', { name: 'Merge review' });
    fireEvent.change(screen.getByLabelText('Name to merge'), { target: { value: 'Radu' } });
    expect(screen.queryByRole('group', { name: 'Merge review' })).toBeNull();
  });

  it('tells a person who is not the owner so, and a changed fact is reviewed again', async () => {
    replies['GET /api/kg/facts/proposals'] = { status: 401, body: { detail: 'admin' } };
    replies['POST /api/kg/facts/7/feedback'] = { status: 401, body: { detail: 'admin' } };
    render(<MemoryFacts />);
    fireEvent.click(await screen.findByRole('button', { name: 'Right: Dana lives in Oradea' }));
    await screen.findByText(/Only the owner can do this/);
    expect(screen.queryByRole('list', { name: 'Held changes' })).toBeNull();
    replies['GET /api/kg/facts/7/affected'] = { status: 409, body: { error: 'changed' } };
    fireEvent.click(screen.getByRole('button', { name: 'Correct or retract: Dana lives in Oradea' }));
    await screen.findByText(/This changed since you saw it/);
  });

  it('shows no invented facts when the hub is down', async () => {
    replies['GET /api/kg/facts/as-of'] = { status: 503, body: { error: 'down' } };
    render(<MemoryFacts />);
    await screen.findByText('Facts unavailable. No sample data is shown.');
    expect(within(screen.getByRole('list', { name: 'Facts' })).queryAllByRole('listitem')).toHaveLength(0);
  });
});
