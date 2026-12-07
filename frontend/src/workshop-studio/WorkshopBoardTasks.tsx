import React, { useEffect, useRef, useState } from 'react';
import { fmt, pick } from '../frame/strings';
import {
  approveWorkshopBoardTask,
  cancelWorkshopBoardTask,
  executeWorkshopBoardTaskPlan,
  launchWorkshopBoardTask,
  listWorkshopBoardTasks,
  updateWorkshopBoardTaskPlan,
  type BoardTask,
  type BoardTaskPlanStepInput,
} from './api';
import { WORKSHOP_STRINGS } from './strings';
import type { WorkshopCard } from './types';
import './WorkshopBoardTasks.css';

interface PlanDraftState {
  baseRevision: number;
  dirty: boolean;
  steps: BoardTaskPlanStepInput[];
}

const copy = {
  en: {
    title: 'Board tasks',
    target: 'Target card',
    instruction: 'Task instruction',
    launch: 'Launch local task',
    empty: 'No board tasks yet.',
    context: 'Inputs and plan',
    result: 'Draft result',
    cancel: 'Cancel task',
    approve: 'Approve and apply to card',
    refresh: 'Refresh tasks',
    failed: 'Task request failed.',
    stale: 'The board changed. Review the current card and launch a new task.',
    sources: 'Attached sources',
    models: 'Model calls',
    version: 'Base version',
    interrupted: 'Interrupted after restart; no task was rerun.',
    noSources: 'No attached source text.',
  },
  ro: {
    title: 'Sarcini pe planșă',
    target: 'Card vizat',
    instruction: 'Instrucțiunea sarcinii',
    launch: 'Pornește sarcina locală',
    empty: 'Nicio sarcină pe planșă.',
    context: 'Intrări și plan',
    result: 'Rezultat propus',
    cancel: 'Anulează sarcina',
    approve: 'Aprobă și aplică pe card',
    refresh: 'Actualizează sarcinile',
    failed: 'Cererea sarcinii a eșuat.',
    stale: 'Planșa s-a schimbat. Verifică acest card și pornește o sarcină nouă.',
    sources: 'Surse atașate',
    models: 'Apeluri de model',
    version: 'Versiunea inițială',
    interrupted: 'Sarcină întreruptă după repornire; nu a fost reluată.',
    noSources: 'Niciun text sursă atașat.',
  },
};

function toDraftSteps(task: BoardTask): BoardTaskPlanStepInput[] {
  return (task.steps || []).map((step, idx) => ({
    step_id: step.step_id || `step-${idx + 1}`,
    title: step.title,
    description: step.description || '',
    enabled: step.enabled !== false,
    note: step.note || '',
  }));
}

export function WorkshopBoardTasks({
  boardId,
  cards,
  lang,
  onApplied,
}: {
  boardId: string;
  cards: WorkshopCard[];
  lang: string;
  onApplied: () => void;
}) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const ws = pick(WORKSHOP_STRINGS, lang);
  const [tasks, setTasks] = useState<BoardTask[]>([]);
  const [cardId, setCardId] = useState(cards[0]?.id || '');
  const [instruction, setInstruction] = useState('');
  const [planFirst, setPlanFirst] = useState(false);
  const [planDrafts, setPlanDrafts] = useState<Record<number, PlanDraftState>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const syncDraftsFromTasks = (incoming: BoardTask[], forceIds?: Set<number>) => {
    setPlanDrafts((prev) => {
      const next: Record<number, PlanDraftState> = {};
      for (const task of incoming) {
        if (task.status !== 'awaiting_plan_approval') continue;
        const rev = task.plan_revision || 1;
        const existing = prev[task.id];
        if (existing && !forceIds?.has(task.id) && (existing.dirty || existing.baseRevision === rev)) {
          next[task.id] = existing;
        } else {
          next[task.id] = {
            baseRevision: rev,
            dirty: false,
            steps: toDraftSteps(task),
          };
        }
      }
      return next;
    });
  };

  const refresh = async (forceResetTaskId?: number) => {
    try {
      const response = await listWorkshopBoardTasks(boardId);
      setTasks(response.tasks);
      syncDraftsFromTasks(
        response.tasks,
        forceResetTaskId !== undefined ? new Set([forceResetTaskId]) : undefined,
      );
      setLoaded(true);
    } catch {
      setError(s.failed);
    }
  };

  useEffect(() => {
    setTasks([]);
    setPlanDrafts({});
    setLoaded(false);
    setError('');
    setCardId(cards[0]?.id || '');
    setInstruction('');
    void refresh();
  }, [boardId]);

  useEffect(() => {
    setCardId((current) => (cards.some((card) => card.id === current) ? current : cards[0]?.id || ''));
  }, [cards]);

  useEffect(() => {
    if (!tasks.some((task) => ['planned', 'active'].includes(task.status))) return;
    const timer = window.setInterval(() => {
      void refresh();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [boardId, tasks]);

  const updateDraftSteps = (
    task: BoardTask,
    updater: (steps: BoardTaskPlanStepInput[]) => BoardTaskPlanStepInput[],
  ) => {
    setPlanDrafts((prev) => {
      const current = prev[task.id] || {
        baseRevision: task.plan_revision || 1,
        dirty: false,
        steps: toDraftSteps(task),
      };
      return {
        ...prev,
        [task.id]: {
          baseRevision: current.baseRevision,
          dirty: true,
          steps: updater(current.steps.map((item) => ({ ...item }))),
        },
      };
    });
  };

  const handleMutationError = async (reason: any, taskId?: number) => {
    const code = reason?.body?.error;
    if (reason?.status === 409 && code === 'plan_revision_conflict') {
      setError(ws.taskPlanConflict);
      await refresh(taskId);
      return;
    }
    setError(reason?.status === 409 ? s.stale : s.failed);
    await refresh(taskId);
  };

  const launch = async () => {
    if (busy || !cardId || !instruction.trim()) return;
    setBusy(true);
    setError('');
    try {
      await launchWorkshopBoardTask(boardId, {
        card_id: cardId,
        instruction: instruction.trim(),
        ...(planFirst ? { mode: 'plan_first' } : {}),
      });
      setInstruction('');
      await refresh();
    } catch (reason: any) {
      await handleMutationError(reason);
    } finally {
      setBusy(false);
    }
  };

  const savePlan = async (task: BoardTask): Promise<number | null> => {
    const draft = planDrafts[task.id] || {
      baseRevision: task.plan_revision || 1,
      dirty: false,
      steps: toDraftSteps(task),
    };
    if (busy || !draft.steps.some((step) => step.enabled) || draft.steps.some((step) => !step.title.trim())) {
      return null;
    }
    setBusy(true);
    setError('');
    try {
      const res = await updateWorkshopBoardTaskPlan(boardId, task.id, {
        expected_revision: draft.baseRevision,
        steps: draft.steps.map((step, idx) => ({
          step_id: step.step_id || `step-${idx + 1}`,
          title: step.title.trim(),
          description: (step.description || '').trim(),
          enabled: Boolean(step.enabled),
          note: (step.note || '').trim(),
        })),
      });
      const updatedRev = res.task.plan_revision || draft.baseRevision + 1;
      setPlanDrafts((prev) => ({
        ...prev,
        [task.id]: {
          baseRevision: updatedRev,
          dirty: false,
          steps: toDraftSteps(res.task),
        },
      }));
      await refresh(task.id);
      return updatedRev;
    } catch (reason: any) {
      await handleMutationError(reason, task.id);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const approveAndRunPlan = async (task: BoardTask) => {
    const draft = planDrafts[task.id] || {
      baseRevision: task.plan_revision || 1,
      dirty: false,
      steps: toDraftSteps(task),
    };
    if (busy || !draft.steps.some((step) => step.enabled) || draft.steps.some((step) => !step.title.trim())) {
      return;
    }
    setBusy(true);
    setError('');
    try {
      let expectedRevision = draft.baseRevision;
      if (draft.dirty) {
        const saved = await updateWorkshopBoardTaskPlan(boardId, task.id, {
          expected_revision: draft.baseRevision,
          steps: draft.steps.map((step, idx) => ({
            step_id: step.step_id || `step-${idx + 1}`,
            title: step.title.trim(),
            description: (step.description || '').trim(),
            enabled: Boolean(step.enabled),
            note: (step.note || '').trim(),
          })),
        });
        expectedRevision = saved.task.plan_revision || draft.baseRevision + 1;
      }
      await executeWorkshopBoardTaskPlan(boardId, task.id, { expected_revision: expectedRevision });
      await refresh(task.id);
    } catch (reason: any) {
      await handleMutationError(reason, task.id);
    } finally {
      setBusy(false);
    }
  };

  const cancelTask = async (taskId: number) => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await cancelWorkshopBoardTask(boardId, taskId);
      await refresh(taskId);
    } catch (reason: any) {
      await handleMutationError(reason, taskId);
    } finally {
      setBusy(false);
    }
  };

  const approveTask = async (taskId: number) => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await approveWorkshopBoardTask(boardId, taskId);
      await refresh(taskId);
      if (mounted.current) onApplied();
    } catch (reason: any) {
      await handleMutationError(reason, taskId);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="n-ws-tasks" aria-label={s.title}>
      <h3>{s.title}</h3>
      <div className="n-ws-tasks__form">
        <label>
          {s.target}{' '}
          <select className="n-field" value={cardId} onChange={(event) => setCardId(event.target.value)}>
            {cards.map((card) => (
              <option key={card.id} value={card.id}>
                {card.title} · {card.id}
              </option>
            ))}
          </select>
        </label>
        <label>
          {s.instruction}{' '}
          <input
            className="n-field"
            maxLength={2000}
            value={instruction}
            onChange={(event) => setInstruction(event.target.value)}
          />
        </label>
        <label className="n-ws-tasks__toggle">
          <input
            type="checkbox"
            checked={planFirst}
            onChange={(event) => setPlanFirst(event.target.checked)}
          />
          <span>{ws.taskPlanBeforeRun}</span>
        </label>
        <button
          type="button"
          className="n-btn n-btn--primary"
          disabled={busy || !cardId || !instruction.trim()}
          onClick={() => void launch()}
        >
          {planFirst ? ws.taskLaunchPlan : s.launch}
        </button>
        <button type="button" className="n-btn" disabled={busy} onClick={() => void refresh()}>
          {s.refresh}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {loaded && !tasks.length && <p>{s.empty}</p>}
      <ol className="n-ws-tasks__list">
        {tasks.map((task) => {
          const draft = planDrafts[task.id] || {
            baseRevision: task.plan_revision || 1,
            dirty: false,
            steps: toDraftSteps(task),
          };
          const hasEnabled = draft.steps.some((step) => step.enabled);
          const hasValidTitles = draft.steps.length > 0 && draft.steps.every((step) => step.title.trim().length > 0);

          return (
            <li key={task.id}>
              <h4>
                #{task.id} · {cards.find((card) => card.id === task.card_id)?.title || task.card_id} · {task.status}
              </h4>
              <p>{task.instruction}</p>
              {task.status === 'interrupted' && <p role="status">{s.interrupted}</p>}

              {task.status === 'awaiting_plan_approval' && (
                <div
                  className="n-ws-plan-editor"
                  role="region"
                  aria-label={`${ws.taskPlanEditorHeading} #${task.id}`}
                >
                  <h5>
                    {ws.taskPlanEditorHeading} · {fmt(ws.taskPlanRevision, { rev: draft.baseRevision })}
                  </h5>
                  <ol className="n-ws-plan-editor__steps">
                    {draft.steps.map((step, idx) => (
                      <li
                        key={step.step_id || `idx-${idx}`}
                        className={`n-ws-plan-editor__step${step.enabled ? '' : ' is-disabled'}`}
                      >
                        <div className="n-ws-plan-editor__actions">
                          <label>
                            <input
                              type="checkbox"
                              checked={step.enabled}
                              disabled={busy}
                              onChange={(event) =>
                                updateDraftSteps(task, (steps) =>
                                  steps.map((item, i) =>
                                    i === idx ? { ...item, enabled: event.target.checked } : item,
                                  ),
                                )
                              }
                            />{' '}
                            {ws.taskStepInclude} #{idx + 1}
                          </label>
                          <button
                            type="button"
                            className="n-btn"
                            aria-label={`${ws.taskMoveUp} #${idx + 1}`}
                            disabled={busy || idx === 0}
                            onClick={() =>
                              updateDraftSteps(task, (steps) => {
                                const copySteps = [...steps];
                                [copySteps[idx - 1], copySteps[idx]] = [copySteps[idx], copySteps[idx - 1]];
                                return copySteps;
                              })
                            }
                          >
                            {ws.taskMoveUp}
                          </button>
                          <button
                            type="button"
                            className="n-btn"
                            aria-label={`${ws.taskMoveDown} #${idx + 1}`}
                            disabled={busy || idx === draft.steps.length - 1}
                            onClick={() =>
                              updateDraftSteps(task, (steps) => {
                                const copySteps = [...steps];
                                [copySteps[idx], copySteps[idx + 1]] = [copySteps[idx + 1], copySteps[idx]];
                                return copySteps;
                              })
                            }
                          >
                            {ws.taskMoveDown}
                          </button>
                          <button
                            type="button"
                            className="n-btn"
                            aria-label={`${ws.taskRemoveStep} #${idx + 1}`}
                            disabled={busy || draft.steps.length <= 1}
                            onClick={() =>
                              updateDraftSteps(task, (steps) => steps.filter((_, i) => i !== idx))
                            }
                          >
                            {ws.taskRemoveStep}
                          </button>
                        </div>
                        <div className="n-ws-plan-editor__fields">
                          <label>
                            {ws.taskStepTitle} #{idx + 1}
                            <input
                              className="n-field"
                              maxLength={200}
                              disabled={busy}
                              value={step.title}
                              onChange={(event) =>
                                updateDraftSteps(task, (steps) =>
                                  steps.map((item, i) =>
                                    i === idx ? { ...item, title: event.target.value } : item,
                                  ),
                                )
                              }
                            />
                          </label>
                          <label>
                            {ws.taskStepDetails} #{idx + 1}
                            <input
                              className="n-field"
                              maxLength={1000}
                              disabled={busy}
                              value={step.description || ''}
                              onChange={(event) =>
                                updateDraftSteps(task, (steps) =>
                                  steps.map((item, i) =>
                                    i === idx ? { ...item, description: event.target.value } : item,
                                  ),
                                )
                              }
                            />
                          </label>
                          <label>
                            {ws.taskStepNote} #{idx + 1}
                            <input
                              className="n-field"
                              maxLength={500}
                              disabled={busy}
                              placeholder={ws.taskStepNotePlaceholder}
                              value={step.note || ''}
                              onChange={(event) =>
                                updateDraftSteps(task, (steps) =>
                                  steps.map((item, i) =>
                                    i === idx ? { ...item, note: event.target.value } : item,
                                  ),
                                )
                              }
                            />
                          </label>
                        </div>
                      </li>
                    ))}
                  </ol>
                  {!hasEnabled && <p role="status">{ws.taskNeedEnabledStep}</p>}
                  <div className="n-ws-plan-editor__actions">
                    <button
                      type="button"
                      className="n-btn"
                      disabled={busy || draft.steps.length >= 16}
                      onClick={() =>
                        updateDraftSteps(task, (steps) => [
                          ...steps,
                          {
                            step_id: `step-custom-${Date.now()}-${steps.length + 1}`,
                            title: `Step ${steps.length + 1}`,
                            description: '',
                            enabled: true,
                            note: '',
                          },
                        ])
                      }
                    >
                      {ws.taskAddStep}
                    </button>
                    <button
                      type="button"
                      className="n-btn"
                      disabled={busy || !hasEnabled || !hasValidTitles}
                      onClick={() => void savePlan(task)}
                    >
                      {ws.taskSavePlan}
                    </button>
                    <button
                      type="button"
                      className="n-btn n-btn--primary"
                      disabled={busy || !hasEnabled || !hasValidTitles}
                      onClick={() => void approveAndRunPlan(task)}
                    >
                      {ws.taskApproveRunPlan}
                    </button>
                  </div>
                </div>
              )}

              {task.status !== 'awaiting_plan_approval' && (task.steps?.length || 0) > 0 && (
                <details open={task.status === 'active'}>
                  <summary>{ws.taskApprovedStepsHeading}</summary>
                  <ol>
                    {(task.steps || []).map((step) => (
                      <li key={step.step_id}>
                        <strong>{step.title}</strong> · {step.status}
                        {step.note ? ` · ${step.note}` : ''}
                      </li>
                    ))}
                  </ol>
                </details>
              )}

              <details>
                <summary>{s.context}</summary>
                <p>
                  {s.version}: v{task.context.base_version}
                </p>
                <pre>{task.context.base_content}</pre>
                <p>
                  {s.sources}: {task.context.source_receipt.sources.length || s.noSources}
                </p>
                {task.context.source_receipt.sources.map((source, index) => (
                  <p key={index}>
                    {source.label} · L{source.start_line}–L{source.end_line}: {source.quote}
                  </p>
                ))}
                <p>SHA-256: {task.context.source_receipt.prompt_sha256}</p>
                <ol>
                  {task.plan.map((step, index) => (
                    <li key={index}>
                      {step.title} · {step.status}
                    </li>
                  ))}
                </ol>
              </details>
              {task.result && (
                <details open>
                  <summary>{s.result}</summary>
                  <pre>{task.result.content}</pre>
                  <p>
                    {s.models}: {JSON.stringify(task.result.source_receipt.models || [])}
                  </p>
                </details>
              )}
              {['awaiting_plan_approval', 'planned', 'active', 'interrupted'].includes(task.status) && (
                <button
                  type="button"
                  className="n-btn"
                  disabled={busy}
                  onClick={() => void cancelTask(task.id)}
                >
                  {s.cancel}
                </button>
              )}
              {task.status === 'done' && task.result && (
                <button
                  type="button"
                  className="n-btn n-btn--primary"
                  disabled={busy}
                  onClick={() => void approveTask(task.id)}
                >
                  {s.approve}
                </button>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
