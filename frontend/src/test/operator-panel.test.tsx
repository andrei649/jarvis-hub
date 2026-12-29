import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { apiGet, apiPost } from '../api/client';
import { OperatorPanel } from '../operator-panel';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

const post = vi.mocked(apiPost);
const get = vi.mocked(apiGet);

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  get.mockResolvedValue({ available: false });
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function desktopPreviewResponse(actions: Array<'read' | 'locate' | 'click' | 'type' | 'launch'>) {
  return {
    steps: actions.map((action) => {
      const mutating = action === 'click' || action === 'type' || action === 'launch';
      return { action, mutating, requires_approval: mutating, would_run: !mutating };
    }),
  };
}

function addDomain(domain = 'example.com') {
  fireEvent.change(screen.getByLabelText('Allowlisted domain'), { target: { value: domain } });
  fireEvent.click(screen.getByRole('button', { name: 'add domain' }));
}

function addBrowserStep(action: 'navigate' | 'extract' | 'click' | 'type' | 'submit', value: string, text = '') {
  fireEvent.change(screen.getByLabelText('Browser action'), { target: { value: action } });
  const label = action === 'navigate' ? 'Browser step URL' : 'Browser selector';
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
  if (action === 'type') {
    fireEvent.change(screen.getByLabelText('Browser type text'), { target: { value: text } });
  }
  fireEvent.click(screen.getByRole('button', { name: 'add browser step' }));
}

function addDesktopStep(action: 'read' | 'locate' | 'click' | 'type' | 'launch', value: string, text = '') {
  fireEvent.change(screen.getByLabelText('Desktop action'), { target: { value: action } });
  const labels = {
    read: 'Desktop query',
    locate: 'Desktop query',
    click: 'Desktop element name',
    type: 'Desktop element name',
    launch: 'Desktop app id',
  } as const;
  fireEvent.change(screen.getByLabelText(labels[action]), { target: { value } });
  if (action === 'type') {
    fireEvent.change(screen.getByLabelText('Desktop type text'), { target: { value: text } });
  }
  fireEvent.click(screen.getByRole('button', { name: 'add desktop step' }));
}

async function previewDesktop(steps = 1) {
  post.mockResolvedValueOnce(desktopPreviewResponse(
    Array.from({ length: steps }, (_, index) => index ? 'click' : 'read'),
  ));
  fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
  await waitFor(() => expect(screen.getByText('Preview only · nothing executed')).toBeTruthy());
}

describe('OperatorPanel browser policy dry run', () => {
  it('does not offer owner sessions when the owner-only projection rejects', async () => {
    get.mockImplementation(async (path) => {
      if (path === '/api/browser/sessions') throw new Error('admin token required');
      return { available: true };
    });
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/start');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement).disabled).toBe(false));
    expect((screen.getByRole('button', { name: 'Start fresh session with approval' }) as HTMLButtonElement).disabled).toBe(true);
    expect(post).not.toHaveBeenCalled();
  });

  it('refuses a stale ready button when the server reports uncertain cleanup', async () => {
    const states = [{ available: true }];
    get.mockImplementation(async (path) => (path === '/api/browser/status' && states.shift()) || { available: false });
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/path');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Run with approval' }));
    await waitFor(() => expect(screen.getByText('Browser execution unavailable')).toBeTruthy());
    expect(post).not.toHaveBeenCalled();
  });

  it('queues an exact plan through ToolRPC and links its durable approval task', async () => {
    get.mockResolvedValue({ available: true });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      status: 422, body: { ok: false, reason: 'approval_required', tool: 'browser_run', task_id: 87 },
    }));
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/path');
    addBrowserStep('click', '#go');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Run with approval' }));
    await waitFor(() => expect(screen.getByText(/Browser task 87 queued/)).toBeTruthy());
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      steps: [{ action: 'navigate', url: 'https://example.com/path' },
        { action: 'click', selector: '#go' }],
    } }, { accept: expect.any(Function) });
    expect((screen.getByRole('link', { name: 'Decision Inbox' }) as HTMLAnchorElement).getAttribute('href'))
      .toContain('#decision-inbox');
  });

  it('treats only a queued approval as the expected answer, never as a failed action', async () => {
    get.mockResolvedValue({ available: true });
    post.mockResolvedValueOnce({ ok: false, reason: 'approval_required', task_id: 88 });
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/path');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Run with approval' }));
    await waitFor(() => expect(screen.getByText(/Browser task 88 queued/)).toBeTruthy());
    const accept = post.mock.calls[0][2].accept;
    expect(accept(422, { reason: 'approval_required', task_id: 88 })).toBe(true);
    expect(accept(422, { reason: 'approval_required', task_id: 0 })).toBe(false);
    expect(accept(422, { reason: 'browser_unavailable' })).toBe(false);
    expect(accept(403, { reason: 'approval_required', task_id: 88 })).toBe(false);
  });

  it('queues a fresh session and a later grounded press as distinct approvals', async () => {
    const sid = 'a'.repeat(32);
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [{ id: sid, origin: 'https://example.com',
        generation: 1, refs: [{ ref: '@e1', role: 'button', name: 'Continue' }],
        active: false, expires_in: 60 }] }
      : { available: true });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 90 },
    })).mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 91 },
    }));
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/start');
    await waitFor(() => expect(screen.getByLabelText('Live fresh-profile session')).toBeTruthy());
    expect(get).toHaveBeenCalledWith('/api/browser/sessions', { admin: true });
    fireEvent.click(screen.getByRole('button', { name: 'Start fresh session with approval' }));
    await waitFor(() => expect(screen.getByText(/Browser task 90 queued/)).toBeTruthy());
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'start', steps: [{ action: 'navigate', url: 'https://example.com/start' },
        { action: 'snapshot' }],
    } }, { accept: expect.any(Function) });
    fireEvent.change(screen.getByLabelText('Session action'), { target: { value: 'press' } });
    fireEvent.change(screen.getByLabelText('Observed element'), { target: { value: '@e1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
    await waitFor(() => expect(screen.getByText(/Browser task 91 queued/)).toBeTruthy());
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action: 'press', ref: '@e1', key: 'Enter' }],
    } }, { accept: expect.any(Function) });
    fireEvent.click(screen.getByRole('button', { name: 'Close fresh session' }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      `/api/browser/sessions/${sid}/close`, {}, { admin: true }));
  });

  it('pauses only the selected session with its generation, refreshes state, and keeps close available', async () => {
    const first = '1'.repeat(32);
    const second = '2'.repeat(32);
    let sessions = [
      { id: first, origin: 'https://example.com', generation: 7, refs: [], active: false, paused: false, expires_in: 60 },
      { id: second, origin: 'https://example.org', generation: 4, refs: [], active: false, paused: false, expires_in: 60 },
    ];
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions } : { available: true });
    post.mockImplementation(async (path, body) => {
      if (path === `/api/browser/sessions/${first}/handoff`) {
        expect(body).toEqual({ paused: true, expected_generation: 7 });
        sessions = sessions.map((session) => session.id === first
          ? { ...session, paused: true, generation: 8 } : session);
        return { paused: true, generation: 8 };
      }
      return { ok: true };
    });
    render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByRole('button', { name: /Pause for handoff/ })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Pause for handoff/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      `/api/browser/sessions/${first}/handoff`, { paused: true, expected_generation: 7 }, { admin: true }));
    await waitFor(() => expect(screen.getByRole('button', { name: /Resume session/ })).toBeTruthy());
    expect((screen.getByRole('button', { name: 'Queue session action' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Close fresh session' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByRole('status', { name: 'session handoff status' }).textContent).toContain('Paused for handoff');
    fireEvent.change(screen.getByLabelText('Live fresh-profile session'), { target: { value: second } });
    expect(screen.getByRole('button', { name: /Pause for handoff/ })).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Queue session action' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('refreshes after a stale handoff conflict and resumes with the new generation', async () => {
    const sid = '3'.repeat(32);
    let session = { id: sid, origin: 'https://example.com', generation: 2,
      refs: [], active: false, paused: false, expires_in: 60 };
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [session] } : { available: true });
    let calls = 0;
    post.mockImplementation(async (path, body) => {
      if (path !== `/api/browser/sessions/${sid}/handoff`) return { ok: true };
      calls += 1;
      if (calls === 1) {
        expect(body).toEqual({ paused: true, expected_generation: 2 });
        session = { ...session, paused: true, generation: 3 };
        throw Object.assign(new Error('stale'), { status: 409, body: { error: 'stale_generation' } });
      }
      expect(body).toEqual({ paused: false, expected_generation: 3 });
      session = { ...session, paused: false, generation: 4 };
      return { paused: false, generation: 4 };
    });
    render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByRole('button', { name: /Pause for handoff/ })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Pause for handoff/ }));
    await waitFor(() => expect(screen.getByText(/Session busy or changed.*refresh/i)).toBeTruthy());
    await waitFor(() => expect(screen.getByRole('button', { name: /Resume session/ })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Resume session/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(
      `/api/browser/sessions/${sid}/handoff`, { paused: false, expected_generation: 3 }, { admin: true }));
    await waitFor(() => expect(screen.getByRole('button', { name: /Pause for handoff/ })).toBeTruthy());
    expect((screen.getByRole('button', { name: 'Queue session action' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByRole('status', { name: 'session handoff status' }).textContent).toMatch(/interactions still require approval/i);
  });

  it('never queues a ref chosen on a session that ended against the session replacing it', async () => {
    // Review of #1321: the 5 s poll replaced an ended session with the next one but kept
    // the chosen ref, so "click @e7" was queued against a session that never offered it
    // while the picker showed "Choose a current ref".
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const first = 'c'.repeat(32);
      const next = 'd'.repeat(32);
      let sessions = [{ id: first, origin: 'https://example.com', generation: 1,
        refs: [{ ref: '@e7', role: 'button', name: 'Pay' }], active: false, expires_in: 60 }];
      get.mockImplementation(async (path) => path === '/api/browser/sessions'
        ? { available: true, sessions } : { available: true });
      render(<OperatorPanel />);
      await waitFor(() => expect(screen.getByLabelText('Live fresh-profile session')).toBeTruthy());
      fireEvent.change(screen.getByLabelText('Session action'), { target: { value: 'click' } });
      fireEvent.change(screen.getByLabelText('Observed element'), { target: { value: '@e7' } });
      sessions = [{ id: next, origin: 'https://example.org', generation: 1,
        refs: [{ ref: '@e1', role: 'link', name: 'Home' }], active: false, expires_in: 60 }];
      await act(async () => { vi.advanceTimersByTime(5_100); });
      await waitFor(() => expect((screen.getByLabelText('Live fresh-profile session') as HTMLSelectElement)
        .value).toBe(next));
      expect((screen.getByLabelText('Observed element') as HTMLSelectElement).value).toBe('');
      fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
      await waitFor(() => expect(screen.getByText('Select a live element reference')).toBeTruthy());
      expect(post).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('queues console and image inventory as separate owner approved session reads', async () => {
    const sid = 'b'.repeat(32);
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [{ id: sid, origin: 'https://example.com',
        generation: 1, refs: [], active: false, expires_in: 60 }] }
      : { available: true });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 93 },
    })).mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 94 },
    }));
    render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByLabelText('Live fresh-profile session')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('Session action'), { target: { value: 'console' } });
    fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
    await waitFor(() => expect(screen.getByText(/Browser task 93 queued/)).toBeTruthy());
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action: 'console' }],
    } }, { accept: expect.any(Function) });
    fireEvent.change(screen.getByLabelText('Session action'), { target: { value: 'get_images' } });
    fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
    await waitFor(() => expect(screen.getByText(/Browser task 94 queued/)).toBeTruthy());
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action: 'get_images' }],
    } }, { accept: expect.any(Function) });
  });

  it('shows what the open page asks and queues the answer with its exact words for approval', async () => {
    const sid = 'd'.repeat(32);
    const asks = (dialog: unknown) => get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [{ id: sid, origin: 'https://example.com', generation: 1, refs: [],
        active: false, expires_in: 60, dialog }] } : { available: true });
    const queued = () => post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 96 },
    }));
    asks({ kind: 'prompt', message: '<b>Name</b> of the folder?', offered_text: 'New', message_truncated: false });
    const view = render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByLabelText('open page dialog').textContent).toContain('<b>Name</b> of the folder?'));
    fireEvent.change(screen.getByLabelText(/Your answer/), { target: { value: 'Bills' } });
    queued();
    fireEvent.click(screen.getByRole('button', { name: 'Ask to answer OK' }));
    await waitFor(() => expect(screen.getByText(/Browser task 96 queued/)).toBeTruthy());
    expect(post).toHaveBeenLastCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action: 'dialog', kind: 'prompt', message: '<b>Name</b> of the folder?',
        answer: 'accept', text: 'Bills' }],
    } }, { accept: expect.any(Function) });
    view.unmount();

    asks({ kind: 'confirm', message: 'x'.repeat(1_000), offered_text: '', message_truncated: true });
    render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByLabelText('open page dialog')).toBeTruthy());
    expect((screen.getByRole('button', { name: 'Ask to answer OK' }) as HTMLButtonElement).disabled).toBe(true);
    queued();
    fireEvent.click(screen.getByRole('button', { name: 'Ask to answer Cancel' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post).toHaveBeenLastCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action: 'dialog', kind: 'confirm', message: 'x'.repeat(1_000), answer: 'dismiss' }],
    } }, { accept: expect.any(Function) });
  });

  it.each([
    ['read_js', 'Expression to read', 'script'], ['execute_js', 'Script to run', 'script'],
    ['vision', 'Question about the visible page', 'question'],
  ])('queues %s with the words the owner wrote and shows what came of it', async (action, label, key) => {
    const sid = 'e'.repeat(32);
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [{ id: sid, origin: 'https://example.com', generation: 1, refs: [], active: false, expires_in: 60 }] }
      : path === '/api/browser/tasks/97' ? { found: true, status: 'done', ok: false, steps: 1, reason: 'browser_script_failed',
        detail: 'The script ended with an error.', error: 'Error: <i>no</i>',
        observations: [{ action, text: '<script>alert(1)</script>', truncated: true }] }
      : { available: true });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), { body: { reason: 'approval_required', task_id: 97 } }));
    render(<OperatorPanel />);
    await waitFor(() => expect(screen.getByLabelText('Live fresh-profile session')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('Session action'), { target: { value: action } });
    fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
    expect(screen.getByRole('alert').textContent).toMatch(/Enter a (script|question)/);
    fireEvent.change(screen.getByLabelText(label), { target: { value: 'document.title' } });
    fireEvent.click(screen.getByRole('button', { name: 'Queue session action' }));
    await waitFor(() => expect(screen.getByLabelText('browser observations').textContent).toContain('<script>alert(1)</script>'));
    expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
      mode: 'act', session_id: sid, steps: [{ action, [key]: 'document.title' }],
    } }, { accept: expect.any(Function) });
    expect(screen.getByLabelText('browser task outcome').textContent).toContain('The page said: Error: <i>no</i>');
  });

  it('asks for the answer and the script in Romanian on a Romanian page, and leaves the words of the page as they are', async () => {
    const sid = 'f'.repeat(32);
    get.mockImplementation(async (path) => path === '/api/browser/sessions'
      ? { available: true, sessions: [{ id: sid, origin: 'https://example.com', generation: 1, refs: [], active: false,
        expires_in: 60, dialog: { kind: 'confirm', message: 'Your answer', offered_text: '', message_truncated: false } }] }
      : { available: true });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), { body: { reason: 'approval_required', task_id: 98 } }));
    document.documentElement.lang = 'ro';
    try {
      render(<OperatorPanel />);
      const asked = await screen.findByLabelText('întrebarea deschisă a paginii');
      expect(asked.textContent).toContain('Pagina întreabă');
      expect(within(asked).getByText('Your answer')).toBeTruthy();
      fireEvent.change(screen.getByLabelText('Acțiunea sesiunii'), { target: { value: 'execute_js' } });
      expect(screen.getByRole('option', { name: 'rularea unui script' })).toBeTruthy();
      expect(screen.getByLabelText('Scriptul de rulat')).toBeTruthy();
      fireEvent.click(within(asked).getByRole('button', { name: 'Cere răspunsul Renunță' }));
      await waitFor(() => expect(post).toHaveBeenCalledWith('/api/toolrpc/call', { tool: 'browser_run', args: {
        mode: 'act', session_id: sid, steps: [{ action: 'dialog', kind: 'confirm', message: 'Your answer', answer: 'dismiss' }],
      } }, { accept: expect.any(Function) }));
    } finally { document.documentElement.lang = 'en'; }
  });

  it('renders only typed owner observations as escaped page text', async () => {
    get.mockImplementation(async (path) => path === '/api/browser/tasks/95'
      ? { found: true, status: 'done', ok: true, steps: 1,
        observations: [
          { action: 'console', records: [
            { level: 'log', text: '<script>alert(1)</script>', source_origin: 'https://example.com' },
            { level: 'error', text: 'Uncaught page failure', source_origin: '', stack: '/private/stack' },
          ], dropped: 2 },
          { action: 'get_images', images: [
            { alt: 'Owner image', source_url: 'https://example.com/a.png',
              frame_origin: 'https://example.com', width: 12, height: 14,
              fetchable: true, ref: '@e2' },
          ] },
          { action: 'console', records: [{ level: 'error', text: 'private',
            source_origin: 'file:///private' }], cookie: 'private-cookie' },
        ], trace: [{ result: { text: 'raw dump' } }] }
      : { available: true, sessions: [] });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 95 },
    }));
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/start');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Start fresh session with approval' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Start fresh session with approval' }));
    await waitFor(() => expect(screen.getByLabelText('browser observations')).toBeTruthy());
    const area = screen.getByLabelText('browser observations');
    expect(area.textContent).toContain('<script>alert(1)</script>');
    expect(area.querySelector('script')).toBeNull();
    expect(area.textContent).toContain('unknown origin · Uncaught page failure');
    expect(area.textContent).toContain('Owner image');
    expect(area.textContent).not.toContain('/private/stack');
    expect(area.textContent).not.toContain('private-cookie');
    expect(area.textContent).not.toContain('raw dump');
  });

  it('shows a later bounded task outcome without rendering page content', async () => {
    get.mockImplementation(async (path) => path === '/api/browser/tasks/92'
      ? { found: true, status: 'completed', ok: true, steps: 2,
        trace: [{ result: { text: 'untrusted page instructions' } }] }
      : { available: true, sessions: [] });
    post.mockRejectedValueOnce(Object.assign(new Error('422'), {
      body: { reason: 'approval_required', task_id: 92 },
    }));
    render(<OperatorPanel />);
    addBrowserStep('navigate', 'https://example.com/start');
    await waitFor(() => expect((screen.getByRole('button', { name: 'Start fresh session with approval' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Start fresh session with approval' }));
    await waitFor(() => expect(screen.getByLabelText('browser task outcome').textContent)
      .toContain('completed · 2 steps completed'));
    expect(get).toHaveBeenCalledWith('/api/browser/tasks/92', { admin: true });
    expect(screen.queryByText('untrusted page instructions')).toBeNull();
  });

  it('makes zero actuation calls on mount and explains the fail-closed boundary', () => {
    render(<OperatorPanel />);
    expect(post).not.toHaveBeenCalled();
    expect(screen.getByText(/empty allowlist is fail-closed/i)).toBeTruthy();
    expect(screen.getByText(/policy dry run/i)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Run with approval' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('offers only the structured safe browser actions', () => {
    render(<OperatorPanel />);
    const options = within(screen.getByLabelText('Browser action')).getAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['navigate', 'extract', 'click', 'type', 'submit']);
  });

  it('masks browser type drafts and never renders their raw text in preview results', async () => {
    const secret = 'browser-secret-token';
    post.mockResolvedValueOnce({
      steps: [{
        index: 0,
        action: 'type',
        kind: 'write',
        decision: 'approve',
        reason: 'approval_required',
        text: secret,
        result: { text: secret },
      }],
    });
    render(<OperatorPanel />);
    addDomain();
    fireEvent.change(screen.getByLabelText('Browser action'), { target: { value: 'type' } });
    fireEvent.change(screen.getByLabelText('Browser selector'), { target: { value: '#password' } });
    const draft = screen.getByLabelText('Browser type text') as HTMLInputElement;
    fireEvent.change(draft, { target: { value: secret } });

    expect(draft.type).toBe('password');
    expect(draft.autocomplete).toBe('off');
    expect(draft.getAttribute('spellcheck')).toBe('false');
    expect(draft.getAttribute('data-1p-ignore')).toBe('true');
    expect(draft.getAttribute('data-lpignore')).toBe('true');
    expect(draft.value).toBe(secret);
    expect(document.body.textContent).not.toContain(secret);

    fireEvent.click(screen.getByRole('button', { name: 'add browser step' }));
    expect((screen.getByLabelText('Browser type text') as HTMLInputElement).value).toBe('');
    expect(screen.getByText(`${secret.length} characters`)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    await waitFor(() => expect(screen.getByLabelText('browser preview result')).toBeTruthy());
    expect(document.body.textContent).not.toContain(secret);
  });

  it('posts the exact browser check and preview payloads with the user-token client', async () => {
    post
      .mockResolvedValueOnce({ allowed: true, reason: 'allowlisted' })
      .mockResolvedValueOnce({ steps: [
        { index: 0, action: 'navigate', kind: 'read', decision: 'run', reason: 'allowlisted' },
        { index: 1, action: 'extract', kind: 'read', decision: 'run', reason: 'allowlisted' },
        { index: 2, action: 'click', kind: 'write', decision: 'approve', reason: 'approval_required' },
        { index: 3, action: 'type', kind: 'write', decision: 'approve', reason: 'approval_required' },
        { index: 4, action: 'submit', kind: 'write', decision: 'approve', reason: 'approval_required' },
      ] });
    render(<OperatorPanel />);
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://example.com/home' } });
    addDomain('example.com');
    addBrowserStep('navigate', 'https://example.com/login');
    addBrowserStep('extract', '.title');
    addBrowserStep('click', '#save');
    addBrowserStep('type', '#password', 'do-not-render');
    addBrowserStep('submit', 'form');

    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/allowed · allowlisted/i));
    expect(post).toHaveBeenNthCalledWith(1, '/api/browser/check', {
      url: 'https://example.com/home',
      allowlist: ['example.com'],
    });

    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    await waitFor(() => expect(screen.getAllByText(/approval_required/).length).toBeGreaterThan(0));
    expect(post).toHaveBeenNthCalledWith(2, '/api/browser/plan/preview', {
      allowlist: ['example.com'],
      plan: [
        { action: 'navigate', url: 'https://example.com/login' },
        { action: 'extract', selector: '.title' },
        { action: 'click', selector: '#save' },
        { action: 'type', selector: '#password', text: 'do-not-render' },
        { action: 'submit', selector: 'form' },
      ],
    });
    expect(document.body.textContent).not.toContain('do-not-render');
    expect(screen.getAllByText('13 characters').length).toBeGreaterThan(0);
    expect(post.mock.calls.every((call) => call.length === 2)).toBe(true);
  });

  it('enforces allowlist count and domain caps in the handler', () => {
    render(<OperatorPanel />);
    addDomain('a'.repeat(253));
    expect(within(screen.getByLabelText('browser allowlist')).getAllByRole('listitem')).toHaveLength(1);

    fireEvent.change(screen.getByLabelText('Allowlisted domain'), { target: { value: 'b'.repeat(254) } });
    fireEvent.click(screen.getByRole('button', { name: 'add domain' }));
    expect(screen.getByRole('alert').textContent).toMatch(/253/);
    expect(within(screen.getByLabelText('browser allowlist')).getAllByRole('listitem')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'remove domain ' + 'a'.repeat(253) }));
    for (let index = 0; index < 20; index += 1) addDomain(`host${index}.example`);
    expect(within(screen.getByLabelText('browser allowlist')).getAllByRole('listitem')).toHaveLength(20);
    addDomain('overflow.example');
    expect(screen.getByRole('alert').textContent).toMatch(/20/);
  });

  it('enforces URL, selector, type-text, and plan count caps in handlers', async () => {
    render(<OperatorPanel />);
    addDomain();
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'u'.repeat(2000) } });
    post.mockResolvedValueOnce({ allowed: false, reason: 'invalid_url' });
    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'u'.repeat(2001) } });
    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    expect(post).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert').textContent).toMatch(/2,000/);

    addBrowserStep('click', 's'.repeat(512));
    expect(within(screen.getByLabelText('browser plan')).getAllByRole('listitem')).toHaveLength(1);
    addBrowserStep('click', 's'.repeat(513));
    expect(screen.getByRole('alert').textContent).toMatch(/512/);

    addBrowserStep('type', '#field', 'x'.repeat(4000));
    expect(screen.getByText('4000 characters')).toBeTruthy();
    addBrowserStep('type', '#field', 'x'.repeat(4001));
    expect(screen.getByRole('alert').textContent).toMatch(/4,000/);

    fireEvent.click(screen.getAllByRole('button', { name: /remove browser step/i })[0]);
    fireEvent.click(screen.getAllByRole('button', { name: /remove browser step/i })[0]);
    for (let index = 0; index < 20; index += 1) addBrowserStep('click', `#item-${index}`);
    expect(within(screen.getByLabelText('browser plan')).getAllByRole('listitem')).toHaveLength(20);
    addBrowserStep('click', '#overflow');
    expect(screen.getByRole('alert').textContent).toMatch(/20/);
  });

  it('caps backend browser reasons to 240 characters', async () => {
    const reason = 'r'.repeat(300);
    post
      .mockResolvedValueOnce({ allowed: false, reason })
      .mockResolvedValueOnce({ steps: [{ index: 0, action: 'click', decision: 'block', reason }] });
    render(<OperatorPanel />);
    addDomain();
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://example.com' } });
    addBrowserStep('click', '#save');

    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    await waitFor(() => expect(screen.getByText('r'.repeat(240))).toBeTruthy());
    expect(document.body.textContent).not.toContain(reason);
    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    await waitFor(() => expect(screen.getAllByText('r'.repeat(240))).toHaveLength(2));
    expect(document.body.textContent).not.toContain(reason);
  });

  it('invalidates policy-check evidence on URL or allowlist edits and ignores a late response', async () => {
    post.mockResolvedValue({ allowed: true, reason: 'allowlisted' });
    render(<OperatorPanel />);
    addDomain();
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://example.com' } });

    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    await waitFor(() => expect(screen.getByLabelText('browser check result')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://evil.example' } });
    expect(screen.queryByLabelText('browser check result')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    await waitFor(() => expect(screen.getByLabelText('browser check result')).toBeTruthy());
    addDomain('other.example');
    expect(screen.queryByLabelText('browser check result')).toBeNull();

    const late = deferred<unknown>();
    post.mockReset();
    post.mockReturnValueOnce(late.promise);
    fireEvent.click(screen.getByRole('button', { name: 'check policy' }));
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://changed.example' } });
    late.resolve({ allowed: true, reason: 'stale-allow' });
    await waitFor(() => expect((screen.getByRole('button', { name: 'check policy' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByLabelText('browser check result')).toBeNull();
  });

  it('invalidates browser preview evidence on allowlist or plan edits and ignores a late response', async () => {
    post.mockResolvedValue({ steps: [{ index: 0, action: 'click', kind: 'risky', decision: 'approve', reason: 'approval_required' }] });
    render(<OperatorPanel />);
    addDomain();
    addBrowserStep('click', '#save');

    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    await waitFor(() => expect(screen.getByLabelText('browser preview result')).toBeTruthy());
    addDomain('other.example');
    expect(screen.queryByLabelText('browser preview result')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    await waitFor(() => expect(screen.getByLabelText('browser preview result')).toBeTruthy());
    addBrowserStep('extract', '.title');
    expect(screen.queryByLabelText('browser preview result')).toBeNull();

    const late = deferred<unknown>();
    post.mockReset();
    post.mockReturnValueOnce(late.promise);
    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));
    fireEvent.click(screen.getByRole('button', { name: 'remove browser step 2' }));
    late.resolve({ steps: [
      { index: 0, action: 'click', kind: 'risky', decision: 'approve', reason: 'approval_required' },
      { index: 1, action: 'extract', kind: 'read', decision: 'run', reason: '' },
    ] });
    await waitFor(() => expect((screen.getByRole('button', { name: 'preview browser plan' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByLabelText('browser preview result')).toBeNull();
  });

  it.each([
    ['empty', { steps: [] }],
    ['wrong index', { steps: [{ index: 1, action: 'click', kind: 'risky', decision: 'approve', reason: '' }] }],
    ['wrong action', { steps: [{ index: 0, action: 'extract', kind: 'read', decision: 'run', reason: '' }] }],
    ['unknown decision', { steps: [{ index: 0, action: 'click', kind: 'risky', decision: 'maybe', reason: '' }] }],
  ])('rejects an %s browser preview response as unverified', async (_label, response) => {
    post.mockResolvedValueOnce(response);
    render(<OperatorPanel />);
    addDomain();
    addBrowserStep('click', '#save');
    fireEvent.click(screen.getByRole('button', { name: 'preview browser plan' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/invalid browser preview/i));
    expect(screen.queryByLabelText('browser preview result')).toBeNull();
  });
});

describe('OperatorPanel governed desktop', () => {
  it('states the default-off isolated-host and ToolRPC approval boundary', () => {
    render(<OperatorPanel />);
    expect(screen.getByText(/desktop actuation is default-off/i)).toBeTruthy();
    expect(screen.getByText(/explicitly enabled, isolated host/i)).toBeTruthy();
    expect(screen.getByText(/ToolRPC.*Decision Inbox/i)).toBeTruthy();
    expect(screen.getByText(/panel cannot approve/i)).toBeTruthy();
  });

  it('offers only the safe desktop subset and never renders typed text', () => {
    render(<OperatorPanel />);
    const options = within(screen.getByLabelText('Desktop action')).getAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['read', 'locate', 'list_windows', 'list_apps', 'click', 'type',
      'set_value', 'scroll', 'focus', 'focus_app', 'press a key', 'double_click', 'right_click', 'middle_click', 'drag', 'launch',
      'volume_set', 'volume_mute', 'brightness_set', 'media_playpause', 'media_next', 'media_prev', 'lock_screen', 'sleep_display']);
    addDesktopStep('type', 'Password', 'desktop-secret');
    expect(screen.getByText('14 characters')).toBeTruthy();
    expect(document.body.textContent).not.toContain('desktop-secret');
    expect(screen.queryByText(/observe/i)).toBeNull();
    expect(screen.queryByText(/screenshot/i)).toBeNull();
  });

  it('masks desktop type drafts and never renders their raw text in preview results', async () => {
    const secret = 'desktop-secret-token';
    post.mockResolvedValueOnce({
      steps: [{
        action: 'type',
        mutating: true,
        requires_approval: true,
        would_run: false,
        text: secret,
        result: { text: secret },
      }],
    });
    render(<OperatorPanel />);
    fireEvent.change(screen.getByLabelText('Desktop action'), { target: { value: 'type' } });
    fireEvent.change(screen.getByLabelText('Desktop element name'), { target: { value: 'Password' } });
    const draft = screen.getByLabelText('Desktop type text') as HTMLInputElement;
    fireEvent.change(draft, { target: { value: secret } });

    expect(draft.type).toBe('password');
    expect(draft.autocomplete).toBe('off');
    expect(draft.getAttribute('spellcheck')).toBe('false');
    expect(draft.getAttribute('data-1p-ignore')).toBe('true');
    expect(draft.getAttribute('data-lpignore')).toBe('true');
    expect(draft.value).toBe(secret);
    expect(document.body.textContent).not.toContain(secret);

    fireEvent.click(screen.getByRole('button', { name: 'add desktop step' }));
    expect((screen.getByLabelText('Desktop type text') as HTMLInputElement).value).toBe('');
    expect(screen.getByText(`${secret.length} characters`)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByLabelText('desktop preview result')).toBeTruthy());
    expect(document.body.textContent).not.toContain(secret);
  });

  it('enforces desktop argument and 20-step caps in handlers', () => {
    render(<OperatorPanel />);
    addDesktopStep('read', 'q'.repeat(512));
    addDesktopStep('read', 'q'.repeat(513));
    expect(screen.getByRole('alert').textContent).toMatch(/512/);
    addDesktopStep('type', 'Name', 'x'.repeat(4000));
    expect(screen.getByText('4000 characters')).toBeTruthy();
    addDesktopStep('type', 'Name', 'x'.repeat(4001));
    expect(screen.getByRole('alert').textContent).toMatch(/4,000/);

    for (const button of screen.getAllByRole('button', { name: /remove desktop step/i })) {
      fireEvent.click(button);
    }
    for (let index = 0; index < 20; index += 1) addDesktopStep('click', `Button ${index}`);
    expect(within(screen.getByLabelText('desktop plan')).getAllByRole('listitem')).toHaveLength(20);
    addDesktopStep('click', 'Overflow');
    expect(screen.getByRole('alert').textContent).toMatch(/20/);
  });

  it('stores a deep canonical preview snapshot and runs that snapshot without approval fields', async () => {
    post
      .mockResolvedValueOnce(desktopPreviewResponse(['read']))
      .mockResolvedValueOnce({ ok: true, ran: [{ action: 'read', status: 'ran', result: { text: 'safe result' } }] });
    render(<OperatorPanel />);
    addDesktopStep('read', '  Account total  ');
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(false));

    const previewBody = post.mock.calls[0][1] as { steps: Array<{ args: { query: string } }> };
    expect(previewBody).toEqual({ steps: [{ action: 'read', args: { query: 'Account total' } }] });
    previewBody.steps[0].args.query = 'tampered-after-request';
    fireEvent.change(screen.getByLabelText('Desktop query'), { target: { value: 'builder-only change' } });
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));

    await waitFor(() => expect(screen.getByText('Executed')).toBeTruthy());
    expect(post).toHaveBeenNthCalledWith(2, '/api/desktop/run', {
      steps: [{ action: 'read', args: { query: 'Account total' } }],
    });
    const serialized = JSON.stringify(post.mock.calls[1][1]);
    expect(serialized).not.toMatch(/approved|caller_approved|admin/i);
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('invalidates Run on plan edits and ignores a late preview response', async () => {
    const late = deferred<unknown>();
    post.mockReturnValueOnce(late.promise);
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    expect((screen.getByRole('button', { name: 'preview desktop plan' }) as HTMLButtonElement).disabled).toBe(true);

    addDesktopStep('click', 'Save');
    late.resolve({ steps: [{ action: 'read' }] });
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText('Preview only · nothing executed')).toBeNull();

    post.mockResolvedValueOnce(desktopPreviewResponse(['read', 'click']));
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'remove desktop step 2' }));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText('Preview only · nothing executed')).toBeNull();
  });

  it('rejects malformed and ok:false previews without unlocking Run', async () => {
    post
      .mockResolvedValueOnce({ raw: true })
      .mockResolvedValueOnce({ ok: false, reason: 'desktop_host_disabled', steps: [] })
      .mockResolvedValueOnce({ steps: [{ action: 'read', mutating: false }] });
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');

    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/invalid desktop preview/i));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/desktop_host_disabled/));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/invalid desktop preview/i));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it.each([
    ['queued', { ok: false, reason: 'approval_required', task_id: 'task-9' }, /Queued.*task-9.*Decision Inbox/i],
    ['blocked', { ok: false, reason: 'desktop_host_disabled', ran: [] }, /Blocked.*desktop_host_disabled/i],
    ['launcher setting to fill in', { ok: false, reason: 'desktop_app_launchers_not_set',
      detail: 'No program is set for editor. Name it in the admin setting desktop.app_launchers.' },
      /Blocked.*desktop_app_launchers_not_set.*admin setting desktop\.app_launchers/i],
    ['failed', { ok: false, reason: 'host_crashed', ran: [] }, /Failed.*host_crashed/i],
    ['executed', { ok: true, ran: [{ action: 'read', status: 'ran', result: { text: 'safe result' } }] }, /Executed/i],
  ] as const)('renders the %s outcome distinctly', async (_label, response, expected) => {
    post
      .mockResolvedValueOnce(desktopPreviewResponse(['read']))
      .mockResolvedValueOnce(response);
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    await previewDesktop();
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(expected));
  });

  it.each([
    [
      'a normalized-looking status',
      { ok: true, ran: [{ action: 'read', status: ' RAN ' }] },
      /Failed/i,
    ],
    [
      'a malformed extra returned entry',
      { ok: true, ran: [{ action: 'read', status: 'ran' }, null] },
      /Partial/i,
    ],
    [
      'a raw governance marker',
      { ok: false, blocked: true, ran: [] },
      /Blocked/i,
    ],
  ] as const)('classifies raw run evidence before rendering sanitization: %s', async (_label, response, expected) => {
    post
      .mockResolvedValueOnce(desktopPreviewResponse(['read']))
      .mockResolvedValueOnce(response);
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    await previewDesktop();
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));

    await waitFor(() => expect(screen.getByLabelText('desktop outcome').textContent).toMatch(expected));
  });

  it('renders partial per-step state with the exact no-retry warning and no typed result', async () => {
    post
      .mockResolvedValueOnce(desktopPreviewResponse(['read', 'type']))
      .mockResolvedValueOnce({
        ok: false,
        reason: 'kernel_refused',
        ran: [
          { action: 'read', status: 'ran', result: { text: 'safe observation', elements: [{ role: 'text', name: 'Total' }] } },
          { action: 'type', status: 'blocked', reason: 'approval_required', args: { text: 'typed-secret' }, result: { text: 'typed-secret' } },
        ],
      });
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    addDesktopStep('type', 'Password', 'draft-secret');
    await previewDesktop(2);
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));

    await waitFor(() => expect(screen.getByText('Do not retry the whole plan: some steps already ran')).toBeTruthy());
    expect(screen.getByText(/read · ran/)).toBeTruthy();
    expect(screen.getByText(/type · blocked · approval_required/)).toBeTruthy();
    expect(screen.getByText('safe observation')).toBeTruthy();
    expect(document.body.textContent).not.toContain('typed-secret');
    expect(document.body.textContent).not.toContain('draft-secret');
  });

  it.each([
    [
      'an extra 21st returned row',
      20,
      {
        ok: true,
        ran: [
          ...Array.from({ length: 20 }, (_, index) => ({ action: index ? 'click' : 'read', status: 'ran' })),
          { action: 'click', status: 'blocked' },
        ],
      },
    ],
    [
      'a ran row only beyond the display cap',
      20,
      {
        ok: false,
        ran: [
          ...Array.from({ length: 20 }, (_, index) => ({ action: index ? 'click' : 'read', status: 'failed' })),
          { action: 'click', status: 'ran' },
        ],
      },
    ],
    ['a missing action', 1, { ok: true, ran: [{ status: 'ran' }] }],
    ['a wrong action', 1, { ok: true, ran: [{ action: 'click', status: 'ran' }] }],
    [
      'actions in the wrong order',
      2,
      { ok: true, ran: [{ action: 'click', status: 'ran' }, { action: 'read', status: 'ran' }] },
    ],
  ])('fails closed with the no-retry warning for %s', async (_label, submittedCount, response) => {
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    for (let index = 1; index < submittedCount; index += 1) addDesktopStep('click', `Button ${index}`);
    await previewDesktop(submittedCount);
    post.mockResolvedValueOnce(response);
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));

    await waitFor(() => expect(screen.getByText('Partial')).toBeTruthy());
    expect(screen.getByText('Do not retry the whole plan: some steps already ran')).toBeTruthy();
  });

  it('shows an unknown submission outcome and consumes preview after Run rejection', async () => {
    const running = deferred<unknown>();
    post
      .mockResolvedValueOnce(desktopPreviewResponse(['read']))
      .mockReturnValueOnce(running.promise);
    render(<OperatorPanel />);
    addDesktopStep('read', 'summary');
    await previewDesktop();
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'preview desktop plan' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'add desktop step' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'remove desktop step 1' }) as HTMLButtonElement).disabled).toBe(true);
    running.reject(new Error(`POST /api/desktop/run -> 503 ${'E'.repeat(400)}`));

    await waitFor(() => expect(screen.getByText('Submission outcome unknown')).toBeTruthy());
    const unknown = screen.getByLabelText('desktop outcome');
    expect(within(unknown).getByText(/Decision Inbox/i)).toBeTruthy();
    expect(within(unknown).getByText('Do not resubmit until the prior attempt is checked')).toBeTruthy();
    const detail = within(unknown).getByLabelText('submission error detail');
    expect(detail.textContent).toMatch(/503/);
    expect(detail.textContent?.length).toBeLessThanOrEqual(240);
    expect(detail.textContent).not.toContain('E'.repeat(241));
    expect((screen.getByRole('button', { name: 'submit governed plan' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText('Preview only · nothing executed')).toBeNull();
    expect(screen.queryByText('Executed')).toBeNull();
  });
});

describe('OperatorPanel request errors', () => {
  it.each([
    ['browser check', 'check policy'],
    ['browser preview', 'preview browser plan'],
    ['desktop preview', 'preview desktop plan'],
  ] as const)('shows a bounded alert and clears stale success for %s rejection', async (_label, buttonName) => {
    render(<OperatorPanel />);
    addDomain();
    fireEvent.change(screen.getByLabelText('Browser URL'), { target: { value: 'https://example.com' } });
    addBrowserStep('click', '#save');
    addDesktopStep('read', 'summary');

    if (buttonName === 'check policy') {
      post.mockResolvedValueOnce({ allowed: true, reason: 'allowlisted' });
      fireEvent.click(screen.getByRole('button', { name: buttonName }));
      await waitFor(() => expect(screen.getByLabelText('browser check result')).toBeTruthy());
    } else if (buttonName === 'preview browser plan') {
      post.mockResolvedValueOnce({ steps: [{ index: 0, action: 'click', decision: 'block', reason: 'test' }] });
      fireEvent.click(screen.getByRole('button', { name: buttonName }));
      await waitFor(() => expect(screen.getByLabelText('browser preview result')).toBeTruthy());
    } else if (buttonName === 'preview desktop plan') {
      await previewDesktop();
    }
    post.mockRejectedValueOnce(new Error('E'.repeat(400)));
    fireEvent.click(screen.getByRole('button', { name: buttonName }));

    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    const alert = screen.getByRole('alert');
    expect(alert.textContent?.length).toBeLessThanOrEqual(240);
    expect(alert.textContent).not.toContain('E'.repeat(241));
    if (buttonName === 'check policy') expect(screen.queryByLabelText('browser check result')).toBeNull();
    if (buttonName === 'preview browser plan') expect(screen.queryByLabelText('browser preview result')).toBeNull();
    if (buttonName.startsWith('preview desktop')) {
      expect(screen.queryByText('Preview only · nothing executed')).toBeNull();
    }
  });
});
