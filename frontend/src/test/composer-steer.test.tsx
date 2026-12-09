import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from '../app';
import { InputBar } from '../cockpit';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({
  loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }),
}));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const AGENTS = [
  { id: 'jarvis', name: 'Jarvis', enabled: true, chat_routing: 'orchestrated', rosterSource: 'api' as const },
];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('Mid-turn composer Steer button (H395)', () => {
  it('keeps a correction readable but cannot move it to a replacement chat or another agent', () => {
    const discard = vi.fn();
    const held = [{id:1, text:'keep this private', agent:'jarvis', session:'chat', instance:'old',
      originTurn:1, samePrincipal:() => true, guidance:{}}];
    const bar = (agent: string, instance: string) => <InputBar onSubmit={vi.fn()} selectedTurn
      agent={agent} agents={AGENTS as any} recipientStatus="ready" sessionId="chat" draftInstance={instance}
      heldFollowups={held} onDiscardHeld={discard} t={{placeholder:'Message'}} lang="en"/>;
    const {rerender} = render(bar('jarvis','replacement'));
    const edit = () => document.querySelector('[data-edit-guidance]') as HTMLButtonElement;
    expect(screen.getByText('keep this private')).toBeTruthy();
    expect(edit().disabled).toBe(true);
    rerender(bar('frigga','old'));
    expect(edit().disabled).toBe(true);
    expect(discard).not.toHaveBeenCalled();
    rerender(bar('jarvis','old'));
    expect(edit().disabled).toBe(false);
  });

  it('shows Steer while a turn is active, calls onSteer, and clears the draft on success', async () => {
    const onSteer = vi.fn().mockResolvedValue(true);
    const onSubmit = vi.fn().mockReturnValue(true);

    const { rerender } = render(
      <InputBar
        onSubmit={onSubmit}
        onSteer={onSteer}
        turnActive={true}
        selectedTurn={true}
        recipientStatus="ready"
        agent="jarvis"
        agents={AGENTS as any}
        sessionId="sess_123"
        t={{ placeholder: 'Write to {agent}', transmit: 'Send' }}
        lang="en"
      />,
    );

    const textarea = screen.getByRole('textbox');
    expect(screen.queryByRole('button', { name: 'Steer' })).toBeNull();

    fireEvent.change(textarea, { target: { value: 'check src/core instead' } });
    const steerBtn = screen.getByRole('button', { name: 'Steer' });
    expect(steerBtn).toBeTruthy();

    fireEvent.click(steerBtn);
    await waitFor(() => expect(onSteer).toHaveBeenCalledWith('check src/core instead', expect.any(Function)));
    await waitFor(() => expect((textarea as HTMLTextAreaElement).value).toBe(''));
    expect(onSubmit).not.toHaveBeenCalled();

    // Slash commands do not show the plain-text Steer button.
    fireEvent.change(textarea, { target: { value: '/status' } });
    expect(screen.queryByRole('button', { name: 'Steer' })).toBeNull();

    // Once turnActive is false, Steer disappears.
    fireEvent.change(textarea, { target: { value: 'next question' } });
    rerender(
      <InputBar
        onSubmit={onSubmit}
        onSteer={onSteer}
        turnActive={false}
        selectedTurn={true}
        recipientStatus="ready"
        agent="jarvis"
        agents={AGENTS as any}
        sessionId="sess_123"
        t={{ placeholder: 'Write to {agent}', transmit: 'Send' }}
        lang="en"
      />,
    );
    expect(screen.queryByRole('button', { name: 'Steer' })).toBeNull();
  });

  it.each([
    ['unclaimed', { queue: 'one', consumed: 0 }, false, true],
    ['different turn', { queue: 'other', consumed: 2 }, false, true],
    ['invalid count', { queue: 'one', consumed: '1' }, false, true],
    ['older hub', undefined, false, true],
    ['confirmed', { queue: 'one', consumed: 1 }, false, false],
    ['end before receipt', { queue: 'one', consumed: 1 }, true, false],
    ['unconfirmed end before receipt', { queue: 'one', consumed: 0 }, true, true],
    ['lost receipt', { queue: 'one', consumed: 1 }, true, true],
    ['refused with draft intact', undefined, true, false],
    ['refused after editing', undefined, true, true],
  ] as const)('targets the live turn before session hydration and reconciles %s guidance', async (scenario, steering, late, keep) => {
    vi.stubGlobal('crypto', webcrypto);
    localStorage.clear();
    sessionStorage.clear();
    history.replaceState(null, '', '/v2/chat');

    const requests: Array<{ path: string; headers?: any; body?: any }> = [];
    let releaseStream: ((r: Response) => void) | null = null;
    let releaseMemory: ((r: Response) => void) | null = null;
    let acknowledge!: () => void;
    const gate = new Promise<void>(resolve => { acknowledge = resolve; });

    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        requests.push({ path, headers: init?.headers, body: init?.body });
        if (path === '/memory') {
          return new Promise<Response>((resolve) => {
            releaseMemory = resolve;
          });
        }
        if (path === '/chat/stream') {
          return new Promise<Response>((resolve) => {
            releaseStream = resolve;
          });
        }
        if (path === '/chat/steer') {
          await gate;
          if (scenario === 'lost receipt') throw new TypeError('connection lost');
          if (scenario.startsWith('refused')) return Response.json({ok:false, status:'no_active_turn'}, {status:404});
          return Response.json({ ok: true, status: 'queued', pending: 1, steering: { queue: 'one', position: 1 } });
        }
        return new Response(JSON.stringify({ configured: false, revision: '0', preferences: {} }), { status: 200 });
      }),
    );

    render(<App />);
    await screen.findByLabelText('Attach images');
    const composer = document.querySelector('[data-composer]') as HTMLTextAreaElement;
    expect(composer).toBeTruthy();

    fireEvent.change(composer, { target: { value: 'inspect runtime loop' } });
    fireEvent.keyDown(composer, { key: 'Enter', code: 'Enter' });

    await waitFor(() => expect(requests.some((r) => r.path === '/chat/stream')).toBe(true));
    const streamReq = requests.find((r) => r.path === '/chat/stream')!;
    const turnIdHeader = streamReq.headers?.['X-Nerva-Turn-Id'];
    expect(turnIdHeader).toMatch(/^[0-9a-f]{32}$/);

    fireEvent.change(composer, { target: { value: 'preserve budget cap' } });
    const steerBtn = await screen.findByRole('button', { name: 'Steer' });
    fireEvent.click(steerBtn);

    await waitFor(() => expect(requests.some((r) => r.path === '/chat/steer')).toBe(true));
    const steerReq = requests.find((r) => r.path === '/chat/steer')!;
    expect(JSON.parse(String(steerReq.body))).toEqual({
      message: 'preserve budget cap',
      turn_id: turnIdHeader,
    });
    const draft = scenario === 'refused with draft intact' ? 'preserve budget cap' : 'another private draft';
    fireEvent.change(composer, { target: { value: draft } });
    if (!late) {
      await act(async () => acknowledge());
      await screen.findByText('[Steer] preserve budget cap');
    }
    await act(async () => {
      const end = {type:'end', text:'Done', agent:'jarvis', session_id:'sess_real', session_instance:'instance-a', steering};
      releaseStream?.(new Response('data: ' + JSON.stringify(end) + '\n\n'));
    });
    if (late) await act(async () => acknowledge());
    await waitFor(() => expect(document.querySelector('[data-composer-steer]')).toBeNull());
    expect(composer.value).toBe(draft);
    const copy = document.querySelector('[data-held-guidance]');
    expect(!!copy).toBe(keep);
    if (copy) {
      expect(copy.textContent).toContain('preserve budget cap');
      expect(copy.textContent).toContain('sess_real');
      const edit = copy.querySelector('[data-edit-guidance]') as HTMLButtonElement;
      expect(edit.disabled).toBe(true);
      fireEvent.change(composer, {target: {value: ''}});
      expect(edit.disabled).toBe(false);
      fireEvent.click(edit);
      expect(composer.value).toBe('preserve budget cap');
      expect(document.querySelector('[data-held-guidance]')).toBeNull();
    }
    expect(requests.filter(r => r.path === '/chat/stream')).toHaveLength(1);
    await act(async () => releaseMemory?.(Response.json({ session: 'sess_real', turns: [] })));
  });
});
