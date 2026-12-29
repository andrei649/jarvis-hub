// @ts-nocheck
/* H487 — requests that wait as tool cards are decided in the Decision Inbox, and an answer
   that was silence is never shown as a refusal. fetch is mocked, as in the neighbours. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { DecisionInboxPanel } from '../gap';
import { ToolCardsInbox, answerLine, expiryLine, toolCards, wholeText } from '../panels/tool-cards';
import { Markdown } from '../markdown';

beforeEach(() => { try { localStorage.clear(); localStorage.setItem('jarvis.adminToken', 'admin'); } catch { /* ignore */ } });
afterEach(() => cleanup());

const card = { ref: '0123456789ab', store: 'card', source: 'mcp', tool: 'mcp.sampling', agent: 'mcp:notes',
  title: 'wants a completion', tier: 2, scope: ['prompt: hello', 'max_tokens: 40'], scope_partial: null,
  review_elsewhere: null, expires_at: null, response: null };
const response = (answer, more = {}) => ({ answer, by: 'user', surface: 'web', reason: null, at: null, owner: true, ...more });

function hub(answer) {
  const fn = vi.fn(async (url, init) => ({ ok: true, status: 200, json: async () => (
    init?.method === 'POST' ? { ok: true, action: { response: answer } } : { tool_cards: [card] }) }));
  global.fetch = fn;
  return fn;
}
const posts = (fn) => fn.mock.calls.filter(([, init]) => init?.method === 'POST');

describe('the Decision Inbox shows tool cards', () => {
  it('lists what is asked and does not say all clear while one waits', async () => {
    global.fetch = vi.fn(async (url) => ({ ok: true, status: 200, json: async () => (
      String(url).includes('/autonomy/approvals') ? { tool_cards: [card], answered: [] } : { tasks: [] }) }));
    render(<DecisionInboxPanel />);
    await waitFor(() => expect(screen.getByText('prompt: hello')).toBeTruthy());
    expect(screen.getByText('mcp:notes')).toBeTruthy();
    expect(screen.queryByText(/all clear/)).toBeNull();
  });
});

describe('ToolCardsInbox', () => {
  it('approves only after the typed confirmation, for that card', async () => {
    const fn = hub(response('approved'));
    render(<ToolCardsInbox reply={{ tool_cards: [card] }} />);
    fireEvent.click(screen.getByRole('button', { name: 'approve 0123456789ab' }));
    expect(posts(fn)).toHaveLength(0);
    fireEvent.change(screen.getByLabelText('type APPROVE to approve 0123456789ab'), { target: { value: 'APPROVE' } });
    fireEvent.click(screen.getByText('confirm approve'));
    await waitFor(() => expect(posts(fn)).toHaveLength(1));
    const [url, init] = posts(fn)[0];
    expect(String(url)).toContain('/api/actions/0123456789ab/decide');
    expect(JSON.parse(init.body)).toEqual({ approved: true });
  });

  it('denies with the owner’s reason and says what the hub recorded', async () => {
    const fn = hub(response('rejected', { reason: 'not my notes' }));
    render(<ToolCardsInbox reply={{ tool_cards: [card] }} />);
    fireEvent.change(screen.getByLabelText('reason for 0123456789ab'), { target: { value: ' not my notes ' } });
    fireEvent.click(screen.getByRole('button', { name: 'deny 0123456789ab' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('denied'));
    expect(JSON.parse(posts(fn)[0][1].body)).toEqual({ approved: false, reason: 'not my notes' });
  });

  it('says a card expired when it did, even after pressing approve', async () => {
    hub(response('expired', { surface: null }));
    render(<ToolCardsInbox reply={{ tool_cards: [{ ...card, tier: 0 }] }} />);
    fireEvent.click(screen.getByRole('button', { name: 'approve 0123456789ab' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('expired without an answer'));
  });

  it('approves a request the hub sent masked only after the owner read it whole', async () => {
    const secret = 'sk-' + 'A1b2C3d4'.repeat(6);
    const fn = vi.fn(async (url, init) => ({ ok: true, status: 200, json: async () => (init?.method === 'POST'
      ? { ok: true, action: { response: response('approved') } }
      : { actions: [{ id: 'other', args: { prompt: 'not this' } }, { id: card.ref, args: { prompt: secret + '\u3164' } }] }) }));
    global.fetch = fn;
    render(<ToolCardsInbox reply={{ tool_cards: [{ ...card, tier: 0, scope: ['prompt: [REDACTED]'], scope_partial: 'it holds something that looks secret' }] }} />);
    expect(screen.queryByRole('button', { name: /^approve / })).toBeNull();
    expect(screen.queryByText(new RegExp(secret))).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'show 0123456789ab whole' }));
    await waitFor(() => expect(screen.getByTestId('whole-request').textContent).toContain(`"prompt": "${secret}\\u3164"`));
    expect(String(fn.mock.calls[0][0])).toContain('/api/actions/pending');
    fireEvent.click(screen.getByRole('button', { name: 'approve 0123456789ab' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('approved'));
    expect(posts(fn)).toHaveLength(1);
  });

  it('still offers no approval when the whole request could not be read', async () => {
    const partial = { tool_cards: [{ ...card, scope_partial: 'it is too long to show here' }] };
    const gone = vi.fn();
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ actions: [] }) }));
    render(<ToolCardsInbox reply={partial} onDecided={gone} />);
    fireEvent.click(screen.getByRole('button', { name: 'show 0123456789ab whole' }));
    await waitFor(() => expect(gone).toHaveBeenCalled());
    global.fetch = vi.fn(async () => { throw new Error('down'); });
    fireEvent.click(screen.getByRole('button', { name: 'show 0123456789ab whole' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('could not be read'));
    expect(screen.queryByRole('button', { name: /^approve / })).toBeNull();
  });

  it('leaves a request with a form of its own to that form', () => {
    render(<ToolCardsInbox reply={{ tool_cards: [{ ...card, review_elsewhere: 'fill in its form', scope_partial: 'long' }] }} />);
    expect(screen.queryByRole('button', { name: /^(approve|show) / })).toBeNull();
    expect(screen.getByRole('button', { name: /^deny / })).toBeTruthy();
  });

  it('writes what a screen would hide as its escape, and leaves ordinary letters alone', () => {
    expect(wholeText({ a: 'ș 漢 \u202e\u200b\ufe0f\u{e0101}' })).toBe('{\n  "a": "ș 漢 \\u202e\\u200b\\ufe0f\\udb40\\udd01"\n}');
  });

  it('decides nothing while the demo sample is on', () => {
    const fn = hub(response('approved'));
    render(<ToolCardsInbox reply={{ tool_cards: [card] }} demo />);
    fireEvent.click(screen.getByRole('button', { name: 'deny 0123456789ab' }));
    expect(posts(fn)).toHaveLength(0);
  });

  it('tells a no, silence and a withdrawal apart, and tolerates a hub that sends less', () => {
    expect(new Set(['rejected', 'expired', 'withdrawn'].map((answer) => answerLine({ answer }))).size).toBe(3);
    expect(answerLine({ answer: 'expired' })).not.toContain('denied');
    expect(expiryLine(null)).toContain('does not run until you answer');
    expect(expiryLine('2026-01-01T00:00:00Z')).toContain('unanswered, it does not run');
    expect(toolCards(null)).toEqual([]);
    expect(toolCards({ tool_cards: [{ ref: 'x', source: 'review' }, null] })).toEqual([]);
  });
});

describe('a request answered with /approve in the desktop chat', () => {
  it('shows a command’s own Markdown as text, whole and wrapped', () => {
    // The shape approval_commands.literal sends (test_h065_chat_approvals.py).
    const line = '  command: curl [https://good.example/a](https://evil.example/x) *a* `id` __b__ <b>c</b>';
    const { container } = render(<Markdown breaks text={'```request\n' + line + '\nApprove exactly this, once: /approve 1 abc123\n```'} />);
    expect(container.querySelector('a, strong, em, b')).toBeNull();
    expect(container.querySelector('pre.md-wrap code').textContent.split('\n')[0]).toBe(line);
  });
});
