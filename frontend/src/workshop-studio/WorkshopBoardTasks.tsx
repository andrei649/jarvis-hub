import React, { useEffect, useRef, useState } from 'react';
import { defineCatalog, fmt, pick } from '../frame/strings';
import {
  approveWorkshopBoardTask,
  cancelWorkshopBoardTask,
  changeWorkshopTaskCorrection,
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

interface CorrectionDraftState {
  baseRevision: number;
  text: string;
  dirty: boolean;
  conflict: boolean;
}

const copy = defineCatalog({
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
    chatBinding: 'New tasks are linked to the current conversation for an explicit return to Chat.',
    noChatBinding: 'New tasks have no current conversation binding. Review any correction manually.',
    correction: 'Correction',
    correctionForTask: 'Correction for task',
    correctionNotice: 'Saved text is shared board data and can enter the next local generation attempt.',
    correctionStatus: {
      empty: 'No saved correction.',
      held: 'Held for review. No saved result confirms use yet.',
      used: 'Sent to the model for the saved result. Check whether it followed the correction.',
      returned: 'Returned to Chat. Keep this text available to copy if the response was lost.',
      discarded: 'Correction discarded.',
    },
    savedRevision: 'Saved revision',
    savedText: 'Saved text to copy',
    saveCorrection: 'Save correction',
    discardCorrection: 'Discard saved correction',
    returnCorrection: 'Return to Chat',
    manualCorrection: 'Review manually. This task is not bound to the current conversation.',
    stopBeforeReturn: 'Stop this task before returning its correction to Chat.',
    retryPending: 'Retry pending. The next local request can include your saved correction.',
    correctionConflict: 'Review the latest saved correction before replacing it. Your draft is preserved.',
    useLatestRevision: 'Use latest revision',
    correctionFailed: 'Correction request failed. Refresh to check the saved state. Your draft is preserved.',
    returnFailed: 'Return did not complete. Refresh and review the saved correction.',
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
    chatBinding: 'Sarcinile noi sunt legate de conversația curentă pentru întoarcere explicită în Chat.',
    noChatBinding: 'Sarcinile noi nu sunt legate de o conversație curentă. Verifică manual orice corecție.',
    correction: 'Corecție',
    correctionForTask: 'Corecție pentru sarcina',
    correctionNotice: 'Textul salvat este partajat pe planșă și poate intra în următoarea încercare locală de generare.',
    correctionStatus: {
      empty: 'Nicio corecție salvată.',
      held: 'Păstrată pentru verificare. Niciun rezultat salvat nu confirmă încă folosirea ei.',
      used: 'Trimisă modelului pentru rezultatul salvat. Verifică dacă modelul a respectat corecția.',
      returned: 'Întoarsă în Chat. Textul rămâne disponibil pentru copiere dacă răspunsul s-a pierdut.',
      discarded: 'Corecție eliminată.',
    },
    savedRevision: 'Revizia salvată',
    savedText: 'Text salvat pentru copiere',
    saveCorrection: 'Salvează corecția',
    discardCorrection: 'Elimină corecția salvată',
    returnCorrection: 'Întoarce în Chat',
    manualCorrection: 'Revizuiește manual. Sarcina nu este legată de conversația curentă.',
    stopBeforeReturn: 'Oprește sarcina înainte de a întoarce corecția în Chat.',
    retryPending: 'Reîncercare în așteptare. Următoarea cerere locală poate include corecția salvată.',
    correctionConflict: 'Revizuiește ultima corecție salvată înainte de înlocuire. Textul tău este păstrat.',
    useLatestRevision: 'Folosește ultima revizie',
    correctionFailed: 'Cererea de corecție a eșuat. Actualizează starea salvată. Textul tău este păstrat.',
    returnFailed: 'Întoarcerea nu s-a încheiat. Actualizează și verifică corecția salvată.',
  },
});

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
  chatReturnKey,
  onReturnCorrection,
}: {
  boardId: string;
  cards: WorkshopCard[];
  lang: string;
  onApplied: () => void;
  chatReturnKey?: string | null;
  onReturnCorrection?: (task: BoardTask, stillCurrent: () => boolean) => Promise<boolean>;
}) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const ws = pick(WORKSHOP_STRINGS, lang);
  const [tasks, setTasks] = useState<BoardTask[]>([]);
  const [cardId, setCardId] = useState(cards[0]?.id || '');
  const [instruction, setInstruction] = useState('');
  const [planFirst, setPlanFirst] = useState(false);
  const [planDrafts, setPlanDrafts] = useState<Record<number, PlanDraftState>>({});
  const [correctionDrafts, setCorrectionDrafts] = useState<Record<number, CorrectionDraftState>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const mounted = useRef(false);
  const currentBoardId = useRef(boardId);
  currentBoardId.current = boardId;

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
    setCorrectionDrafts((prev) => {
      const next: Record<number, CorrectionDraftState> = {};
      for (const task of incoming) {
        if (!task.correction) continue;
        const existing = prev[task.id];
        next[task.id] = existing?.dirty || existing?.conflict ? existing : {
          baseRevision: task.correction.revision,
          text: task.correction.text,
          dirty: false,
          conflict: false,
        };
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
    setCorrectionDrafts({});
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
    if (!tasks.some((task) => task.retry_pending || ['planned', 'active'].includes(task.status))) return;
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
        ...(chatReturnKey ? { return_key: chatReturnKey } : {}),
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

  const changeCorrection = async (task: BoardTask, action: 'save' | 'discard') => {
    const saved = task.correction;
    const draft = correctionDrafts[task.id];
    if (busy || !saved || !draft || draft.conflict || (action === 'save' && !draft.text.trim())) return;
    const submittedText = draft.text;
    setBusy(true);
    setError('');
    try {
      const response = await changeWorkshopTaskCorrection(boardId, task.id, {
        action,
        expected_revision: draft.baseRevision,
        ...(action === 'save' ? { text: submittedText.trim() } : {}),
      });
      setCorrectionDrafts((prev) => {
        const current = prev[task.id];
        const editedSinceRequest = current?.text !== submittedText;
        return { ...prev, [task.id]: {
          baseRevision: response.task.correction?.revision ?? draft.baseRevision + 1,
          text: editedSinceRequest ? current.text : response.task.correction?.text ?? '',
          dirty: editedSinceRequest,
          conflict: false,
        } };
      });
      await refresh();
    } catch (reason: any) {
      if (reason?.status === 409) {
        setCorrectionDrafts((prev) => ({ ...prev, [task.id]: { ...(prev[task.id] || draft), conflict: true } }));
        setError(s.correctionConflict);
      } else {
        setError(s.correctionFailed);
      }
      await refresh();
    } finally {
      setBusy(false);
    }
  };

  const returnCorrection = async (task: BoardTask) => {
    if (busy || !onReturnCorrection) return;
    setBusy(true);
    setError('');
    try {
      if (!await onReturnCorrection(task, () => mounted.current && currentBoardId.current === boardId)) {
        setError(s.returnFailed);
        await refresh();
      }
    } catch {
      setError(s.returnFailed);
      await refresh();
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
        <p className="n-ws-tasks__binding">{chatReturnKey ? s.chatBinding : s.noChatBinding}</p>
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
          const correction = task.correction;
          const correctionDraft = correctionDrafts[task.id] || (correction ? {
            baseRevision: correction.revision, text: correction.text, dirty: false, conflict: false,
          } : null);
          const inactive = !['awaiting_plan_approval', 'planned', 'active'].includes(task.status) && !task.retry_pending;
          const canReturn = correction?.status === 'held' && inactive && !!chatReturnKey &&
            task.return_key === chatReturnKey && !!onReturnCorrection;

          return (
            <li key={task.id}>
              <h4>
                #{task.id} · {cards.find((card) => card.id === task.card_id)?.title || task.card_id} · {task.status}
              </h4>
              <p>{task.instruction}</p>
              {task.status === 'interrupted' && <p role="status">{s.interrupted}</p>}
              {task.retry_pending && <p role="status">{s.retryPending}</p>}

              {correction && correctionDraft && (
                <div className="n-ws-tasks__correction" role="region" aria-label={`${s.correction} #${task.id}`}>
                  <label htmlFor={`n-ws-correction-${task.id}`}>{s.correctionForTask} #{task.id}</label>
                  <textarea
                    id={`n-ws-correction-${task.id}`}
                    className="n-field"
                    maxLength={2000}
                    value={correctionDraft.text}
                    onChange={(event) => setCorrectionDrafts((prev) => ({ ...prev, [task.id]: {
                      ...correctionDraft, text: event.target.value, dirty: true,
                    } }))}
                  />
                  <p>{s.savedRevision} {correction.revision} · {s.correctionStatus[correction.status]}</p>
                  {correctionDraft.dirty && correction.text && correction.text !== correctionDraft.text && (
                    <div><p>{s.savedText}</p><pre>{correction.text}</pre></div>
                  )}
                  <p>{s.correctionNotice}</p>
                  {correctionDraft.conflict && (
                    <div role="alert">
                      <p>{s.correctionConflict}</p>
                      <pre>{correction.text}</pre>
                      <button type="button" className="n-btn" onClick={() => {
                        setCorrectionDrafts((prev) => ({
                          ...prev, [task.id]: { ...prev[task.id], baseRevision: correction.revision, conflict: false },
                        }));
                        setError('');
                      }}>{s.useLatestRevision}</button>
                    </div>
                  )}
                  <div className="n-ws-plan-editor__actions">
                    <button type="button" className="n-btn" disabled={busy || correctionDraft.conflict || !correctionDraft.text.trim() || !correctionDraft.dirty}
                      onClick={() => void changeCorrection(task, 'save')}>{s.saveCorrection}</button>
                    {correction.status === 'held' && (
                      <button type="button" className="n-btn" disabled={busy || correctionDraft.conflict || correctionDraft.dirty}
                        onClick={() => void changeCorrection(task, 'discard')}>{s.discardCorrection}</button>
                    )}
                    {canReturn && (
                      <button type="button" className="n-btn n-btn--primary" disabled={busy || correctionDraft.dirty || correctionDraft.conflict}
                        onClick={() => void returnCorrection(task)}>{s.returnCorrection}</button>
                    )}
                  </div>
                  {correction.status === 'held' && !inactive && <p>{s.stopBeforeReturn}</p>}
                  {correction.status === 'held' && inactive && !canReturn && <p>{s.manualCorrection}</p>}
                </div>
              )}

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
