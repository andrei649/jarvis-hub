import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';

import {WorkshopBoardTasks} from '../workshop-studio/WorkshopBoardTasks';
import type {WorkshopCard} from '../workshop-studio/types';

const sampleCard: WorkshopCard = {
  id: 'card-1',
  title: 'Architecture Brief',
  kind: 'markdown',
  col_span: 1,
  pinned: false,
  comments: [],
  versions: [{version: 1, content: 'Old content', author: 'owner', summary: 'init', created_at: 1}],
};

beforeEach(() => {
  localStorage.setItem('hud.user_token', 'owner-f54');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe('F54 WorkshopBoardTasks editable execution plans', () => {
  it('creates a plan-first task, reorders/disables/annotates steps, saves, and runs the plan', async () => {
    const calls: {method: string; url: string; body: any}[] = [];
    let currentTask: any = null;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({method, url, body});

        if (method === 'GET' && url.endsWith('/api/workshop/boards/b-1/tasks')) {
          return new Response(JSON.stringify({ok: true, tasks: currentTask ? [currentTask] : []}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'POST' && url.endsWith('/api/workshop/boards/b-1/tasks')) {
          currentTask = {
            id: 12,
            board_id: 'b-1',
            card_id: 'card-1',
            instruction: body.instruction,
            mode: body.mode,
            status: 'awaiting_plan_approval',
            plan_revision: 1,
            approved_plan_revision: null,
            steps: [
              {
                step_id: 'step-1',
                title: 'Inspect current card',
                description: 'Review baseline',
                enabled: true,
                note: '',
                status: 'pending',
              },
              {
                step_id: 'step-2',
                title: 'Draft KPI update',
                description: 'Add Q4 ARR numbers',
                enabled: true,
                note: '',
                status: 'pending',
              },
              {
                step_id: 'step-3',
                title: 'Add scratchpad',
                description: 'Optional scratch',
                enabled: true,
                note: '',
                status: 'pending',
              },
            ],
            plan: [
              {title: 'Generate local draft', status: 'pending'},
              {title: 'Review and approve card change', status: 'pending'},
            ],
            context: {
              base_version: 1,
              base_content: 'Old content',
              source_receipt: {sources: [], comment_ids: [], prompt_sha256: 'abc'},
            },
            result: null,
          };
          return new Response(JSON.stringify({ok: true, task: currentTask}), {
            status: 201,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'PUT' && url.endsWith('/api/workshop/boards/b-1/tasks/12/plan')) {
          currentTask = {
            ...currentTask,
            plan_revision: body.expected_revision + 1,
            steps: body.steps.map((s: any) => ({
              ...s,
              status: s.enabled ? 'pending' : 'skipped',
            })),
          };
          return new Response(JSON.stringify({ok: true, task: currentTask}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        if (method === 'POST' && url.endsWith('/api/workshop/boards/b-1/tasks/12/execute')) {
          currentTask = {
            ...currentTask,
            status: 'done',
            approved_plan_revision: body.expected_revision,
            steps: currentTask.steps.map((s: any) => ({
              ...s,
              status: s.enabled ? 'completed' : 'skipped',
            })),
            result: {
              content: 'Updated content',
              author: 'workshop:strict-local',
              source_receipt: {models: [{model: 'qwen-local'}]},
            },
          };
          return new Response(JSON.stringify({ok: true, task: currentTask}), {
            status: 200,
            headers: {'Content-Type': 'application/json'},
          });
        }
        return new Response(JSON.stringify({ok: true}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }),
    );

    render(<WorkshopBoardTasks boardId="b-1" cards={[sampleCard]} lang="en" onApplied={() => {}} />);
    await screen.findByText('No board tasks yet.');

    fireEvent.click(screen.getByLabelText('Plan before running'));
    fireEvent.change(screen.getByLabelText('Task instruction'), {
      target: {value: '1. Inspect; 2. Draft KPI update; 3. Add scratchpad'},
    });
    fireEvent.click(screen.getByRole('button', {name: 'Create execution plan'}));

    const region = await screen.findByRole('region', {name: 'Execution plan editor #12'});
    expect(region).toBeTruthy();

    // Move step #2 up to #1, disable step #3, add steering note on new step #1
    fireEvent.click(screen.getByRole('button', {name: 'Move up #2'}));
    fireEvent.click(screen.getByLabelText('Include step #3'));
    fireEvent.change(screen.getByLabelText('Steering note #1'), {
      target: {value: 'Use RON with 2 decimals'},
    });

    fireEvent.click(screen.getByRole('button', {name: 'Save plan'}));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'PUT' && c.url.endsWith('/tasks/12/plan'))).toBe(true),
    );
    const putBody = calls.find((c) => c.method === 'PUT' && c.url.endsWith('/tasks/12/plan'))!.body;
    expect(putBody.expected_revision).toBe(1);
    expect(putBody.steps.map((s: any) => s.step_id)).toEqual(['step-2', 'step-1', 'step-3']);
    expect(putBody.steps[0].note).toBe('Use RON with 2 decimals');
    expect(putBody.steps[2].enabled).toBe(false);

    expect(await screen.findByText(/Plan revision r2/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', {name: 'Approve & run plan'}));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/tasks/12/execute'))).toBe(true),
    );
    const execBody = calls.find((c) => c.method === 'POST' && c.url.endsWith('/tasks/12/execute'))!.body;
    expect(execBody.expected_revision).toBe(2);
    expect(await screen.findByText('Updated content')).toBeTruthy();
  });

  it('renders Romanian localized labels for the execution plan editor', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: true,
            tasks: [
              {
                id: 5,
                board_id: 'b-1',
                card_id: 'card-1',
                instruction: 'Actualizează rezumatul',
                mode: 'plan_first',
                status: 'awaiting_plan_approval',
                plan_revision: 1,
                approved_plan_revision: null,
                steps: [
                  {
                    step_id: 'step-1',
                    title: 'Verifică sursele',
                    description: 'Analizează cardul',
                    enabled: true,
                    note: '',
                    status: 'pending',
                  },
                ],
                plan: [{title: 'Generate local draft', status: 'pending'}],
                context: {
                  base_version: 1,
                  base_content: 'Old',
                  source_receipt: {sources: [], comment_ids: [], prompt_sha256: 'def'},
                },
                result: null,
              },
            ],
          }),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        ),
      ),
    );

    render(<WorkshopBoardTasks boardId="b-1" cards={[sampleCard]} lang="ro" onApplied={() => {}} />);
    expect(await screen.findByRole('region', {name: 'Editor plan de execuție #5'})).toBeTruthy();
    expect(screen.getByLabelText('Planifică înainte de rulare')).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Salvează planul'})).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Aprobă și rulează planul'})).toBeTruthy();
  });
});
