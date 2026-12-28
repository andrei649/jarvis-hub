// @ts-nocheck
/* H630 — the first run inside the Command Center card: choose a local model, do a first task with
   it, choose how much is on, and see each optional integration as not connected. The hub's answers
   are the ones a real hub gave on an empty data folder (tests/test_h630_first_run_journey.py keeps
   them), so the screen is drawn from what the product says and not from a guess. */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { CommandCenterPanel, OnboardingPanel } from '../gap';
import { shouldShowFirstRun } from '../onboarding-state';

const HUB = JSON.parse(readFileSync(resolve(__dirname, '../../../tests/_fixtures/first_run_journey.json'), 'utf8'));
const SCREEN = '/api/onboarding/command-center', FUNNEL = '/api/onboarding/funnel';
const NO_REPLY = [409, { error: 'No model has answered in that conversation yet. Choose a model, then run the first task.', reason: 'no_model_reply' }];

/** A hub that moves on as the owner acts. `over` answers a path another way: [status, body]. */
function hub(over = {}) {
  const now = { screen: HUB.before, posts: [], completed: [] };
  global.fetch = vi.fn().mockImplementation(async (url, opts = {}) => {
    const path = String(url).split('?')[0].replace(/^https?:\/\/[^/]+/, '');
    const body = opts.body ? JSON.parse(opts.body) : null;
    if ((opts.method || 'GET') === 'POST') now.posts.push([path, body]);
    let said = over[path] ? over[path](body, now) : null;
    if (!said && path === SCREEN) said = [200, { ...now.screen, wizard: { ...now.screen.wizard, completed: [...now.completed] } }];
    if (!said && path === '/api/models/local') said = [200, HUB.models];
    if (!said && path === '/api/models/local/switch') { now.screen = HUB.chosen; said = [200, { ok: true, active: body.model, provider: body.provider }]; }
    if (!said && path === '/chat') { now.screen = HUB.after; said = [200, HUB.reply]; }
    if (!said && path === FUNNEL) { if (body.event === 'complete') now.completed.push(body.step); said = [200, { ok: true }]; }
    const [status, answer] = said || [200, {}];
    return { ok: status < 400, status, headers: new Headers(), json: async () => answer, clone() { return this; } };
  });
  return now;
}
const part = (name) => screen.findByRole('region', { name });

beforeEach(() => { localStorage.clear(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('the first run on an empty profile', () => {
  it('goes from no model to a first task that the chosen model did', async () => {
    const now = hub();
    render(<CommandCenterPanel />);
    const task = await part('Your first task');
    expect(within(task).getByRole('button', { name: 'do it' }).disabled).toBe(true);
    expect(within(task).getByText('Not yet: model not loaded.')).toBeTruthy();

    const models = await part('Choose a model');
    await within(models).findByText('harbor:7b');
    expect(within(models).queryByText(/nomic-embed/)).toBeNull();          // it cannot answer a message
    fireEvent.click(within(models).getByRole('button', { name: 'use pocket:1b' }));
    await within(models).findByText('pocket:1b answers from now on.');
    expect(now.posts[0]).toEqual(['/api/models/local/switch', { model: 'pocket:1b', provider: 'ollama' }]);

    const go = within(task).getByRole('button', { name: 'do it' });
    await waitFor(() => expect(go.disabled).toBe(false));
    expect(screen.getByText('pocket:1b · loads with your message')).toBeTruthy();
    fireEvent.change(within(task).getByLabelText('The note'), { target: { value: 'Buy bread.' } });
    fireEvent.click(go);
    expect((await within(task).findByLabelText('Answer')).textContent).toBe('pocket:1b answers.');
    expect(task.textContent).toContain('Written by pocket:1b (ollama)');
    await within(task).findByText('Done. The answer is kept in your conversation.');
    const asked = HUB.chosen.first_actions.find((a) => a.key === 'first_task').ask;
    expect(now.posts.find(([path]) => path === '/chat')[1]).toEqual({ message: `${asked}\n\nBuy bread.` });
    expect(now.posts.at(-1)).toEqual([FUNNEL, { step: 'test_chat', event: 'complete', session_id: HUB.reply.session_id }]);
  });

  it('shows each optional integration as not connected, with what it needs', async () => {
    hub();
    render(<CommandCenterPanel />);
    const list = await part('Optional integrations');
    expect(within(list).getByText('None is connected, and Nerva works without them.')).toBeTruthy();
    const rows = within(list).getAllByRole('listitem', { hidden: true });
    expect(rows).toHaveLength(HUB.before.optional_integrations.length);
    for (const row of rows) expect(row.textContent).toContain('NOT CONNECTED');
    expect(within(list).getByText('no bot yet: set one up in Channels')).toBeTruthy();
    expect(within(list).getByRole('link', { name: 'set up Telegram Bot' }).getAttribute('href')).toContain('/v2/console/channels-config');
  });

  it('keeps the answer and the receipt on the screen when they finish the last step', async () => {
    const now = hub({
      [SCREEN]: (_body, n) => [200, { ...n.screen, wizard: { ...n.screen.wizard, completed: [...n.completed], complete: n.completed.length === 5 } }],
      '/api/onboarding/posture': (body) => [200, { ok: true, posture: body.posture, saved: body.posture, audited: true, settings: [
        { name: 'memory.recall_enabled', before: false, after: true, changed: true, source: 'product.posture:companion_wave1' }] }] });
    now.screen = HUB.chosen;
    now.completed.push('intro', 'model', 'autonomy');
    render(<CommandCenterPanel />);
    fireEvent.click(within(await part('How much is on')).getByRole('button', { name: 'choose Companion' }));
    await waitFor(() => expect(now.completed).toHaveLength(4));
    fireEvent.click(within(await part('Your first task')).getByRole('button', { name: 'do it' }));
    await screen.findByText(/onboarded ✓/);
    expect(within(await part('Your first task')).getByLabelText('Answer').textContent).toBe('pocket:1b answers.');
    expect(within(await part('How much is on')).getByRole('status').textContent).toContain('memory.recall_enabled false → true');
  });

  it('does not call the task done when the hub kept no reply of a model', async () => {
    const now = hub({ [FUNNEL]: (body) => (body.step === 'test_chat' && body.event === 'complete' ? NO_REPLY : null) });
    now.screen = HUB.chosen;
    render(<CommandCenterPanel />);
    const task = await part('Your first task');
    fireEvent.click(within(task).getByRole('button', { name: 'do it' }));
    expect((await within(task).findByRole('alert')).textContent).toContain('The task does not count as done');
    expect(within(task).queryByText(/^Done\./)).toBeNull();
  });

  it('shows the receipt of the settings that a choice of how much is on changed', async () => {
    const now = hub({ '/api/onboarding/posture': (body) => [200, { ok: true, posture: body.posture, saved: body.posture, audited: true, settings: [
      { name: 'product.posture', before: 'off', after: 'companion_wave1', changed: true, source: 'chosen' },
      { name: 'memory.recall_enabled', before: false, after: true, changed: true, source: 'product.posture:companion_wave1' },
      { name: 'cognition.enabled', before: false, after: false, changed: false, source: 'managed' }] }] });
    render(<CommandCenterPanel />);
    const box = await part('How much is on');
    fireEvent.click(within(box).getByRole('button', { name: 'choose Companion' }));
    const receipt = await within(box).findByRole('status');
    expect(receipt.textContent).toContain('memory.recall_enabled false → true');
    expect(receipt.textContent).toContain('cognition.enabled is set by your administrator and stays as it is.');
    await waitFor(() => expect(now.completed).toEqual(['product_posture']));
  });

  it('says who may choose the model when the page is not the owner’s', async () => {
    hub({ '/api/models/local': () => [403, { detail: 'admin token required' }] });
    render(<CommandCenterPanel />);
    await screen.findByText('Only the owner can choose the model. Sign in as the owner first.');
  });

  it('says why "done" was refused in the onboarding list', async () => {
    hub({ '/api/onboarding/wizard': () => [200, { ...HUB.before.wizard }], [FUNNEL]: () => NO_REPLY });
    render(<OnboardingPanel />);
    const row = (await screen.findByText(/Say hello/)).closest('.n-row');
    fireEvent.click(within(row).getByRole('button', { name: 'done' }));
    expect((await screen.findByRole('alert')).textContent).toContain('No model has answered in that conversation yet');
  });

  it('does not open again at every start only because the model waits for its first message', () => {
    const done = { ...HUB.chosen, wizard: { ...HUB.chosen.wizard, complete: true } };
    expect(done.model.ready).toBe(false);
    expect(shouldShowFirstRun(done)).toBe(false);
    expect(shouldShowFirstRun({ ...done, model: { ...done.model, loads_on_use: false } })).toBe(true);
  });
});
