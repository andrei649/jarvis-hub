import React, { useEffect, useRef, useState } from 'react';
import { fmt, pick, type Lang } from '../frame/strings';
import {
  fetchLiveSessionTodos,
  fetchLiveSubagents,
  fetchOwnerCheckpointDiff,
  listOwnerCheckpoints,
} from './api';
import { WORKSHOP_STRINGS } from './strings';

export interface MissionCheckpointStripProps {
  lang: Lang | string;
}

export function MissionCheckpointStrip({ lang }: MissionCheckpointStripProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const [todos, setTodos] = useState<any[]>([]);
  const [subagents, setSubagents] = useState<any[]>([]);
  const [checkpoints, setCheckpoints] = useState<any[]>([]);
  const [selectedCheckpointId, setSelectedCheckpointId] = useState<string | null>(null);
  const [checkpointDiff, setCheckpointDiff] = useState<any | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [loaded, setLoaded] = useState<Record<string, boolean>>({});
  const checkpointRequest = useRef(0);

  useEffect(() => {
    let cancelled = false;
    const poll = () => {
      fetchLiveSessionTodos().then((res) => {
        if (cancelled) return;
        const plans = Array.isArray(res?.plans) ? res.plans : [];
        setTodos(plans.flatMap((plan: any) => (Array.isArray(plan?.todos) ? plan.todos : [])
          .filter((item: any) => item?.status !== 'completed')
          .map((item: any) => ({ ...item, session_id: plan.session_id }))).slice(0, 6));
        setErrors((e) => ({ ...e, todos: '' }));
        setLoaded((s) => ({ ...s, todos: true }));
      }).catch((err) => { if (!cancelled) { setTodos([]); setErrors((e) => ({ ...e, todos: String(err?.message || 'Unavailable') })); setLoaded((s) => ({ ...s, todos: true })); } });
      fetchLiveSubagents().then((res) => {
        if (cancelled) return;
        setSubagents((Array.isArray(res?.spawns) ? res.spawns : []).slice(0, 6));
        setErrors((e) => ({ ...e, subagents: '' }));
        setLoaded((s) => ({ ...s, subagents: true }));
      }).catch((err) => { if (!cancelled) { setSubagents([]); setErrors((e) => ({ ...e, subagents: String(err?.message || 'Unavailable') })); setLoaded((s) => ({ ...s, subagents: true })); } });
      listOwnerCheckpoints(6).then((res) => {
        if (cancelled) return;
        setCheckpoints((Array.isArray(res?.items) ? res.items : [])
          .filter((cp: any) => typeof cp?.id === 'string').slice(0, 6));
        setErrors((e) => ({ ...e, checkpoints: res?.ok === false ? String(res?.reason || 'Incomplete inventory') : '' }));
        setLoaded((s) => ({ ...s, checkpoints: true }));
      }).catch((err) => { if (!cancelled) { setCheckpoints([]); setErrors((e) => ({ ...e, checkpoints: String(err?.message || 'Unavailable') })); setLoaded((s) => ({ ...s, checkpoints: true })); } });
    };
    poll();
    const timer = window.setInterval(poll, 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);

  const inspectCheckpoint = (cpId: string) => {
    const seq = ++checkpointRequest.current;
    setSelectedCheckpointId(cpId);
    setCheckpointDiff(null);
    fetchOwnerCheckpointDiff(cpId)
      .then((res) => { if (seq === checkpointRequest.current) setCheckpointDiff(res); })
      .catch((err) => { if (seq === checkpointRequest.current) setCheckpointDiff({ ok: false, error: String(err?.message || 'unavailable') }); });
  };

  return (
    <section className="n-ws-strip" aria-label={s.missionStripHeading}>
      <div className="n-ws-strip__head">
        <strong>{s.missionStripHeading}</strong>
      </div>
      <div className="n-ws-strip__grid">
        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.todosLabel} ({todos.length})</div>
          {!loaded.todos && <p className="n-ws-empty">{s.loadingLive}</p>}
          {errors.todos && <p role="alert" className="n-pgnote n-pgnote--alert">{errors.todos}</p>}
          {loaded.todos && todos.length === 0 && !errors.todos && <p className="n-ws-empty">{s.noTodos}</p>}
          {todos.length > 0 && (
            <ul className="n-ws-strip__list">
              {todos.map((item, idx) => (
                <li key={item.id || idx}>
                  {item.status && <><span className="n-tag">{item.status}</span>{' '}</>}
                  <span>{item.content || item.title || String(item)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.subagentsLabel} ({subagents.length})</div>
          {!loaded.subagents && <p className="n-ws-empty">{s.loadingLive}</p>}
          {errors.subagents && <p role="alert" className="n-pgnote n-pgnote--alert">{errors.subagents}</p>}
          {loaded.subagents && subagents.length === 0 && !errors.subagents && <p className="n-ws-empty">{s.noSubagents}</p>}
          {subagents.length > 0 && (
            <ul className="n-ws-strip__list">
              {subagents.map((sub, idx) => (
                <li key={sub.id || idx}>
                  {sub.status && <><span className="n-tag">{sub.status}</span>{' '}</>}
                  <span>{sub.role || sub.agent || sub.id}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.checkpointsLabel} ({checkpoints.length})</div>
          {!loaded.checkpoints && <p className="n-ws-empty">{s.loadingLive}</p>}
          {errors.checkpoints && <p role="alert" className="n-pgnote n-pgnote--alert">{errors.checkpoints}</p>}
          {loaded.checkpoints && checkpoints.length === 0 && !errors.checkpoints && <p className="n-ws-empty">{s.noCheckpoints}</p>}
          {checkpoints.length > 0 && (
            <ul className="n-ws-strip__list">
              {checkpoints.map((cp) => {
                const cpId = cp.id as string;
                return (
                  <li key={cpId} className="n-ws-strip__cprow">
                    <code>{cpId.slice(0, 18)}</code>
                    <span>{cp.summary || cp.path || cp.root || cp.kind || ''}</span>
                    {cp.branch && <span className="n-tag">{String(cp.branch)}</span>}
                    <button
                      type="button"
                      className="n-btn"
                      onClick={() => inspectCheckpoint(cpId)}
                    >
                      {s.inspectCheckpointBtn}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>

      {selectedCheckpointId && (
        <div className="n-ws-cpdiff">
          <div className="n-ws-review__head">
            <strong>{fmt(s.checkpointDiffHeading, { id: selectedCheckpointId })}</strong>
            <button
              type="button"
              className="n-btn"
              onClick={() => { checkpointRequest.current += 1; setSelectedCheckpointId(null); setCheckpointDiff(null); }}
            >
              {s.closeDiffBtn}
            </button>
          </div>
          <pre className="n-ws-pre">
            {!checkpointDiff ? s.loadingLive
              : checkpointDiff.ok === false ? String(checkpointDiff.error || checkpointDiff.reason || 'Unavailable')
              : checkpointDiff.storage_diff?.binary ? 'Binary checkpoint: text preview unavailable.'
              : typeof checkpointDiff.storage_diff?.diff === 'string'
                ? (checkpointDiff.storage_diff.diff || 'No text changes in this checkpoint.')
                : 'No text preview available.'}
          </pre>
        </div>
      )}
    </section>
  );
}
