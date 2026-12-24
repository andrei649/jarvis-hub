import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { TaskDrawer } from './panels/kanban/drawer';
import * as api from './panels/kanban/api';
import type { KanbanTaskDetail } from './panels/kanban/types';

vi.mock('./panels/kanban/api', () => ({ fetchTask: vi.fn(), fetchLog: vi.fn(), fetchRun: vi.fn(), inspectRun: vi.fn(), terminateRun: vi.fn(), reclaimTask: vi.fn(), reassignTask: vi.fn(), patchTask: vi.fn(), addComment: vi.fn(), uploadAttachment: vi.fn(), downloadAttachment: vi.fn(), deleteTask: vi.fn() }));
const detail: KanbanTaskDetail = {
  task: { id: 't_1', title: 'Inspect queue', status: 'triage', body: '**Goal:** diagnose', priority: 2, workspace_kind: 'dir', workspace_path: '/repo' },
  comments: [{ id: 2, author: 'owner', body: 'Existing note', created_at: 1 }], events: [{ id: 4, kind: 'status', payload: {status:'triage'}, created_at: 1 }],
  attachments: [{ id: 3, filename: 'proof.txt', size: 4 }], links: { parents: [], children: [] }, runs: [],
};
beforeEach(() => {
  vi.mocked(api.fetchTask).mockResolvedValue(detail);
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals(); });
const props = { slug: 'alpha', id: 't_1', columns: ['triage','ready','running'], profiles: [], onOpen: vi.fn(), onClose: vi.fn(), onChanged: vi.fn() };

describe('Kanban task drawer', () => {
  it('renders task markdown through the shared safe renderer', async () => {
    render(<TaskDrawer {...props} />);
    expect(await screen.findByText('Goal:')).toBeTruthy();
    expect(screen.queryByText('**Goal:** diagnose')).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Child results' })).toBeNull();
  });

  it('shows full child outputs and opens the matching task', async () => {
    const fullSummary = 'Inspected every line of the ledger. '.repeat(8) + 'Final quantity 147.';
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail, child_results: [
      { id: 'alpha', title: 'Check receipts', status: 'done', result: 'Balance **325**.', latest_summary: 'Reconciled' },
      { id: 'beta', title: 'Count stock', status: 'done', assignee: 'Ultron', result: null, latest_summary: fullSummary },
      { id: 'gamma', title: 'Draft report', status: 'running' },
    ] });
    render(<TaskDrawer {...props} />);
    const receipts = within(await screen.findByRole('article', { name: 'Check receipts' }));
    expect(receipts.getByText('325').tagName).toBe('STRONG');
    expect(receipts.queryByText('Reconciled')).toBeNull();
    const stock = within(screen.getByRole('article', { name: 'Count stock' }));
    expect(stock.getByText(/Assigned to Ultron/)).toBeTruthy();
    expect(stock.getByText(fullSummary)).toBeTruthy();
    expect(stock.getByText('Latest run summary')).toBeTruthy();
    fireEvent.click(stock.getByRole('button', { name: 'Count stock' }));
    expect(props.onOpen).toHaveBeenCalledWith('beta');
    const pending = screen.getByRole('article', { name: 'Draft report' });
    expect(pending.textContent).toMatch(/running/i);
    expect(pending.textContent).not.toContain('147');
  });

  it('discusses only completed outputs by board and task ID without changing a task', async () => {
    const onDiscussResult = vi.fn();
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail,
      task: { ...detail.task, status: 'done', result: 'Private **result**' },
      child_results: [
        { id: 'child-result', title: 'Done result', status: 'done', result: 'Child secret' },
        { id: 'child-summary', title: 'Done summary', status: 'done', latest_summary: 'Summary secret' },
        { id: 'unfinished', title: 'Running result', status: 'running', result: 'Draft secret' },
        { id: 'empty', title: 'Empty result', status: 'done', result: '  ' },
      ],
    });
    render(<TaskDrawer {...props} onDiscussResult={onDiscussResult} />);
    const buttons = await screen.findAllByRole('button', { name: 'Discuss result in Chat' });
    expect(buttons).toHaveLength(3);
    fireEvent.click(buttons[0]);
    fireEvent.click(within(screen.getByRole('article', { name: 'Done result' })).getByRole('button', { name: 'Discuss result in Chat' }));
    fireEvent.click(within(screen.getByRole('article', { name: 'Done summary' })).getByRole('button', { name: 'Discuss result in Chat' }));
    expect(onDiscussResult.mock.calls).toEqual([
      [{ board: 'alpha', taskId: 't_1' }],
      [{ board: 'alpha', taskId: 'child-result' }],
      [{ board: 'alpha', taskId: 'child-summary' }],
    ]);
    expect(within(screen.getByRole('article', { name: 'Running result' })).queryByRole('button', { name: 'Discuss result in Chat' })).toBeNull();
    expect(within(screen.getByRole('article', { name: 'Empty result' })).queryByRole('button', { name: 'Discuss result in Chat' })).toBeNull();
    expect(api.patchTask).not.toHaveBeenCalled();
    expect(api.addComment).not.toHaveBeenCalled();
  });

  it('offers no discussion without completed output and labels the action in Romanian', async () => {
    const language = document.documentElement.lang;
    document.documentElement.lang = 'ro';
    try {
      const onDiscussResult = vi.fn();
      vi.mocked(api.fetchTask).mockResolvedValue({ ...detail, task: { ...detail.task, status: 'done', latest_summary: '  ' } });
      const view = render(<TaskDrawer {...props} onDiscussResult={onDiscussResult} />);
      await screen.findByRole('dialog', { name: 'Detalii sarcină' });
      expect(screen.queryByRole('button', { name: 'Discută rezultatul în Chat' })).toBeNull();
      vi.mocked(api.fetchTask).mockResolvedValue({ ...detail, task: { ...detail.task, status: 'done', latest_summary: 'Final' } });
      view.rerender(<TaskDrawer {...props} id="t_2" onDiscussResult={onDiscussResult} />);
      fireEvent.click(await screen.findByRole('button', { name: 'Discută rezultatul în Chat' }));
      expect(onDiscussResult).toHaveBeenCalledWith({ board: 'alpha', taskId: 't_2' });
    } finally {
      document.documentElement.lang = language;
    }
  });

  it('posts a body-only comment and refreshes the detail', async () => {
    vi.mocked(api.addComment).mockResolvedValue({ok:true});
    render(<TaskDrawer {...props} />);
    const dialog = await screen.findByRole('dialog', { name: 'Task details' });
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Comments' }));
    expect(within(dialog).getByText('Existing note')).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText('Comment'), { target: { value: 'New note' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Post comment' }));
    await waitFor(() => expect(api.addComment).toHaveBeenCalledWith('alpha', 't_1', 'New note'));
    await waitFor(() => expect(api.fetchTask).toHaveBeenCalledTimes(2));
  });

  it('shows the blocking reason and sends an explicitly chosen reply with the rendered maximum event ID', async () => {
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail,
      task: { ...detail.task, status: 'blocked' }, events: [
        { id: 8, kind: 'blocked', payload: { reason: 'Need the owner\'s ship date' }, created_at: 1 },
        { id: 12, kind: 'commented', payload: { author: 'worker' }, created_at: 2 },
      ],
    });
    vi.mocked(api.addComment).mockResolvedValue({ ok: true, status: 'triage' });
    render(<TaskDrawer {...props} />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Comments' }));
    expect(screen.getByText(/Need the owner's ship date/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'Ship on Friday.' } });
    expect(api.addComment).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Reply and resume' }));
    await waitFor(() => expect(api.addComment).toHaveBeenCalledWith('alpha', 't_1', 'Ship on Friday.', 12));
    expect(await screen.findByText('Reply recorded. Task is now triage.')).toBeTruthy();
  });

  it('keeps the answer after 409 and requires refresh and review before another resume attempt', async () => {
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail,
      task: { ...detail.task, status: 'blocked' },
      events: [{ id: 9, kind: 'blocked', payload: { reason: 'Choose a route' }, created_at: 1 }],
    });
    vi.mocked(api.addComment).mockRejectedValue(Object.assign(new Error('stale'), { status: 409 }));
    render(<TaskDrawer {...props} />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Comments' }));
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'Use the north route.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Reply and resume' }));
    expect(await screen.findByText(/Task changed or this reply was already handled/)).toBeTruthy();
    expect((screen.getByLabelText('Comment') as HTMLTextAreaElement).value).toBe('Use the north route.');
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh task' }));
    await waitFor(() => expect(api.fetchTask).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Review current wait' }));
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(false);
    expect(api.addComment).toHaveBeenCalledTimes(1);
  });

  it('does not retarget a drafted answer when polling observes a newer event', async () => {
    const first = { ...detail, task: { ...detail.task, status: 'blocked' },
      events: [{ id: 9, kind: 'blocked', payload: { reason: 'First question' }, created_at: 1 }] };
    const later = { ...first, events: [...first.events, { id: 10, kind: 'blocked', payload: { reason: 'Different question' }, created_at: 2 }] };
    vi.mocked(api.fetchTask).mockResolvedValue(first);
    const intervals = vi.spyOn(window, 'setInterval');
    render(<TaskDrawer {...props} />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Comments' }));
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'Answer to first question' } });
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(false);
    vi.mocked(api.fetchTask).mockResolvedValue(later);
    const poll = intervals.mock.calls.find(([, delay]) => delay === 30_000)?.[0];
    intervals.mockRestore();
    if (!poll) throw new Error('Expected the task refresh interval');
    await act(async () => { poll(); });
    expect(await screen.findByText(/Different question/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: 'Review current wait' }).hasAttribute('disabled')).toBe(true);
    expect((screen.getByLabelText('Comment') as HTMLTextAreaElement).value).toBe('Answer to first question');
    expect(api.addComment).not.toHaveBeenCalled();
  });

  it('disables resume without a complete event context or for answers over 2000 UTF-8 bytes', async () => {
    const blocked = { ...detail, task: { ...detail.task, status: 'blocked' },
      events: [{ id: 9, kind: 'blocked', payload: { reason: 'Provide a date' }, created_at: 1 }] };
    vi.mocked(api.fetchTask).mockResolvedValue({ ...blocked, events: [] });
    const view = render(<TaskDrawer {...props} />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Comments' }));
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'Friday' } });
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(true);
    expect(api.addComment).not.toHaveBeenCalled();
    view.unmount();
    vi.mocked(api.fetchTask).mockResolvedValue({ ...blocked, task: { ...blocked.task, id: 't_2' } });
    render(<TaskDrawer {...props} id="t_2" />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Comments' }));
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'é'.repeat(1001) } });
    expect(screen.getByText(/at most 2,000 UTF-8 bytes/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reply and resume' }).hasAttribute('disabled')).toBe(true);
    expect(api.addComment).not.toHaveBeenCalled();
  });

  it('uploads a file and downloads by attachment ID, never stored_path', async () => {
    vi.mocked(api.uploadAttachment).mockResolvedValue({attachment:{id:5}});
    vi.mocked(api.downloadAttachment).mockResolvedValue(new Blob(['proof']));
    vi.stubGlobal('URL', { ...URL, createObjectURL: vi.fn(() => 'blob:test'), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<TaskDrawer {...props} />);
    await screen.findByText('proof.txt');
    fireEvent.change(screen.getByLabelText('Upload attachment'), { target: { files: [new File(['new'], 'new.txt')] } });
    await waitFor(() => expect(api.uploadAttachment).toHaveBeenCalledWith('alpha', 't_1', expect.any(File)));
    fireEvent.click(screen.getByRole('button', { name: 'Download proof.txt' }));
    await waitFor(() => expect(api.downloadAttachment).toHaveBeenCalledWith('alpha', 3));
  });

  it('prepares a project comment on its chosen board and posts only after review', async () => {
    const ref = {path:'Inbox/Model (2).md',title:'Model',view:'robot'};
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json({ok:true,projects:[ref]}))
      .mockResolvedValueOnce(Response.json({ok:true,...ref,summary:'Blue shell.',project:{version:1,view:'robot'}})));
    vi.mocked(api.addComment).mockResolvedValue({ok:true});
    const view = render(<TaskDrawer {...props}/>);
    fireEvent.click(await screen.findByRole('tab',{name:'Comments'}));
    const field = await screen.findByLabelText('Comment') as HTMLTextAreaElement;
    fireEvent.change(field, {target:{value:'Please review.'}});
    fireEvent.click(screen.getByRole('button',{name:'Link a saved 3D project'}));
    fireEvent.click(await screen.findByRole('button',{name:'Add to comment'}));
    await waitFor(() => expect(field.value).toContain('Please review.\n\n[Open saved 3D project](/os/?project=Inbox%2FModel%20%282%29.md)\nBlue shell.'));
    const draft = field.value;
    expect(api.addComment).not.toHaveBeenCalled();
    view.rerender(<TaskDrawer {...props} slug="second-board"/>);
    fireEvent.click(await screen.findByRole('tab',{name:'Comments'}));
    expect((await screen.findByLabelText('Comment') as HTMLTextAreaElement).value).toBe('');
    view.rerender(<TaskDrawer {...props}/>);
    fireEvent.click(await screen.findByRole('tab',{name:'Comments'}));
    expect((await screen.findByLabelText('Comment') as HTMLTextAreaElement).value).toBe(draft);
    fireEvent.click(screen.getByRole('button',{name:'Post comment'}));
    await waitFor(() => expect(api.addComment).toHaveBeenCalledWith('alpha','t_1',draft));
  });

  it('rolls back a refused status edit and shows the server refusal', async () => {
    vi.mocked(api.patchTask).mockRejectedValue(new Error('workflow refused'));
    render(<TaskDrawer {...props} />);
    const status = await screen.findByLabelText('Status');
    fireEvent.change(status, { target: { value: 'ready' } });
    expect((await screen.findByRole('alert')).textContent).toContain('workflow refused');
    expect((screen.getByLabelText('Status') as HTMLSelectElement).value).toBe('triage');
  });

  it('labels unavailable worker controls instead of claiming success', async () => {
    render(<TaskDrawer {...props} />);
    expect(await screen.findByText('Inspect queue')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /recover interrupted run/i })).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Log' })).toBeNull();
    expect(api.fetchLog).not.toHaveBeenCalled();
  });

  it('shows durable interruption followed by a completed retry and no raw log request', async () => {
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail, task: { ...detail.task, status: 'done' }, runs: [
      { id: 11, profile: 'frigga', status: 'nerva_worker_interrupted', outcome: 'nerva_worker_interrupted', error: 'queue execution ended', metadata: { retry_status: 'ready' }, started_at: 100, ended_at: 110 },
      { id: 12, profile: 'frigga', status: 'done', outcome: 'completed', summary: 'Calculation finished', started_at: 120, ended_at: 130 },
    ] });
    render(<TaskDrawer {...props} />);
    const history = await screen.findByRole('tab', { name: 'Worker history' });
    expect(history.getAttribute('aria-selected')).toBe('true');
    expect(screen.getByText(/Attempt 1.*frigga/)).toBeTruthy();
    expect(screen.getByText(/Status: Interrupted/)).toBeTruthy();
    expect(screen.getByText('queue execution ended')).toBeTruthy();
    expect(screen.getByText('Interrupted; next state: ready.')).toBeTruthy();
    expect(screen.getByText(/Attempt 2.*Latest.*frigga/)).toBeTruthy();
    expect(screen.getByText('Status: done · Outcome: Completed')).toBeTruthy();
    expect(screen.getByText('Calculation finished')).toBeTruthy();
    expect(screen.getAllByText(/Started .* · Ended /)).toHaveLength(2);
    expect(api.fetchLog).not.toHaveBeenCalled();
  });

  it('sends exact native run identity and shows the held review result', async () => {
    const running = { ...detail, task: { ...detail.task, status: 'running', current_run_id: 22, recoverable_run_id: 22 }, runs: [
      { id: 21, status: 'nerva_worker_interrupted', outcome: 'nerva_worker_interrupted', ended_at: 100 },
      { id: 22, status: 'running', outcome: null, started_at: 200, ended_at: null },
    ] } satisfies KanbanTaskDetail;
    const held = { ...running, task: { ...running.task, status: 'blocked', current_run_id: null, recoverable_run_id: null }, runs: [
      running.runs[0], { ...running.runs[1], status: 'reclaimed', outcome: 'reclaimed', ended_at: 300, summary: 'Held for review' },
    ] } satisfies KanbanTaskDetail;
    vi.mocked(api.fetchTask).mockResolvedValueOnce(running).mockResolvedValue(held);
    vi.mocked(api.reclaimTask).mockResolvedValue({ok:true, status:'recovered'});
    render(<TaskDrawer {...props} />);
    const button = await screen.findByRole('button', { name: 'Check and recover interrupted run' });
    fireEvent.change(screen.getByLabelText('Worker action reason'), { target: { value: 'owner review' } });
    fireEvent.click(button);
    await waitFor(() => expect(api.reclaimTask).toHaveBeenCalledWith('alpha', 't_1', 22, 'owner review'));
    expect(await screen.findByText('Interrupted run recovered; task held for review.')).toBeTruthy();
    expect(screen.getByText('Held for review')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Check and recover interrupted run' })).toBeNull();
  });

  it('keeps legacy and stale run records read only', async () => {
    vi.mocked(api.fetchTask).mockResolvedValue({ ...detail, task: { ...detail.task, status: 'running', current_run_id: 31, recoverable_run_id: 30,
      diagnostics: [{ kind: 'stale_worker', severity: 'warning', title: 'Worker stale', detail: 'No heartbeat', count: 1, last_seen_at: 100, data: {}, actions: [{ kind: 'reclaim', label: 'Reclaim worker' }] }],
    }, runs: [
      { id: 30, status: 'running', started_at: 100, ended_at: null },
      { id: 31, status: 'running', started_at: 200, ended_at: null },
    ] });
    render(<TaskDrawer {...props} />);
    expect(await screen.findByText(/Attempt 2.*Latest/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Check and recover interrupted run' })).toBeNull();
    expect((screen.getByRole('button', { name: 'Reclaim worker · unavailable' }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.reclaimTask).not.toHaveBeenCalled();
  });

  it('does not claim a held task when the worker result was already saved', async () => {
    const running = { ...detail, task: { ...detail.task, status: 'running', current_run_id: 50, recoverable_run_id: 50 }, runs: [
      { id: 50, status: 'running', started_at: 100, ended_at: null },
    ] } satisfies KanbanTaskDetail;
    const done = { ...running, task: { ...running.task, status: 'done', current_run_id: null, recoverable_run_id: null }, runs: [
      { id: 50, status: 'done', outcome: 'completed', summary: 'Saved result', started_at: 100, ended_at: 200 },
    ] } satisfies KanbanTaskDetail;
    vi.mocked(api.fetchTask).mockResolvedValueOnce(running).mockResolvedValue(done);
    vi.mocked(api.reclaimTask).mockResolvedValue({ok:true, status:'board_effect_preserved'});
    render(<TaskDrawer {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Check and recover interrupted run'}));
    expect(await screen.findByText('Worker result was already saved; history refreshed.')).toBeTruthy();
    expect(screen.getByText('Saved result')).toBeTruthy();
    expect(screen.queryByText(/task held for review/i)).toBeNull();
  });

  it('loads task log on demand and inspects or terminates an active run', async () => {
    vi.mocked(api.fetchTask).mockResolvedValue({
      ...detail,
      task: { ...detail.task, status: 'running', current_run_id: 77, recoverable_run_id: 77 },
      runs: [{ id: 77, profile: 'jarvis', status: 'running', started_at: 100, ended_at: null }],
    });
    vi.mocked(api.fetchLog).mockResolvedValue({ exists: true, content: '[run #77] profile=jarvis state=running' });
    vi.mocked(api.inspectRun).mockResolvedValue({ run_id: 77, alive: true, state: 'running', detail: 'in-process Nerva worker active' });
    vi.mocked(api.terminateRun).mockResolvedValue({ ok: true, status: 'stopped' });

    render(<TaskDrawer {...props} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Task log' }));
    expect(await screen.findByText('[run #77] profile=jarvis state=running')).toBeTruthy();
    expect(api.fetchLog).toHaveBeenCalledWith('alpha', 't_1');

    fireEvent.click(screen.getByRole('button', { name: 'Inspect run' }));
    expect(await screen.findByText(/in-process Nerva worker active/)).toBeTruthy();
    expect(api.inspectRun).toHaveBeenCalledWith('alpha', 77);

    fireEvent.change(screen.getByLabelText('Worker action reason'), { target: { value: 'owner stop' } });
    fireEvent.click(screen.getByRole('button', { name: 'Terminate run' }));
    await waitFor(() => expect(api.terminateRun).toHaveBeenCalledWith('alpha', 77, 'owner stop'));
    expect(await screen.findByText('Run #77 ended. The task waits for you: unblock it to let it go on.')).toBeTruthy();
  });

  it('stops the worker of the run on screen before it gives the task to another agent', async () => {
    const running = {
      ...detail,
      task: { ...detail.task, assignee: 'jarvis', status: 'running', current_run_id: 77, recoverable_run_id: 77,
        diagnostics: [{ kind: 'repeated_crashes', severity: 'error', title: 'Keeps crashing', detail: '', count: 2,
          first_seen_at: 1, last_seen_at: 1, data: {},
          actions: [{ kind: 'reassign', label: 'Reassign to different profile', payload: { reclaim_first: true }, suggested: false }] }] },
      runs: [{ id: 77, profile: 'jarvis', status: 'running', started_at: 100, ended_at: null }],
    } as unknown as KanbanTaskDetail;
    vi.mocked(api.fetchTask).mockResolvedValue(running);
    vi.mocked(api.reassignTask).mockRejectedValueOnce(new Error('A worker is on this card.'))
      .mockResolvedValue({ ok: true, task_id: 't_1', assignee: 'reviewer', reclaimed_run_id: 77 });
    render(<TaskDrawer {...props} knownAssignees={[{ name: 'reviewer', on_disk: true, counts: {} }]} />);
    // Nobody to give it to yet: the offer of the diagnostic says so, and there is no stop button.
    expect((await screen.findByRole('button', { name: /Reassign to different profile/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Stop the worker and reassign' })).toBeNull();

    fireEvent.change(screen.getByLabelText('Assign profile'), { target: { value: 'reviewer' } });
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('A worker is on this card.'));
    expect(vi.mocked(api.reassignTask).mock.calls[0][2]).toEqual({ profile: 'reviewer' });
    expect((screen.getByRole('button', { name: /Reassign to different profile/ }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Stop the worker and reassign' }));
    expect(await screen.findByText('Reassigned to reviewer. Run #77 was ended; unblock the task to let it go on.')).toBeTruthy();
    expect(vi.mocked(api.reassignTask).mock.calls[1]).toEqual(
      ['alpha', 't_1', { profile: 'reviewer', reclaim_first: true, expected_run_id: 77 }]);
  });

  it('distinguishes a waiting decision task before joining and renders owner-joined provenance in activity', async () => {
    vi.mocked(api.fetchTask).mockResolvedValueOnce({
      ...detail,
      task: { ...detail.task, status: 'blocked', block_kind: 'needs_input' },
      events: [{ id: 14, kind: 'blocked', payload: { reason: 'Confirm target schema' }, created_at: 1 }],
    }).mockResolvedValue({
      ...detail,
      task: { ...detail.task, status: 'ready', block_kind: 'needs_input' },
      events: [
        { id: 14, kind: 'blocked', payload: { reason: 'Confirm target schema' }, created_at: 1 },
        { id: 15, kind: 'unblocked', payload: { status: 'ready', mode: 'owner_joined', joined_by: 'owner', replied_to_event: 14 }, created_at: 2 },
        { id: 16, kind: 'unblocked', payload: { status: 'ready' }, created_at: 3 },
      ],
    });
    vi.mocked(api.addComment).mockResolvedValue({ ok: true, status: 'ready' });

    render(<TaskDrawer {...props} />);
    expect(await screen.findByText(/Decision needed · Unattended execution paused for owner input/)).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: 'Comments' }));
    fireEvent.change(screen.getByLabelText('Comment'), { target: { value: 'Use schema v2.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Reply and resume' }));
    await waitFor(() => expect(api.addComment).toHaveBeenCalledWith('alpha', 't_1', 'Use schema v2.', 14));

    fireEvent.click(await screen.findByRole('tab', { name: 'Activity' }));
    expect(await screen.findByText(/Owner joined \(owner\) → ready/)).toBeTruthy();
    expect(screen.getByText(/Unblocked → ready/)).toBeTruthy();
  });
});

