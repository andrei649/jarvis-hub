// @ts-nocheck
/* HUD-v3 B1 (the north-star) — the Console Decision Inbox reads the blocked autonomy
   queue (/autonomy/tasks?status=blocked) and resolves a decision via
   POST /autonomy/tasks/{id}/decision {action}. fetch is mocked, like
   kernel-safety-panels.test.tsx. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, act, cleanup } from '@testing-library/react';
import { DecisionInboxPanel } from '../gap';
import { DOCKET_FEED_PATH } from '../docket/types';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });
afterEach(() => { cleanup(); vi.useRealTimers(); });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

/* Phase B (PHASE_B_PLAN.md §5.4): accept, approve once and save & approve take the task's tier
   (confirm.tsx confirmStyle) — one click at tier 0, a second click at tier 1, the typed phrase at
   tiers 2–3 and at a tier the hub did not send (docket/phrases.ts). These finish whatever the
   first click opened: type the phrase the box asks for (its placeholder), then confirm. */
function finishConfirmation(name) {
  const box = screen.queryByLabelText(/^type \S+ to (accept|save and approve) /);
  if (box) fireEvent.change(box, { target: { value: box.getAttribute('placeholder') } });
  const confirm = screen.queryByRole('button', { name: `confirm ${name}` });
  if (confirm) fireEvent.click(confirm);
}
function accept(index = 0) {
  fireEvent.click(screen.getAllByTitle('accept')[index]);
  finishConfirmation('accept');
}
const posts = (fn) => fn.mock.calls.filter(([, init]) => init?.method === 'POST');

it('shows the privacy note of a request on its card, and never one an argument wrote', async () => {
  mockFetch({ tasks: [
    { id: 81, title: 'Recorded run', kind: 'toolrpc.browser_run', status: 'blocked', payload: { privacy_note: 'The video shows everything.' } },
    { id: 82, title: 'Plain run', kind: 'toolrpc.browser_run', status: 'blocked', payload: { args: { privacy_note: 'Nothing is kept.' } } },
  ] });
  render(<DecisionInboxPanel />);
  await screen.findByText('Plain run');
  expect(screen.getAllByRole('note', { name: 'Privacy' }).map((el) => el.textContent)).toEqual(['The video shows everything.']);
});

it('shows every step of a browser plan whole in its preview', async () => {
  const effects = Array.from({ length: 6 }, (_, n) => ({ field: `step ${n + 1}`, value: `click {"selector": "#button-${n + 1}"}` }));
  mockFetch({ tasks: [{ id: 83, title: 'Browser plan', kind: 'toolrpc.browser_run', status: 'blocked' }], effects });
  render(<DecisionInboxPanel />);
  fireEvent.click(await screen.findByTitle('dry-run preview'));
  await screen.findByText(effects[0].value);
  effects.forEach(({ value }) => expect(screen.getByText(value)).toBeTruthy());
});

it.each(['toolrpc.file_write', 'toolrpc.file_delete'])('names the copy and the branch that a %s of a sub-agent is held to', async kind => {
  const effects = [{ field: 'tree', value: '/p/app/.worktrees/sub-1' }, { field: 'branch', value: 'sub/sub-1' }];
  mockFetch({ tasks: [{ id: 84, title: 'An edit', kind, status: 'blocked' }], effects });
  render(<DecisionInboxPanel />);
  fireEvent.click(await screen.findByTitle('dry-run preview'));
  await screen.findByText('/p/app/.worktrees/sub-1');
  expect(screen.getByText('sub/sub-1')).toBeTruthy();
});

it.each([true, false])('previews complete pending questions or explains a lost binding: %s', async available => {
  const text = 'Full question ' + 'x'.repeat(17000);
  mockFetch({ tasks: [{ id: 75, title: 'Native question', kind: 'channel.reply', status: 'blocked' }],
    prompt: available ? { available: true, text, choices: ['First option', '<script>plain text</script>'] }
      : { available: false } });
  render(<DecisionInboxPanel />);
  fireEvent.click(await screen.findByTitle('dry-run preview'));
  if (available) {
    const content = await screen.findByLabelText('Complete pending question');
    expect(content.textContent).toBe(text);
    expect(screen.getByText('First option')).toBeTruthy();
    expect(screen.getByText('<script>plain text</script>')).toBeTruthy();
    expect(document.querySelector('script')).toBeNull();
  } else {
    expect(await screen.findByText('This question has expired or its live delivery is unavailable.')).toBeTruthy();
    expect(screen.queryByLabelText('Complete pending question')).toBeNull();
  }
});

it('shows reusable terminal choices and sends only the exact offer revision', async () => {
  const revision = 'a'.repeat(64);
  const fn = mockFetch({ tasks: [{ id: 73, title: 'Reviewed terminal request',
    kind: 'toolrpc.terminal_run', status: 'blocked', consent_offer: {
      revision, count: 2, choices: ['session', 'always', 'deny'],
      categories: [{ description: 'git reset destroys uncommitted changes', permanent: true }],
    },
  }] });
  localStorage.setItem('hud.admin_token', 'synthetic-owner');
  render(<DecisionInboxPanel />);
  await screen.findByText('git reset destroys uncommitted changes');
  expect(screen.getByText('Applies to 2 matching requests.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Your decision reason for Reviewed terminal request'),
    { target: { value: 'Use the synthetic workspace' } });
  fireEvent.click(screen.getByRole('button', { name: 'Allow this session' }));
  await waitFor(() => expect(fn.mock.calls.some(([url, init]) =>
    url === '/autonomy/tasks/73/consent' && JSON.stringify(JSON.parse(init?.body || '{}'))
      === JSON.stringify({ choice: 'session', revision, reason: 'Use the synthetic workspace' })
  )).toBe(true));
  const post = fn.mock.calls.find(([url]) => url === '/autonomy/tasks/73/consent');
  expect(post[1].headers['X-Admin-Token']).toBe('synthetic-owner');
  expect(screen.getByTitle('accept')).toBeTruthy();
});

it.each([undefined, { revision: 'stale', count: 1, choices: ['always'], categories: [] }])(
  'keeps ordinary once controls when a reusable offer is absent or malformed', async consent_offer => {
    mockFetch({ tasks: [{ id: 74, title: 'Ordinary terminal request',
      kind: 'toolrpc.terminal_run', status: 'blocked', consent_offer }] });
    render(<DecisionInboxPanel />);
    await screen.findByText('Ordinary terminal request');
    expect(screen.queryByRole('button', { name: 'Allow this session' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Allow always' })).toBeNull();
    expect(screen.getByTitle('accept').disabled).toBe(false);
  },
);

it('shows the current request deadline without changing its single-use decision', async () => {
  const deadline = '2030-01-02T03:04:05.000000+00:00';
  const fn = mockFetch({ tasks: [
    { id: 71, title: 'Timed request', kind: 'test', status: 'blocked', approval_deadline_at: deadline },
  ] });
  render(<DecisionInboxPanel />);
  const label = await screen.findByLabelText('Approval deadline for Timed request');
  expect(label.querySelector('time')?.getAttribute('datetime')).toBe(deadline);
  expect(label.textContent).toContain('Expires without a response');
  accept();   // no risk tier sent: the strictest, a typed phrase
  await waitFor(() => expect(fn.mock.calls.some(([url, init]) => url === '/autonomy/tasks/71/decision'
    && init?.body === JSON.stringify({ action: 'accept' }))).toBe(true));
});

it.each([undefined, 'invalid-date'])('keeps legacy or unreadable deadlines out of the card: %s', async deadline => {
  mockFetch({ tasks: [
    { id: 72, title: 'Ordinary request', kind: 'test', status: 'blocked', approval_deadline_at: deadline },
  ] });
  render(<DecisionInboxPanel />);
  await screen.findByText('Ordinary request');
  expect(screen.queryByLabelText('Approval deadline for Ordinary request')).toBeNull();
  expect(screen.queryByText('Invalid Date')).toBeNull();
  expect(screen.getByTitle('accept').disabled).toBe(false);
});

it('sends the human reason only with the matching decision and preserves blank requests', async () => {
  const fn = mockFetch({ tasks: [
    { id: 31, title: 'First action', kind: 'test', status: 'blocked' },
    { id: 32, title: 'Second action', kind: 'test', status: 'blocked' },
  ] });
  render(<DecisionInboxPanel />);
  const reason = await screen.findByLabelText('Your decision reason for First action');
  expect(reason.maxLength).toBe(280);
  fireEvent.change(reason, { target: { value: 'Use the staging address' } });
  fireEvent.click(screen.getAllByTitle('reject')[1]);
  await waitFor(() => expect(fn.mock.calls.some(([url, init]) => url === '/autonomy/tasks/32/decision'
    && init?.body === JSON.stringify({ action: 'reject' }))).toBe(true));
  fireEvent.click(screen.getAllByTitle('reject')[0]);
  await waitFor(() => expect(fn.mock.calls.some(([url, init]) => url === '/autonomy/tasks/31/decision'
    && JSON.parse(init?.body || '{}').reason === 'Use the staging address')).toBe(true));
});

describe('DecisionInboxPanel — independent grouped approvals', () => {
  const tasks = [41, 42].map(id => ({ id, title: 'Same governed task', kind: 'delete_file', status: 'blocked' }));
  const group = { id: 'task-group', leader_id: 41, count: 2, member_ids: [41, 42], snapshot: 'current-members' };

  it('shows one card, accepts only the leader and then shows its still-pending follower', async () => {
    let accepted = false;
    const fn = vi.fn(async (url, options) => {
      if (url === '/autonomy/tasks/41/decision' && options?.method === 'POST') accepted = true;
      return { ok: true, status: 200, json: async () => ({
        tasks: accepted ? tasks.slice(1) : tasks, groups: accepted ? [] : [group],
      }) };
    });
    global.fetch = fn;
    render(<DecisionInboxPanel />);
    await screen.findByText(/2 matching requests/);
    expect(screen.getAllByTitle('accept')).toHaveLength(1);
    // approve once: a delete with no tier sent is typed — "delete"
    fireEvent.click(screen.getByTitle('accept'));
    expect(screen.getByLabelText('type delete to accept Same governed task').getAttribute('placeholder')).toBe('delete');
    finishConfirmation('accept');
    await waitFor(() => expect(screen.queryByText(/2 matching requests/)).toBeNull());
    expect(screen.getByText('Same governed task')).toBeTruthy();
    expect(posts(fn).map(([url]) => url)).toEqual(['/autonomy/tasks/41/decision']);
    accept();
    await waitFor(() => expect(fn.mock.calls.some(([url]) => url === '/autonomy/tasks/42/decision')).toBe(true));
  });

  it('rejects only the displayed exact group, in two steps, and carries the leader reason', async () => {
    const fn = mockFetch({ tasks, groups: [group] });
    render(<DecisionInboxPanel />);
    const reason = await screen.findByLabelText('Your decision reason for Same governed task');
    fireEvent.change(reason, { target: { value: 'Use staging' } });
    fireEvent.click(screen.getByRole('button', { name: 'reject group' }));
    expect(posts(fn)).toHaveLength(0);                                   // the first click only arms it
    fireEvent.click(screen.getByRole('button', { name: 'confirm reject all 2' }));
    await waitFor(() => expect(fn.mock.calls.some(([url, init]) =>
      url === '/autonomy/tasks/groups/task-group/reject'
      && JSON.stringify(JSON.parse(init?.body || '{}')) === JSON.stringify({
        snapshot: 'current-members', member_ids: [41, 42], reason: 'Use staging',
      }))).toBe(true));
  });

  it('cancels a group reject without sending anything', async () => {
    const fn = mockFetch({ tasks, groups: [group] });
    render(<DecisionInboxPanel />);
    await screen.findByText(/2 matching requests/);
    fireEvent.click(screen.getByRole('button', { name: 'reject group' }));
    fireEvent.click(screen.getByRole('button', { name: 'cancel' }));
    expect(screen.getByRole('button', { name: 'reject group' })).toBeTruthy();
    expect(posts(fn)).toHaveLength(0);
  });

  it('does not hide cards behind a missing leader or malformed membership', async () => {
    mockFetch({ tasks, groups: [{ ...group, leader_id: 99 }] });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getAllByTitle('accept')).toHaveLength(2));
    expect(screen.queryByRole('button', { name: 'reject group' })).toBeNull();
  });
});

describe('DecisionInboxPanel — the north-star resolve action is live', () => {
  it('reviews the full prompt optimization on the normal card before a separate manual commit', async () => {
    const proposed = 'Synthetic heading <script>bad()</script> & "quoted"\n' + 'Long prompt line. '.repeat(350);
    const fn = mockFetch({ tasks: [
      { id: 501, title: 'Optimizează promptul agentului test', kind: 'prompt_optimization',
        risk_tier: 2, status: 'proposed', payload: { agent: 'test', proposed_prompt: proposed } },
      { id: 502, title: 'Unrelated proposal', kind: 'other', risk_tier: 0,
        status: 'blocked', payload: { proposed_prompt: 'must stay in JSON' } },
    ] });
    const { container } = render(<DecisionInboxPanel />);
    await screen.findByText('Optimizează promptul agentului test');
    const proposalCard = container.querySelector('#decision-card-501');
    const unrelatedCard = container.querySelector('#decision-card-502');
    const disclosure = proposalCard.querySelector('details');
    expect(disclosure.open).toBe(false);
    expect(disclosure.textContent).toContain('Proposed prompt (read only)');
    expect(proposalCard.textContent).toContain('Copy any text you want to keep before accepting. Save a new version separately in Prompt VC.');
    expect(unrelatedCard.querySelector('details')).toBeNull();
    expect(unrelatedCard.textContent).not.toContain(proposed);
    fireEvent.click(disclosure.querySelector('summary'));
    expect(disclosure.open).toBe(true);
    expect(screen.getByLabelText('Full proposed prompt').textContent).toBe(proposed);
    expect(proposalCard.querySelector('script')).toBeNull();
    fireEvent.click(proposalCard.querySelector('[title="accept"]'));
    finishConfirmation('accept');
    await waitFor(() => expect(posts(fn).map(([url, init]) => [url, init.body]))
      .toEqual([['/autonomy/tasks/501/decision', '{"action":"accept"}']]));
    expect(fn.mock.calls.some(([url]) => url === DOCKET_FEED_PATH)).toBe(true);
  });

  it('reviews proposed agent promotions without claiming acceptance activates an agent', async () => {
    const fn = mockFetch({ tasks: [
      { id: 503, title: "Activează agentul 'bench'", kind: 'agent_promotion',
        risk_tier: 2, status: 'proposed', payload: { bench_agent: 'bench', source_agent: 'stark',
          count: 23, threshold: 20, rationale: 'Synthetic <script>reason</script> & count',
          expected: "Agentul 'bench' devine activ (reversibil)." } },
      { id: 504, title: 'Older promotion', kind: 'agent_promotion', risk_tier: 2,
        status: 'proposed', payload: { expected: 'Becomes active immediately' } },
    ] });
    const { container } = render(<DecisionInboxPanel />);
    await screen.findByText("Activează agentul 'bench'");
    const proposal = container.querySelector('#decision-card-503');
    const older = container.querySelector('#decision-card-504');
    expect(proposal.textContent).toContain('Accept records your review and closes this proposal. Activate the agent separately in Learning.');
    expect(proposal.textContent).toContain('Source agent · stark');
    expect(proposal.textContent).toContain('Interactions · 23 / 20 threshold');
    expect(proposal.textContent).toContain('Rationale · Synthetic <script>reason</script> & count');
    expect(proposal.querySelector('script')).toBeNull();
    expect(proposal.textContent).not.toContain('devine activ');
    expect(older.textContent).toContain('Accept records your review and closes this proposal. Activate the agent separately in Learning.');
    expect(older.textContent).not.toContain('Becomes active immediately');
    expect(proposal.querySelector('[title="reject"]').disabled).toBe(false);
    fireEvent.click(proposal.querySelector('[title="accept"]'));
    finishConfirmation('accept');
    await waitFor(() => expect(posts(fn).map(([url, init]) => [url, init.body]))
      .toEqual([['/autonomy/tasks/503/decision', '{"action":"accept"}']]));
  });

  it('GETs the blocked queue and shows a decision with its risk tier', async () => {
    const fn = mockFetch({ tasks: [
      { id: 5, title: 'Send the follow-up email', kind: 'call.outbound', risk_tier: 2, status: 'blocked' },
    ], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByText('Send the follow-up email')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/autonomy/tasks') && String(c[0]).includes('status=blocked'))).toBe(true);
    expect(screen.getByText('tier 2')).toBeTruthy();
  });

  it('shows the rollback story before approval', async () => {
    mockFetch({ tasks: [{
      id: 6, title: 'Pay invoice', kind: 'payment', risk_tier: 3, status: 'blocked',
      rollback: {
        mode: 'cancel', automatic: false,
        description: 'Cancel before settlement.',
        limitations: 'A settled payment cannot be undone.',
      },
    }], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByText(/rollback ·/i)).toBeTruthy());
    expect(screen.getByText(/cancel before settlement/i)).toBeTruthy();
    expect(screen.getByText(/settled payment cannot be undone/i)).toBeTruthy();
  });

  it('accepts a tier-1 decision (POST {action:"accept"}) in two steps: ✓, then confirm', async () => {
    const fn = mockFetch({ tasks: [{ id: 5, title: 'X', kind: 'k', risk_tier: 1, status: 'blocked' }], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByTitle('accept')).toBeTruthy());
    fireEvent.click(screen.getByTitle('accept'));
    expect(posts(fn)).toHaveLength(0);
    expect(screen.queryByLabelText(/^type /)).toBeNull();             // two steps, no phrase
    fireEvent.click(screen.getByRole('button', { name: 'confirm accept' }));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/autonomy/tasks/5/decision')
        && c[1]?.method === 'POST' && String(c[1]?.body).includes('"action":"accept"'))
    ).toBe(true));
  });

  it('rejects a decision (POST {action:"reject"}) when ✕ is clicked', async () => {
    const fn = mockFetch({ tasks: [{ id: 9, title: 'Y', kind: 'k', risk_tier: 3, status: 'blocked' }], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByTitle('reject')).toBeTruthy());
    fireEvent.click(screen.getByTitle('reject'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/autonomy/tasks/9/decision')
        && c[1]?.method === 'POST' && String(c[1]?.body).includes('"action":"reject"'))
    ).toBe(true));
  });

  it('takes a rejected request off the list without a reload of the page', async () => {
    // The hub's queue: a rejected request is no longer blocked, so the next read leaves it out.
    let waiting = [{ id: 21, title: 'Delete the old folder', kind: 'k', risk_tier: 3, status: 'blocked' },
      { id: 22, title: 'Restart the service', kind: 'k', risk_tier: 1, status: 'blocked' }];
    const fn = vi.fn(async (url, init) => {
      const decided = init?.method === 'POST' && /^\/autonomy\/tasks\/(\d+)\/decision$/.exec(String(url));
      if (decided) waiting = waiting.filter((task) => task.id !== Number(decided[1]));
      return { ok: true, status: 200, json: async () => (decided ? { ok: true } : { tasks: waiting, total: waiting.length }) };
    });
    global.fetch = fn;
    render(<DecisionInboxPanel />);
    await screen.findByText('Delete the old folder');
    fireEvent.click(screen.getAllByTitle('reject')[0]);
    await waitFor(() => expect(screen.queryByText('Delete the old folder')).toBeNull());
    expect(screen.getByText('Restart the service')).toBeTruthy();      // the other one still waits
    expect(posts(fn).map(([url, init]) => [url, init.body])).toEqual([['/autonomy/tasks/21/decision', '{"action":"reject"}']]);
  });

  it('shows the honest all-clear state when nothing is blocked', async () => {
    mockFetch({ tasks: [], total: 0 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByText(/all clear/)).toBeTruthy());
  });

  it('edit reveals the payload as JSON and saves an edited decision (POST {action:"edit",payload})', async () => {
    const fn = mockFetch({ tasks: [
      { id: 7, title: 'Wire $200', kind: 'payment', risk_tier: 3, status: 'blocked', payload: { amount: 200 } },
    ], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByTitle('edit')).toBeTruthy());
    fireEvent.click(screen.getByTitle('edit'));
    // the textarea is pre-filled with the task's payload
    const ta = await screen.findByDisplayValue(/"amount": 200/);
    fireEvent.change(ta, { target: { value: '{"amount": 50}' } });
    // tier 3 money: the signature is the edited amount, typed
    fireEvent.click(screen.getByText('save & approve'));
    expect(posts(fn)).toHaveLength(0);
    expect(screen.getByLabelText('type 50 to save and approve Wire $200').getAttribute('placeholder')).toBe('50');
    finishConfirmation('save & approve');
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/autonomy/tasks/7/decision')
        && c[1]?.method === 'POST'
        && String(c[1]?.body).includes('"action":"edit"')
        && String(c[1]?.body).includes('"amount":50'))
    ).toBe(true));
  });

  it('does NOT POST an edit when the payload JSON is invalid', async () => {
    const fn = mockFetch({ tasks: [
      { id: 8, title: 'X', kind: 'k', risk_tier: 1, status: 'blocked', payload: {} },
    ], total: 1 });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByTitle('edit')).toBeTruthy());
    fireEvent.click(screen.getByTitle('edit'));
    const ta = await screen.findByDisplayValue('{}');
    fireEvent.change(ta, { target: { value: '{not valid json' } });
    fireEvent.click(screen.getByText('save & approve'));
    // invalid JSON is swallowed by the try/catch — no decision POST should fire
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/decision') && c[1]?.method === 'POST')).toBe(false);
  });

  it('shows the queued tool values, including the last edit option, before a decision', async () => {
    mockFetch({
      tasks: [{ id: 6, title: 'Correct total', kind: 'toolrpc.file_patch', risk_tier: 3, status: 'blocked' }],
      effects: [
        { field: 'tree', value: 'example' }, { field: 'path', value: 'calc.py' },
        { field: 'old_text', value: 'return price' }, { field: 'new_text', value: 'return units * price' },
        { field: 'replace_all', value: false },
      ],
    });
    render(<DecisionInboxPanel />);
    fireEvent.click(await screen.findByTitle('dry-run preview'));
    expect(await screen.findByText('return units * price')).toBeTruthy();
    expect(screen.getByText('calc.py')).toBeTruthy();
    expect(screen.getByText('false')).toBeTruthy();
  });

  it.each([
    ['toolrpc.channel_send', { args: { channel: '#dev', destination: '-1001:topic:7', text: 'build is green\nship it' } }, '#dev (-1001:topic:7)'],
    ['channel.reply', { channel: 'telegram', text: 'build is green\nship it' }, 'telegram'],
    ['writeback.github.review_pull', { fields: { repo: 'acme/widgets', pull: '12', commit: 'b'.repeat(40), body: 'build is green\nship it' } },
      `acme/widgets#12, a comment-only review of commit ${'b'.repeat(40)}`],
    ['toolrpc.text_to_speech', { args: { text: 'build is green\nship it', voice: 'en-GB-RyanNeural' }, text_is_sent_to: 'Microsoft Edge voices (cloud)' },
      'Microsoft Edge voices (cloud), en-GB-RyanNeural'],
  ])('shows the whole message of a %s card and where it goes, without a click', async (kind, payload, to) => {
    mockFetch({ tasks: [{ id: 8, title: 'Send', kind, risk_tier: 2, status: 'blocked', payload }] });
    render(<DecisionInboxPanel />);
    const region = await screen.findByRole('region', { name: 'Message to send' });
    expect(region.textContent).toContain('build is green\nship it');
    expect(region.textContent).toContain(to);
  });

  it('shows the picture, the question and the model of a card that sends a picture, without a click', async () => {
    mockFetch({ tasks: [{ id: 8, title: 'Send a picture', kind: 'toolrpc.vision_analyze_cloud', risk_tier: 2, status: 'blocked', payload: {
      model: 'far-model', address: 'https://vision.example', args: { source: '/files/meter.png', question: 'Which number\nis on it?',
        region: { x: 8, y: 9, width: 20, height: 10 } } } }] });
    render(<DecisionInboxPanel />);
    const region = await screen.findByRole('region', { name: 'Picture to send' });
    for (const shown of ['far-model (https://vision.example)', '/files/meter.png', 'Which number\nis on it?', 'x 8, y 9, width 20, height 10 px'])
      expect(region.textContent).toContain(shown);
  });

  it('shows the whole code of a card that runs code, where it runs and what the yes covers, without a click', async () => {
    const code = `total = 0\nfor n in range(3):\n    total += n\n${'# long\n'.repeat(400)}print(total)`;
    mockFetch({ tasks: [{ id: 8, title: 'Run code', kind: 'toolrpc.execute_code_run', risk_tier: 3, status: 'blocked', payload: {
      args: { code, place: 'far-box', account: 'me@far.test:22', image: 'python@sha256:ab', given: 'a token in place of MAP_KEY', covers: 'session', idle_seconds: 900 } } }] });
    render(<DecisionInboxPanel />);
    const region = await screen.findByRole('region', { name: 'Code to run' });
    for (const shown of [code, 'far-box (me@far.test:22)', 'a token in place of MAP_KEY', 'later code of the same conversation', '15 minutes']) expect(region.textContent).toContain(shown);
  });

  it.each(['media.present', 'media.restore'])('shows what a %s card plays and where before the decision', async (kind) => {
    const film = `/media/${'long/'.repeat(120)}film.mp4`;
    mockFetch({ tasks: [{ id: 9, title: 'Play …', kind, risk_tier: 3, status: 'blocked',
      payload: { preview: { content: film, device: 'Desk player (desk)' } } }] });
    render(<DecisionInboxPanel />);
    const region = await screen.findByRole('region', { name: 'Media request' });
    expect(region.textContent).toContain(film);
    expect(region.textContent).toContain('Desk player (desk)');
  });

  it('shows each picture and clip a storyboard render joins, and nothing extra on another video card', async () => {
    mockFetch({ tasks: [
      { id: 9, title: 'Join 2 scenes', kind: 'media.video', risk_tier: 2, status: 'blocked',
        payload: { render: 'vr-0123456789abcdef', preview: { 'scene 1': 'picture md-aaaaaaaaaaaa, 2 s', 'scene 2': 'clip md-bbbbbbbbbbbb, 5 s' } } },
      { id: 10, title: 'A cloud video', kind: 'media.video', risk_tier: 2, status: 'blocked', payload: { preview: { 'scene 1': 'made up' } } }] });
    render(<DecisionInboxPanel />);
    const region = await screen.findByRole('region', { name: 'Media request' });
    expect(region.textContent).toContain('picture md-aaaaaaaaaaaa, 2 s');
    expect(region.textContent).toContain('clip md-bbbbbbbbbbbb, 5 s');
  });

  it.each(['toolrpc.execute_code_run', 'skills.publish', 'skills.publish_target', 'ui_plugins.install', 'git.action', 'extensions.install', 'extensions.source_add'])('the preview of a %s card shows every line of what it approves', async (kind) => {
    const effects = ['repository', 'folder', 'licence', 'file', 'file', 'check'].map((field, i) => ({ field, value: `value ${i}` }));
    mockFetch({ tasks: [{ id: 7, title: 'Publish', kind, risk_tier: 3, status: 'blocked' }], summary: 'Read it', effects });
    render(<DecisionInboxPanel />);
    fireEvent.click(await screen.findByTitle('dry-run preview'));
    for (const each of effects) expect(await screen.findByText(each.value)).toBeTruthy();
  });

  it('preview GETs the dry-run and shows the consequences (effects + irreversible + would-execute)', async () => {
    const fn = mockFetch({
      // GET blocked queue AND the dry-run share one mock payload
      tasks: [{ id: 5, title: 'Wire $200', kind: 'payment', risk_tier: 3, status: 'blocked' }],
      summary: 'Send $200 to ACME', irreversible: true, would_execute: false,
      effects: ['debit 200', 'notify payee'],
    });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByTitle('dry-run preview')).toBeTruthy());
    fireEvent.click(screen.getByTitle('dry-run preview'));
    await waitFor(() => expect(
      fn.mock.calls.some((c) => String(c[0]).includes('/api/autonomy/tasks/5/preview'))
    ).toBe(true));
    await waitFor(() => expect(screen.getByText('Send $200 to ACME')).toBeTruthy());
    expect(screen.getByText('irreversible')).toBeTruthy();
    expect(screen.getByText('would queue')).toBeTruthy();   // would_execute:false
    expect(screen.getByText('debit 200')).toBeTruthy();
  });

  it('shows the interrupt budget (used/per_day) in the header — calm by the numbers', async () => {
    // one payload serves both GETs: /autonomy/tasks?status=blocked AND /autonomy/interrupts
    mockFetch({
      tasks: [{ id: 1, title: 'x', kind: 'k', risk_tier: 1, status: 'blocked' }],
      remaining: 3, per_day: 4, used: 1,
    });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByText(/1\/4 interrupts today/)).toBeTruthy());
  });

  it.each(['toolrpc.image_generate', 'tool.rpc'])('shows an image prompt for %s without exposing approval internals or editing its bound JSON', async kind => {
    const fn = mockFetch({ tasks: [{ id: 17, kind, title: 'Local image',
      risk_tier: 2, status: 'blocked', payload: { tool: 'image_generate', target: 'image_generate', args: {
        prompt: 'A rain-soaked tree', width: 512, height: 512, steps: 20,
        _binding: { nonce: 'PRIVATE', head: 'PRIVATE' }, url: 'https://evil.invalid/PRIVATE',
      } } }] });
    render(<DecisionInboxPanel />);
    await screen.findByText('A rain-soaked tree');
    expect(screen.getByText('Local image · 512 × 512 · 20 steps')).toBeTruthy();
    expect(screen.getByText(/Changes require a fresh proposal/)).toBeTruthy();
    expect(screen.queryByTitle('edit')).toBeNull();
    expect(screen.queryByTitle('dry-run preview')).toBeNull();
    expect(document.body.textContent).not.toContain('PRIVATE');
    accept();   // tier 2: typed
    await waitFor(() => expect(fn.mock.calls.some(c => c[0] === '/autonomy/tasks/17/decision'
      && c[1].body === '{"action":"accept"}')).toBe(true));
  });

  it('previews a local reference edit at source size with exact strength and explicit upscale', async () => {
    const reference = 'a'.repeat(32);
    mockFetch({ tasks: [{ id: 19, kind: 'tool.rpc', title: 'Local reference edit', status: 'blocked',
      payload: { tool: 'image_generate', target: 'image_generate', args: {
        prompt: 'Change the light', reference, strength: 37, steps: 24, upscale: 2,
      } } }] });
    render(<DecisionInboxPanel />);
    await screen.findByText('Change the light');
    expect(screen.getByText('Local image edit · source size from first reference · 24 steps · change strength 37% · 2× bicubic upscale')).toBeTruthy();
    expect(Array.from(screen.getByRole('list', { name: 'Local image references' }).querySelectorAll('li'))
      .map(row => row.textContent)).toEqual([`Reference 1 · ${reference}`]);
    expect(document.body.textContent).not.toContain('512 × 512');
    expect(screen.queryByTitle('edit')).toBeNull();
  });

  it('keeps multiple local edit references in order and withholds malformed identifiers', async () => {
    const references = ['b'.repeat(32), 'a'.repeat(32), 'c'.repeat(32)];
    const malformed = 'https://invalid.example/' + 'x'.repeat(5000);
    mockFetch({ tasks: [
      { id: 20, kind: 'tool.rpc', title: 'Ordered blend', status: 'blocked', payload: {
        tool: 'image_generate', target: 'image_generate', args: { prompt: 'Blend in order', references, strength: 81 },
      } },
      { id: 21, kind: 'tool.rpc', title: 'Malformed source', status: 'blocked', payload: {
        tool: 'image_generate', target: 'image_generate', args: { prompt: 'Unsafe source', reference: malformed, strength: 60 },
      } },
    ] });
    render(<DecisionInboxPanel />);
    await screen.findByText('Blend in order');
    expect(screen.getByText('Local image edit · source size from first reference · 20 steps · change strength 81%')).toBeTruthy();
    expect(Array.from(screen.getByRole('list', { name: 'Local image references' }).querySelectorAll('li'))
      .map(row => row.textContent)).toEqual(references.map((reference, index) => `Reference ${index + 1} · ${reference}`));
    expect(screen.getByText('Local image edit · source details unavailable')).toBeTruthy();
    expect(document.body.textContent).not.toContain(malformed);
    expect(document.body.textContent).not.toContain('512 × 512');
  });

  it('keeps ordinary canonical tool requests editable and does not treat their payload as an image', async () => {
    mockFetch({ tasks: [{ id: 18, kind: 'tool.rpc', title: 'Other tool', risk_tier: 2,
      status: 'blocked', payload: { tool: 'other', target: 'other', args: { prompt: 'Not an image' } } }] });
    render(<DecisionInboxPanel />);
    await screen.findByText('Other tool');
    expect(screen.getByTitle('edit')).toBeTruthy();
    expect(screen.getByTitle('dry-run preview')).toBeTruthy();
    expect(screen.queryByText(/Changes require a fresh proposal/)).toBeNull();
  });
});

it.each([
  [{ only: ['azure', 'openai'], ignore: ['deepinfra'], order: ['openai'], sort: 'price', data_collection: 'deny' },
    'Provider limits · only azure, openai · never deepinfra · first openai · ranked by price · never a provider that stores or trains on prompts'],
  [{ data_collection: 'allow', require_parameters: true, zdr: true },
    'Provider limits · also providers that store or train on prompts · only providers that apply every setting of the request · zdr: true'],
  [{}, 'Provider limits · none'],
  [undefined, 'Provider limits · unavailable'],
])('shows the provider limits an OpenRouter image approval is bound to: %j', async (provider_routing, line) => {
  mockFetch({tasks:[{id:24,kind:'plugin.egress',title:'Image',payload:{plugin:'cloud-image-openrouter',method:'POST',
    url:'https://openrouter.ai/api/v1/images',image:{body:{model:'openai/gpt-image-2',prompt:'a limited picture',size:'1024x1024'},provider_routing}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('a limited picture');
  expect(screen.getByText(line)).toBeTruthy();
});

it('names no provider limits on a picture that does not go through OpenRouter', async () => {
  mockFetch({tasks:[{id:25,kind:'plugin.egress',title:'Paid image',payload:{plugin:'cloud-image',method:'POST',url:'https://api.openai.com/v1/images/generations',image:{body:{model:'gpt-image-1.5',prompt:'a direct picture',size:'1024x1024'}}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('a direct picture');
  expect(screen.queryByText(/Provider limits/)).toBeNull();
});

it('shows exact paid cloud proposal and immutable task return link',async()=>{
  window.__NERVA_BASE_PATH__='/nerva';
  try {
    mockFetch({tasks:[{id:17,kind:'plugin.egress',title:'Paid image',payload:{plugin:'cloud-image',method:'POST',url:'https://api.openai.com/v1/images/generations',image:{body:{model:'gpt-image-1.5',prompt:'exact cloud prompt',size:'1536x1024',quality:'high'}}}}]});
    render(<DecisionInboxPanel/>);await screen.findByText('exact cloud prompt');
    expect(screen.getByText(/OpenAI.*gpt-image-1.5.*1536x1024.*high/)).toBeTruthy();
    expect(screen.queryByTitle('edit')).toBeNull();expect(screen.queryByTitle('dry-run preview')).toBeNull();
    expect(screen.getByRole('link',{name:'Watch image task'}).getAttribute('href')).toBe('/nerva/v2/console/images?image_task=17');
    expect(screen.getByTitle('accept')).toBeTruthy();expect(screen.getByTitle('reject')).toBeTruthy();expect(screen.getByTitle('defer')).toBeTruthy();
  } finally {window.__NERVA_BASE_PATH__='';}
});

it.each([
  ['cloud-image-fal', 'https://fal.run/fal-ai/flux-2/klein/9b/edit', 'FAL', 'fal-ai/flux-2/klein/9b', {endpoint:'fal-ai/flux-2/klein/9b/edit',references:['https://fal.media/input.png']}],
  ['cloud-image-codex', 'https://chatgpt.com/backend-api/codex/images/edits', 'Codex OAuth', 'gpt-image-2-medium', {references:['a'.repeat(32)]}],
  ['cloud-image', 'https://api.openai.com/v1/images/edits', 'OpenAI', 'gpt-image-2', {selected_model:'gpt-image-2-high',quality:'high',references:['a'.repeat(32)]}],
])('shows %s generation/edit as an immutable image approval with its actual provider and references',async(plugin,url,label,model,extra)=>{
  window.__NERVA_BASE_PATH__='';
  mockFetch({tasks:[{id:19,kind:'plugin.egress',title:'Image edit',payload:{plugin,method:'POST',url,
    image:{body:{model,prompt:'exact provider edit',size:'1024x1024',...extra},generation:'PRIVATE',nonce:'PRIVATE'}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('exact provider edit');
  expect(screen.getByText(new RegExp(label+'.*'+(extra.selected_model||model)))).toBeTruthy();
  expect(screen.getByText(new RegExp(extra.references[0].replace(/[.*+?^${}()|[\]\\]/g,'\\$&')))).toBeTruthy();
  expect(screen.queryByTitle('edit')).toBeNull();
  expect(screen.queryByTitle('dry-run preview')).toBeNull();
  expect(document.body.textContent).not.toContain('PRIVATE');
  expect(screen.getByRole('link',{name:'Watch image task'}).getAttribute('href')).toBe('/v2/console/images?image_task=19');
});

it.each([
  ['cloud-image-openrouter', 'https://openrouter.ai/api/v1/chat/completions', 'OpenRouter', 'openai/gpt-5.4-image-2'],
  ['cloud-image-openrouter', 'https://openrouter.ai/api/v1/images', 'OpenRouter', 'openai/gpt-image-2'],
])('recognizes only the fixed %s surface and shows its immutable artifact reference', async(plugin,url,label,model) => {
  mockFetch({tasks:[{id:21,kind:'plugin.egress',title:'Image',payload:{plugin,method:'POST',url,
    image:{body:{model,prompt:'exact OpenRouter prompt',size:'1024x1024',references:['a'.repeat(32)]},nonce:'PRIVATE'}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('exact OpenRouter prompt');
  expect(screen.getByText(new RegExp(label+'.*'+model.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')))).toBeTruthy();
  expect(screen.getByText(/References.*a{32}/)).toBeTruthy();
  expect(screen.queryByTitle('edit')).toBeNull();
  expect(document.body.textContent).not.toContain('PRIVATE');
  expect(screen.getByRole('link',{name:'Watch image task'})).toBeTruthy();
});

it('shows Krea style-guided URLs and strengths from the canonical bound JSON without offering edit or Enhance', async()=>{
  mockFetch({tasks:[{id:22,kind:'plugin.egress',title:'Style-guided image',payload:{plugin:'cloud-image-krea',method:'POST',
    url:'https://api.krea.ai/generate/image/krea/krea-2/medium',image:{body:{model:'krea-2-medium',prompt:'exact Krea prompt',
      size:'1536x1024',creativity:'high',modality:'style_guided_generation',
      style_references_json:'[{"url":"https://images.example.com/style.png","strength":0.6}]'},nonce:'PRIVATE'}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('exact Krea prompt');
  expect(screen.getByText(/Krea.*krea-2-medium.*1536x1024/)).toBeTruthy();
  expect(screen.getByText(/Style-guided generation/)).toBeTruthy();
  expect(screen.getByText(/https:\/\/images.example.com\/style.png.*0.6/)).toBeTruthy();
  expect(screen.queryByTitle('edit')).toBeNull();
  expect(document.body.textContent).not.toContain('PRIVATE');
});

it('shows the exact Krea Enhance source and warning as an immutable paid approval',async()=>{
  mockFetch({tasks:[{id:31,kind:'plugin.egress',title:'Krea Enhance',payload:{plugin:'cloud-image-krea',method:'POST',
    url:'https://api.krea.ai/generate/enhance/krea/enhance',image:{body:{model:'krea-2-medium',prompt:'source prompt',
      size:'1024x1024',operation:'enhance',image_url:'https://images.example.com/source.png',image_scaling_factor:2},
      enhance:{task_id:17,nonce:'a'.repeat(32),binding:'b'.repeat(64),artifact_id:'c'.repeat(32),sha256:'d'.repeat(64)}}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('source prompt');
  expect(screen.getByText(/Krea.*krea-2-medium.*1024x1024/)).toBeTruthy();
  expect(screen.getByText(/Enhance 2× may alter detail/)).toBeTruthy();
  expect(screen.getByText(/Source image task 17.*c{32}/)).toBeTruthy();
  expect(screen.getByText(/https:\/\/images.example.com\/source.png/)).toBeTruthy();
  expect(screen.queryByTitle('edit')).toBeNull();
  expect(screen.queryByTitle('dry-run preview')).toBeNull();
  expect(document.body.textContent).not.toContain('b'.repeat(64));
  expect(screen.getByRole('link',{name:'Watch image task'}).getAttribute('href')).toBe('/v2/console/images?image_task=31');
});

it('keeps a resumed Enhance job tied to its source and rejects an unrelated Enhance origin',async()=>{
  const body={model:'krea-2-large',prompt:'bound source prompt',size:'1536x1024',operation:'enhance',
    image_url:'https://images.example.com/bound.png',image_scaling_factor:2};
  const enhance={task_id:41,nonce:'a'.repeat(32),binding:'b'.repeat(64),artifact_id:'c'.repeat(32),sha256:'d'.repeat(64)};
  mockFetch({tasks:[
    {id:42,kind:'plugin.egress',title:'Enhance continuation',payload:{plugin:'cloud-image-krea',method:'GET',
      url:'https://api.krea.ai/jobs/job_42',image:{body,enhance,resume:{task_id:41,nonce:'e'.repeat(32),job_id:'job_42',binding:'f'.repeat(64)}}}},
    {id:43,kind:'plugin.egress',title:'Wrong Enhance origin',payload:{plugin:'cloud-image-krea',method:'POST',
      url:'https://evil.invalid/generate/enhance/krea/enhance',image:{body,enhance}}},
  ]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('bound source prompt');
  expect(screen.getByText(/Enhance 2× may alter detail/)).toBeTruthy();
  expect(screen.getByText(/Source image task 41.*c{32}/)).toBeTruthy();
  expect(screen.getAllByRole('link',{name:'Watch image task'})).toHaveLength(1);
  expect(screen.getByTitle('edit')).toBeTruthy();
});

it.each([[1024,true],[1025,false]])('recognizes Krea Enhance only within the provider image URL cap (%s chars)',async(length,recognized)=>{
  const prefix='https://gen.krea.ai/images/';
  const imageUrl=prefix+'a'.repeat(length-prefix.length);
  expect(imageUrl).toHaveLength(length);
  mockFetch({tasks:[{id:44,kind:'plugin.egress',title:'Bound Krea Enhance',payload:{plugin:'cloud-image-krea',method:'POST',
    url:'https://api.krea.ai/generate/enhance/krea/enhance',image:{body:{model:'krea-2-medium',prompt:'bound prompt',
      size:'1024x1024',operation:'enhance',image_url:imageUrl,image_scaling_factor:2},
      enhance:{task_id:17,nonce:'a'.repeat(32),binding:'b'.repeat(64),artifact_id:'c'.repeat(32),sha256:'d'.repeat(64)}}}}]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('Bound Krea Enhance');
  expect(screen.queryByRole('link',{name:'Watch image task'})!==null).toBe(recognized);
  expect(screen.queryByTitle('edit')!==null).toBe(!recognized);
});

it('shows fixed xAI and DeepInfra generation surfaces as immutable approvals',async()=>{
  mockFetch({tasks:[
    {id:27,kind:'plugin.egress',title:'xAI edit',payload:{plugin:'cloud-image-xai',method:'POST',url:'https://api.x.ai/v1/images/edits',
      image:{body:{model:'grok-imagine-image-2.0',prompt:'xAI exact prompt',size:'1024x1024',quality:'medium',references:['a'.repeat(32)]}}}},
    {id:28,kind:'plugin.egress',title:'DeepInfra image',payload:{plugin:'cloud-image-deepinfra',method:'POST',url:'https://api.deepinfra.com/v1/openai/images/generations',
      image:{body:{model:'owner/model',prompt:'DeepInfra exact prompt',size:'1024x1024'}}}},
  ]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('xAI exact prompt');
  expect(screen.getByText(/xAI.*grok-imagine-image-2.0.*medium/)).toBeTruthy();
  expect(screen.getByText(/DeepInfra.*owner\/model/)).toBeTruthy();
  expect(screen.queryByTitle('edit')).toBeNull();
  expect(screen.queryByTitle('dry-run preview')).toBeNull();
});

it('distinguishes a bound Krea job GET from generation and a DeepInfra catalog GET from an image task',async()=>{
  mockFetch({tasks:[
    {id:29,kind:'plugin.egress',title:'Krea continuation',payload:{plugin:'cloud-image-krea',method:'GET',url:'https://api.krea.ai/jobs/job_23',
      image:{body:{model:'krea-2-medium',prompt:'original Krea prompt',size:'1024x1024',modality:'style_guided_generation',
        style_references_json:'[{"url":"https://images.example.com/style.png","strength":0.6}]'},
        resume:{task_id:22,nonce:'SECRET_NONCE',job_id:'job_23',binding:'SECRET_BINDING'}}}},
    {id:30,kind:'plugin.egress',title:'DeepInfra refresh',payload:{plugin:'cloud-image-deepinfra',method:'GET',
      url:'https://api.deepinfra.com/v1/openai/models?filter=true&sort_by=hermes',image:{body:{operation:'catalog_refresh',prompt:''}}}},
  ]});
  render(<DecisionInboxPanel/>);
  await screen.findByText('original Krea prompt');
  expect(screen.getByText(/Resume saved Krea job job_23 from image task 22/)).toBeTruthy();
  expect(screen.getByText(/saved job status GET after approval; no generation POST/)).toBeTruthy();
  expect(screen.getByText(/DeepInfra catalog refresh.*GET/)).toBeTruthy();
  expect(screen.getByText(/does not submit paid image generation/)).toBeTruthy();
  expect(screen.getAllByRole('link',{name:'Watch image task'})).toHaveLength(1);
  expect(document.body.textContent).not.toContain('SECRET_NONCE');
  expect(document.body.textContent).not.toContain('SECRET_BINDING');
  expect(screen.queryByTitle('edit')).toBeNull();
});

it('does not recognize arbitrary OpenRouter or Krea egress origins as image approvals', async()=>{
  mockFetch({tasks:[{id:23,kind:'plugin.egress',title:'Other egress',payload:{plugin:'cloud-image-krea',method:'POST',
    url:'https://evil.invalid/generate/image/krea/krea-2/medium',image:{body:{prompt:'untrusted target',model:'krea-2-medium'}}}}]});
  render(<DecisionInboxPanel/>);await screen.findByText('Other egress');
  expect(screen.queryByRole('link',{name:'Watch image task'})).toBeNull();
  expect(screen.getByTitle('edit')).toBeTruthy();
});

it('does not recognize an arbitrary token-bearing egress URL as a Codex image proposal',async()=>{
  mockFetch({tasks:[{id:20,kind:'plugin.egress',title:'Other egress',payload:{plugin:'cloud-image-codex',method:'POST',url:'https://evil.invalid/images/generations',image:{body:{prompt:'untrusted target',model:'gpt-image-2-medium'}}}}]});
  render(<DecisionInboxPanel/>);await screen.findByText('Other egress');
  expect(screen.queryByRole('link',{name:'Watch image task'})).toBeNull();
  expect(screen.getByTitle('edit')).toBeTruthy();
});

it('keeps a visible image return link after accepted task leaves inbox',async()=>{
  const task={id:17,kind:'plugin.egress',title:'Paid image',payload:{plugin:'cloud-image',method:'POST',url:'https://api.openai.com/v1/images/generations',image:{body:{prompt:'return me',model:'gpt-image-1.5',size:'1024x1024',quality:'low'}}}};
  let decided=false;
  global.fetch=vi.fn().mockImplementation(async(url,options)=>{
    if(options?.method==='POST') decided=true;
    return {ok:true,status:200,json:async()=>({tasks:decided?[]:[task]})};
  });
  render(<DecisionInboxPanel/>);await screen.findByText('return me');
  accept();
  await waitFor(()=>expect(screen.queryByText('return me')).toBeNull());
  expect(screen.getByRole('link',{name:'Watch decided image task'}).getAttribute('href')).toBe('/v2/console/images?image_task=17');
});

describe('H277 Decision Inbox advisory judge', () => {
  const task = { id: 31, title: 'Review transfer', kind: 'payment', risk_tier: 3, status: 'blocked' };
  const opinion = {
    score: 82, rationale: '<img src=x onerror=alert(1)> Check recipient.',
    flags: ['recipient_unverified', '<script>bad()</script>'], truncated: true,
    advisory: true, judge: { provider: 'ollama', model: 'qwen3', local: true }, at: '2026-09-27T12:00:00Z',
  };
  function queueFetch(read) {
    const fn = vi.fn(async url => ({ ok: true, status: 200,
      json: async () => String(url).includes('/autonomy/tasks?') ? read() : {} }));
    global.fetch = fn;
    return () => fn.mock.calls.filter(c => String(c[0]).includes('/autonomy/tasks?')).length;
  }
  async function mount() { await act(async () => { render(<DecisionInboxPanel />); }); }
  async function advance(ms) { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); }

  it.each(['deny', 'escalate'])('shows the smart %s verdict without a fabricated advisory risk score', async decision => {
    queueFetch(() => ({ tasks: [{ ...task, kind: 'toolrpc.terminal_run', judge: {
      decision, advisory: false, judge: { provider: 'lm-studio', model: 'guardian', local: true },
    } }] }));
    await mount();
    expect(screen.getByLabelText('Guardian terminal verdict')).toBeTruthy();
    expect(screen.getByText(decision === 'deny' ? /Guardian denied this command/ : /Guardian escalated this command/)).toBeTruthy();
    expect(screen.getByText(/lm-studio.*guardian.*local/)).toBeTruthy();
    expect(screen.queryByText(/Risk score/)).toBeNull();
    expect(screen.queryByText(/advisory only/)).toBeNull();
    expect(screen.getByText(/approval applies once/)).toBeTruthy();
    for (const title of ['accept', 'reject', 'defer', 'edit']) {
      expect(screen.getByTitle(title).disabled).toBe(false);
    }
  });

  it('names a file edit as a file edit in a guardian verdict', async () => {
    queueFetch(() => ({ tasks: [{ ...task, kind: 'toolrpc.file_write', judge: {
      decision: 'deny', advisory: false, judge: { provider: 'lm-studio', model: 'guardian', local: true },
    } }] }));
    await mount();
    expect(screen.getByLabelText('Guardian verdict on a file edit')).toBeTruthy();
    expect(screen.getByText(/Guardian denied this file edit · awaiting your decision/)).toBeTruthy();
    expect(screen.getByTitle('accept').disabled).toBe(false);
  });

  it('labels an opted-in pending terminal review as guardian work', async () => {
    queueFetch(() => ({ tasks: [{ ...task, kind: 'toolrpc.terminal_run', judge_pending: true, judge_mode: 'smart' }] }));
    await mount();
    expect(screen.getByText(/Guardian review pending/)).toBeTruthy();
    expect(screen.queryByText(/Advisory model opinion pending/)).toBeNull();
    expect(screen.getByTitle('accept').disabled).toBe(false);
  });

  it('renders an escaped, attributed risk opinion as advisory while keeping decisions available', async () => {
    queueFetch(() => ({ tasks: [{ ...task, judge: opinion }], judge: { configured: true, timeout: 20 } }));
    await mount();
    expect(screen.getByText(/advisory.*you decide/i)).toBeTruthy();
    expect(screen.getByText(/risk score.*82\/100/i)).toBeTruthy();
    expect(screen.getByText(/ollama.*qwen3.*local/i)).toBeTruthy();
    expect(screen.getByText(opinion.rationale)).toBeTruthy();
    expect(screen.getByText('recipient_unverified')).toBeTruthy();
    expect(screen.getByText('<script>bad()</script>')).toBeTruthy();
    expect(screen.getByText(/shortened/i)).toBeTruthy();
    expect(document.querySelector('#decision-inbox img, #decision-inbox script')).toBeNull();
    for (const title of ['accept', 'reject', 'defer', 'edit', 'dry-run preview']) {
      expect(screen.getByTitle(title).disabled).toBe(false);
    }
  });

  it('polls a pending card for a late opinion then stops once it arrives', async () => {
    vi.useFakeTimers();
    let ready = false;
    const calls = queueFetch(() => ({ tasks: [{ ...task, judge_pending: !ready, ...(ready ? { judge: opinion } : {}) }], judge: { configured: true, timeout: 1 } }));
    await mount();
    expect(screen.getByText(/advisory.*pending/i)).toBeTruthy();
    expect(screen.getByTitle('accept').disabled).toBe(false);
    ready = true;
    await advance(3000);
    expect(screen.getByText(opinion.rationale)).toBeTruthy();
    const done = calls();
    await advance(12000);
    expect(calls()).toBe(done);
  });

  it('does not poll merely because judge is configured or a task lacks an opinion', async () => {
    vi.useFakeTimers();
    const calls = queueFetch(() => ({ tasks: [task], judge: { configured: true, timeout: 1 } }));
    await mount();
    await advance(30000);
    expect(calls()).toBe(1);
    expect(screen.queryByText(/advisory.*pending/i)).toBeNull();
  });

  it('keeps a per-card wall deadline across unrelated refresh and still displays a later opinion', async () => {
    vi.useFakeTimers();
    let ready = false;
    const calls = queueFetch(() => ({ tasks: [{ ...task, judge_pending: !ready, ...(ready ? { judge: opinion } : {}) }], judge: { configured: true, timeout: 1 } }));
    await mount();
    await advance(18000);
    await act(async () => { window.dispatchEvent(new Event('nerva:image-proposed')); });
    await advance(6000);
    const expired = calls();
    await advance(30000);
    expect(calls()).toBe(expired);
    expect(screen.getByText(/advisory.*taking longer/i)).toBeTruthy();
    ready = true;
    await act(async () => { window.dispatchEvent(new Event('nerva:image-proposed')); });
    expect(screen.getByText(opinion.rationale)).toBeTruthy();
  });

  it('gives a newly arriving pending card its own budget after an earlier card expires', async () => {
    vi.useFakeTimers();
    let later = false;
    let ready = false;
    const calls = queueFetch(() => ({ tasks: [
      { ...task, judge_pending: true },
      ...(later ? [{ ...task, id: 32, title: 'Later transfer', judge_pending: !ready, ...(ready ? { judge: { ...opinion, rationale: 'Later opinion' } } : {}) }] : []),
    ], judge: { configured: true, timeout: 1 } }));
    await mount();
    await advance(24000);
    later = true;
    await act(async () => { window.dispatchEvent(new Event('nerva:image-proposed')); });
    const before = calls();
    ready = true;
    await advance(3000);
    expect(calls()).toBe(before + 1);
    expect(screen.getByText('Later opinion')).toBeTruthy();
    await advance(30000);
    expect(calls()).toBe(before + 1);
  });

  it('uses the default timeout when server metadata is missing and cleans up on unmount', async () => {
    vi.useFakeTimers();
    const calls = queueFetch(() => ({ tasks: [{ ...task, judge_pending: true }] }));
    await mount();
    await advance(24000);
    expect(calls()).toBeGreaterThan(1);
    cleanup();
    const stopped = calls();
    await advance(60000);
    expect(calls()).toBe(stopped);
  });

  it('never sends a judge read after a browser-delayed timer exceeds the wall cap', async () => {
    vi.useFakeTimers();
    const calls = queueFetch(() => ({ tasks: [{ ...task, judge_pending: true }], judge: { configured: true, timeout: 1 } }));
    await mount();
    vi.setSystemTime(Date.now() + 60000);
    await advance(3000);
    expect(calls()).toBe(1);
    expect(screen.getByText(/advisory.*taking longer/i)).toBeTruthy();
  });

  it('keeps approval payload unchanged despite a high-risk advisory opinion', async () => {
    const fn = mockFetch({ tasks: [{ ...task, judge: opinion, judge_pending: true }], judge: { configured: true, timeout: 1 } });
    await mount();
    accept();   // tier 3 money, no amount sent: the typed word

    await waitFor(() => expect(fn.mock.calls.some(c => c[0] === '/autonomy/tasks/31/decision'
      && c[1]?.method === 'POST' && c[1]?.body === '{"action":"accept"}')).toBe(true));
  });

  it('stops polling when pending clears without an opinion and resumes within the original budget', async () => {
    vi.useFakeTimers();
    let pending = true;
    const calls = queueFetch(() => ({ tasks: [{ ...task, judge_pending: pending }], judge: { configured: true, timeout: 1 } }));
    await mount();
    await advance(15000);
    pending = false;
    await act(async () => { window.dispatchEvent(new Event('nerva:image-proposed')); });
    const stopped = calls();
    await advance(3000);
    expect(calls()).toBe(stopped);
    pending = true;
    await act(async () => { window.dispatchEvent(new Event('nerva:image-proposed')); });
    await advance(6000);
    const expired = calls();
    await advance(30000);
    expect(calls()).toBe(expired);
    expect(screen.getByText(/advisory.*taking longer/i)).toBeTruthy();
  });
});

describe('H137 — ?card=<id> opens the inbox on that card', () => {
  afterEach(() => { history.replaceState(null, '', '/'); });
  it('reveals the eleventh actionable card through Show more', async () => {
    const fn = mockFetch({ tasks: Array.from({ length: 11 }, (_, i) =>
      ({ id: i + 1, title: `task ${i + 1}`, kind: 'x', status: 'blocked' })) });
    render(<DecisionInboxPanel />);
    await screen.findByText('task 1');
    expect(screen.queryByText('task 11')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show more decisions (1 remaining)' }));
    expect(await screen.findByText('task 11')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'All 11 decisions shown' }).disabled).toBe(true);
    expect(fn.mock.calls.some(([url]) => url === DOCKET_FEED_PATH)).toBe(true);
  });

  it('opens a linked card beyond the old 100-row feed limit without a false gone message', async () => {
    history.replaceState(null, '', '/v2/console/decision-inbox?card=150');
    const fn = mockFetch({ tasks: Array.from({ length: 150 }, (_, i) =>
      ({ id: i + 1, title: `task ${i + 1}`, kind: 'x', status: 'blocked' })) });
    const { container } = render(<DecisionInboxPanel />);
    await screen.findByText('task 150');
    expect(container.querySelector('[id^="decision-card-"]').id).toBe('decision-card-150');
    expect(screen.queryByText(/card #150 is no longer waiting/)).toBeNull();
    expect(fn.mock.calls.some(([url]) => url === DOCKET_FEED_PATH)).toBe(true);
  });

  it('puts the linked card first, outlined and scrolled into view; a decided one is said to be gone', async () => {
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = scrolled;
    history.replaceState(null, '', '/v2/console/decision-inbox?card=42');
    const tasks = Array.from({ length: 12 }, (_, i) => ({ id: i + 31, title: `task ${i + 31}`, kind: 'x', status: 'blocked' }));
    mockFetch({ tasks });
    const { container } = render(<DecisionInboxPanel />);
    await screen.findByText('task 42');
    const first = container.querySelector('[id^="decision-card-"]');
    expect(first.id).toBe('decision-card-42');
    expect(first.getAttribute('data-focused')).toBe('true');
    await waitFor(() => expect(scrolled).toHaveBeenCalled());
    cleanup();
    history.replaceState(null, '', '/v2/console/decision-inbox?card=99');
    mockFetch({ tasks });
    render(<DecisionInboxPanel />);
    expect(await screen.findByText(/card #99 is no longer waiting/)).toBeTruthy();
  });
});

/* Phase B (PHASE_B_PLAN.md §5.4): the Decision Inbox takes the docket's grading, so it is no way
   around it, and it decides only through api/decisions.ts (decisions-source.test.ts). */
describe('DecisionInboxPanel — graded like the docket', () => {
  afterEach(() => { history.replaceState(null, '', '/'); });
  const one = (task) => mockFetch({ tasks: [{ status: 'blocked', title: 'Graded', ...task }] });
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

  it('accepts a tier-0 request in one click', async () => {
    const fn = one({ id: 61, kind: 'read_logs', risk_tier: 0 });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('accept'));
    await waitFor(() => expect(posts(fn).map(([url, init]) => [url, init.body]))
      .toEqual([['/autonomy/tasks/61/decision', '{"action":"accept"}']]));
  });

  it.each([
    [2, 'comms.send', 'send'], [3, 'restart_service', 'restart'], [3, 'delete_file', 'delete'],
    [undefined, 'k', 'sign'], ['3', 'k', 'sign'],
  ])('types the phrase at tier %s (%s: "%s"); case matters and Enter never confirms', async (risk_tier, kind, phrase) => {
    const fn = one({ id: 62, kind, risk_tier });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('accept'));
    const box = screen.getByLabelText(`type ${phrase} to accept Graded`);
    const confirm = screen.getByRole('button', { name: 'confirm accept' });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(box, { target: { value: phrase.toUpperCase() } });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(box, { target: { value: phrase } });
    expect(confirm.disabled).toBe(false);
    fireEvent.keyDown(box, { key: 'Enter' });
    await settle();
    expect(posts(fn)).toHaveLength(0);
    fireEvent.click(confirm);
    await waitFor(() => expect(posts(fn)).toHaveLength(1));
  });

  it('types the amount, in digits, to approve money', async () => {
    const fn = one({ id: 64, kind: 'payment', risk_tier: 3, payload: { amount: 4200, currency: 'EUR' } });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('accept'));
    expect(screen.getByLabelText('type 4200 to accept Graded').getAttribute('placeholder')).toBe('4200');
    finishConfirmation('accept');
    await waitFor(() => expect(posts(fn)).toHaveLength(1));
  });

  it('asks a second step for Allow always, and none for Allow this session', async () => {
    const revision = 'b'.repeat(64);
    const fn = one({ id: 65, kind: 'toolrpc.terminal_run', risk_tier: 3, consent_offer: {
      revision, count: 3, choices: ['session', 'always', 'deny'],
      categories: [{ description: 'reviewed warning', permanent: true }] } });
    render(<DecisionInboxPanel />);
    await screen.findByText('reviewed warning');
    fireEvent.click(screen.getByRole('button', { name: 'Allow always' }));
    expect(posts(fn)).toHaveLength(0);
    expect(screen.getByText('a standing permission for 3 matching requests')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'confirm allow always' }));
    await waitFor(() => expect(posts(fn).map(([url, init]) => [url, JSON.parse(init.body)]))
      .toEqual([['/autonomy/tasks/65/consent', { choice: 'always', revision }]]));
  });

  it('keeps save & approve shut until the payload is a JSON object', async () => {
    one({ id: 66, kind: 'k', risk_tier: 1, payload: { a: 1 } });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('edit'));
    const ta = await screen.findByDisplayValue(/"a": 1/);
    for (const bad of ['{not json', '[1, 2]', '7']) {
      fireEvent.change(ta, { target: { value: bad } });
      expect(screen.getByText('save & approve').closest('button').disabled).toBe(true);
      expect(screen.getByText('the payload is not a JSON object yet')).toBeTruthy();
    }
    fireEvent.change(ta, { target: { value: '{"a": 2}' } });
    expect(screen.getByText('save & approve').closest('button').disabled).toBe(false);
  });

  it('says the hub\'s own words when it refuses a decision', async () => {
    global.fetch = vi.fn(async (url, init) => (init?.method === 'POST'
      ? { ok: false, status: 409, json: async () => ({ error: 'decision could not be applied' }) }
      : { ok: true, status: 200, json: async () => ({ tasks: [{ id: 67, title: 'Graded', kind: 'k', risk_tier: 1, status: 'blocked' }] }) }));
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('reject'));
    expect((await screen.findByRole('alert')).textContent).toBe('decision could not be applied');
  });

  it('sends nothing, and offers no request decision, while the demo sample is on — and says only that', async () => {
    history.replaceState(null, '', '/v2/console/decision-inbox?demo=1');
    const fn = mockFetch({ tasks: [{ id: 68, title: 'Demo time', kind: 'k', risk_tier: 0, status: 'blocked' }],
      groups: [] });
    render(<DecisionInboxPanel />);
    await screen.findByText('Demo time');
    for (const title of ['accept', 'reject', 'defer', 'edit']) expect(screen.getByTitle(title).disabled).toBe(true);
    const note = screen.getByRole('note').textContent;
    expect(note).toMatch(/^The demo sample is on: the requests in this queue and the skill changes further down cannot be decided here\./);
    expect(note).not.toMatch(/their buttons still decide/i);
    expect(note).not.toMatch(/no decision is sent/i);
    fireEvent.click(screen.getByTitle('accept'));
    await settle();
    expect(posts(fn)).toHaveLength(0);
  });

  // §1.4: every decision control is disabled in demo — the skill changes and batches this page
  // draws under the queue too (their approve and reject decide a card through /api/actions)
  it('disables the approve and reject of the skill changes and skill batches while the demo sample is on', async () => {
    history.replaceState(null, '', '/v2/console/decision-inbox?demo=1');
    const fn = vi.fn(async (url) => {
      const path = String(url);
      const body = path.includes('/api/skills/proposals') ? { proposals: [{ id: 'p1', skill: 'triage', origin: 'refine', card: 'c1', diff: '+ one' }] }
        : path.includes('/api/skills/batches') ? { batches: [{ id: 'b1', card: 'c2', operations: [{ name: 'a' }], skills: ['a'] }] }
          : { tasks: [], groups: [] };
      return { ok: true, status: 200, json: async () => body };
    });
    global.fetch = fn;
    render(<DecisionInboxPanel />);
    await screen.findByTestId('skill-change');
    await screen.findByTestId('skill-batch');
    for (const title of ['approve skill change', 'reject skill change', 'approve skill batch', 'reject skill batch']) {
      const button = screen.getByTitle(title);
      expect(button.disabled, title).toBe(true);
      fireEvent.click(button);
    }
    expect(screen.getByText(/these skill changes cannot be decided here/)).toBeTruthy();
    expect(screen.getByText(/these skill batches cannot be decided here/)).toBeTruthy();
    await settle();
    expect(posts(fn)).toHaveLength(0);
  });

  it('sends one decision per request at a time: a double click never adds a refusal after a success', async () => {
    let answered = 0;
    const fn = vi.fn(async (url, init) => {
      if (init?.method !== 'POST') return { ok: true, status: 200, json: async () => ({ tasks: [{ id: 69, title: 'Graded', kind: 'k', risk_tier: 1, status: 'blocked' }] }) };
      answered += 1;
      return answered === 1 ? { ok: true, status: 200, json: async () => ({ ok: true }) }
        : { ok: false, status: 409, json: async () => ({ error: 'decision could not be applied' }) };
    });
    global.fetch = fn;
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    const reject = screen.getByTitle('reject');
    fireEvent.click(reject);
    fireEvent.click(reject);                                            // before the first answer
    expect(reject.disabled).toBe(true);                                 // in flight: its controls wait
    await waitFor(() => expect(screen.getByTitle('reject').disabled).toBe(false));
    expect(posts(fn).map(([url, init]) => [url, init.body])).toEqual([['/autonomy/tasks/69/decision', '{"action":"reject"}']]);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('the second click of a double-click, or a held key, never decides — the next card may be under the pointer', async () => {
    const fn = one({ id: 70, kind: 'k', risk_tier: 1 });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('reject'), { detail: 2 });
    fireEvent.click(screen.getByTitle('defer'), { detail: 2 });
    fireEvent.click(screen.getByTitle('accept'));                      // tier 1: arms, focus on "confirm accept"
    const confirm = screen.getByRole('button', { name: 'confirm accept' });
    expect(document.activeElement).toBe(confirm);
    const held = new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true });
    confirm.dispatchEvent(held);
    expect(held.defaultPrevented).toBe(true);
    fireEvent.click(confirm, { detail: 2 });
    await settle();
    expect(posts(fn)).toHaveLength(0);
    fireEvent.click(confirm);
    await waitFor(() => expect(posts(fn).map(([url, init]) => [url, init.body])).toEqual([['/autonomy/tasks/70/decision', '{"action":"accept"}']]));
  });

  it('draws a group the client could not send back (no snapshot) as separate cards, with no "reject group"', async () => {
    mockFetch({ tasks: [41, 42].map(id => ({ id, title: 'Same governed task', kind: 'delete_file', status: 'blocked' })),
      groups: [{ id: 'task-group', leader_id: 41, count: 2, member_ids: [41, 42] }] });
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getAllByTitle('accept')).toHaveLength(2));
    expect(screen.queryByRole('button', { name: 'reject group' })).toBeNull();
  });

  it('types the amount an edit gives a tier-3 request: the edited request is money', async () => {
    one({ id: 71, kind: 'k', risk_tier: 3, payload: { a: 1 } });
    render(<DecisionInboxPanel />);
    await screen.findByText('Graded');
    fireEvent.click(screen.getByTitle('edit'));
    fireEvent.change(await screen.findByDisplayValue(/"a": 1/), { target: { value: '{"a": 1, "amount": 250}' } });
    fireEvent.click(screen.getByText('save & approve'));
    expect(screen.getByLabelText('type 250 to save and approve Graded').getAttribute('placeholder')).toBe('250');
  });
});
