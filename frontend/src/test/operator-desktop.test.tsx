/* H307, H539, H612 — on the Operator page: a drag, a key and a scroll can be planned with the window they are held
   to and the grant they need, and the owner takes the desktop and hands it back. */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api/client', () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

import { apiGet, apiPost } from '../api/client';
import { DesktopHoldBar } from '../operator-desktop';
import { OperatorPanel } from '../operator-panel';

const get = vi.mocked(apiGet);
const post = vi.mocked(apiPost);
const idle = { state: 'idle', running: false, step: 0, steps: 0, action: '', window: '' };

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  get.mockResolvedValue({ available: false });
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

const choose = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const add = () => fireEvent.click(screen.getByRole('button', { name: 'add desktop step' }));
const allow = () => fireEvent.click(screen.getByRole('checkbox', { name: /front of the screen/ }));

describe('a step on the Operator page', () => {
  it('submits a drag, a key and a scroll exactly as they are shown, each with its own grant', async () => {
    render(<OperatorPanel />);
    choose('Desktop action', 'drag');
    choose('Desktop element name', 'Card');
    choose('Desktop drop target', 'Tray');
    choose('Only in window', 'Note');
    add();
    expect(screen.getByRole('alert').textContent).toMatch(/Tick the box/);
    allow();
    add();
    choose('Desktop action', 'key');
    expect((screen.getByRole('checkbox', { name: /front of the screen/ }) as HTMLInputElement).checked).toBe(false);
    choose('Desktop keys', 'ctrl+s');
    allow();
    add();
    choose('Desktop action', 'scroll');
    choose('Desktop element name', 'List');
    choose('Scroll direction', 'up');
    choose('Scroll notches', '5');
    add();
    const plan = within(screen.getByLabelText('desktop plan')).getAllByRole('listitem').map((one) => one.textContent);
    expect(plan[0]).toContain('drag · Card · → Tray · in window Note · takes the front of the screen');
    expect(plan[1]).toContain('key · ctrl+s · in window Note · takes the front of the screen');
    expect(plan[2]).toContain('scroll · List · up 5 · in window Note');

    const steps = [
      { action: 'drag', args: { name: 'Card', to: 'Tray', window: 'Note', foreground: true } },
      { action: 'key', args: { chord: 'ctrl+s', window: 'Note', foreground: true } },
      { action: 'scroll', args: { name: 'List', direction: 'up', notches: 5, window: 'Note' } },
    ];
    post.mockResolvedValueOnce({ steps: steps.map(({ action }) => ({ action, mutating: true, requires_approval: true, would_run: false })) });
    post.mockResolvedValueOnce({ ok: false, reason: 'human_control', detail: 'The owner has the desktop now.', ran: [] });
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByText('Preview only · nothing executed')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));
    await waitFor(() => expect(screen.getByText('Blocked · human_control')).toBeTruthy());
    expect(screen.getByText('The owner has the desktop now.')).toBeTruthy();
    expect(post).toHaveBeenLastCalledWith('/api/desktop/run', { steps });
  });

  it('submits a volume, the sound and the lock with nothing beside what they need', async () => {
    render(<OperatorPanel />);
    choose('Desktop action', 'volume_set');
    expect(screen.queryByLabelText('Desktop element name')).toBeNull();
    expect(screen.queryByLabelText('Only in window')).toBeNull();
    expect(screen.queryByRole('checkbox', { name: /front of the screen/ })).toBeNull();
    expect(screen.getByText(/Only Windows has it/)).toBeTruthy();
    choose('Level in percent', '');
    add();
    expect(screen.getByRole('alert').textContent).toMatch(/outside the governed action contract/);
    choose('Level in percent', '30');
    add();
    choose('Desktop action', 'volume_mute');
    choose('Sound', 'on');
    add();
    choose('Desktop action', 'lock_screen');
    add();
    const plan = within(screen.getByLabelText('desktop plan')).getAllByRole('listitem').map((one) => one.textContent);
    expect(plan[0]).toContain('volume_set · 30%');
    expect(plan[1]).toContain('volume_mute · sound on');
    expect(plan[2]).toContain('lock_screen');

    const steps = [
      { action: 'volume_set', args: { level: 30 } }, { action: 'volume_mute', args: { on: false } }, { action: 'lock_screen', args: {} },
    ];
    post.mockResolvedValueOnce({ steps: steps.map(({ action }) => ({ action, mutating: true, requires_approval: true, would_run: false })) });
    post.mockResolvedValueOnce({ ok: false, reason: 'approval_required', task_id: 7 });
    fireEvent.click(screen.getByRole('button', { name: 'preview desktop plan' }));
    await waitFor(() => expect(screen.getByText('Preview only · nothing executed')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'submit governed plan' }));
    await waitFor(() => expect(screen.getByText(/Queued · task 7/)).toBeTruthy());
    expect(post).toHaveBeenLastCalledWith('/api/desktop/run', { steps });
  });

  it('lists what is open without asking for a name', () => {
    render(<OperatorPanel />);
    choose('Desktop action', 'list_windows');
    expect(screen.queryByLabelText('Desktop element name')).toBeNull();
    expect(screen.queryByRole('checkbox', { name: /front of the screen/ })).toBeNull();
    add();
    expect(within(screen.getByLabelText('desktop plan')).getByRole('listitem').textContent).toContain('list_windows');
  });
});

describe('who has the desktop', () => {
  it('says which step is going on, is taken by the owner and handed back', async () => {
    get.mockResolvedValue({ ...idle, state: 'agent', running: true, step: 2, steps: 3, action: 'drag', window: 'Note' });
    render(<DesktopHoldBar />);
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('step 2 of 3 · drag · Note'));
    post.mockResolvedValueOnce({ ok: true, released: true, ...idle, state: 'human' });
    fireEvent.click(screen.getByRole('button', { name: 'Take control of the desktop' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/You have the desktop/));
    expect(post).toHaveBeenLastCalledWith('/api/desktop/takeover', {}, { admin: true });
    post.mockResolvedValueOnce({ ok: true, ...idle });
    fireEvent.click(screen.getByRole('button', { name: 'Hand the desktop back' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/Nobody/));
    expect(post).toHaveBeenLastCalledWith('/api/desktop/handback', {}, { admin: true });
  });

  it('is not told by an answer that was on its way before the owner took over', async () => {
    vi.useFakeTimers();
    get.mockResolvedValueOnce({ ...idle, state: 'agent', running: true, step: 1, steps: 1 });
    render(<DesktopHoldBar />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    let late!: (value: unknown) => void;
    get.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    post.mockResolvedValueOnce({ ...idle, state: 'human' });
    fireEvent.click(screen.getByRole('button', { name: 'Take control of the desktop' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { late({ ...idle, state: 'agent', running: true, step: 1, steps: 1 }); });
    expect(screen.getByRole('status').textContent).toMatch(/You have the desktop/);
  });

  it('says so when the hub does not confirm, and shows nothing to somebody who may not see it', async () => {
    get.mockResolvedValue(idle);
    const page = render(<DesktopHoldBar />);
    await waitFor(() => expect(screen.getByRole('status')).toBeTruthy());
    post.mockRejectedValueOnce(new Error('503'));
    fireEvent.click(screen.getByRole('button', { name: 'Take control of the desktop' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Stop all agents/));
    expect(screen.getByRole('status').textContent).toMatch(/Nobody/);
    page.unmount();
    get.mockRejectedValue(new Error('403'));
    render(<DesktopHoldBar />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByRole('button')).toBeNull();
  });
});
