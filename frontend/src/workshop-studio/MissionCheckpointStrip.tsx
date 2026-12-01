import React, { useEffect, useState } from 'react';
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
  demo?: boolean;
}

export function MissionCheckpointStrip({ lang, demo }: MissionCheckpointStripProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const [todos, setTodos] = useState<any[]>([]);
  const [subagents, setSubagents] = useState<any[]>([]);
  const [checkpoints, setCheckpoints] = useState<any[]>([]);
  const [selectedCheckpointId, setSelectedCheckpointId] = useState<string | null>(null);
  const [checkpointDiff, setCheckpointDiff] = useState<any | null>(null);

  useEffect(() => {
    if (demo) {
      setTodos([
        { id: 't1', content: 'Synthesise architecture flowchart', status: 'completed' },
        { id: 't2', content: 'Verify side-by-side checkpoint diff', status: 'in_progress' },
      ]);
      setSubagents([
        { id: 'sub-1', role: 'Architecture Verifier', status: 'running' },
      ]);
      setCheckpoints([
        { id: 'snap-demo-01', kind: 'file', summary: 'agents/core/workshop_studio.py', created_at: 'just now' },
      ]);
      return;
    }

    let cancelled = false;
    fetchLiveSessionTodos()
      .then((res) => {
        if (cancelled) return;
        const list = Array.isArray(res?.items) ? res.items : Array.isArray(res?.todos) ? res.todos : [];
        setTodos(list.slice(0, 6));
      })
      .catch(() => { if (!cancelled) setTodos([]); });

    fetchLiveSubagents()
      .then((res) => {
        if (cancelled) return;
        const list = Array.isArray(res?.subagents) ? res.subagents : Array.isArray(res?.items) ? res.items : [];
        setSubagents(list.slice(0, 6));
      })
      .catch(() => { if (!cancelled) setSubagents([]); });

    listOwnerCheckpoints(6)
      .then((res) => {
        if (cancelled) return;
        const list = Array.isArray(res?.checkpoints) ? res.checkpoints : Array.isArray(res?.items) ? res.items : [];
        setCheckpoints(list.slice(0, 6));
      })
      .catch(() => { if (!cancelled) setCheckpoints([]); });

    return () => { cancelled = true; };
  }, [demo]);

  const inspectCheckpoint = (cpId: string) => {
    setSelectedCheckpointId(cpId);
    if (demo) {
      setCheckpointDiff({
        ok: true,
        identifier: cpId,
        diff: '--- a/workshop_studio.py\n+++ b/workshop_studio.py\n@@ -1,2 +1,3 @@\n+Added spatial pinboard & side-by-side diff engine',
      });
      return;
    }
    fetchOwnerCheckpointDiff(cpId)
      .then((res) => setCheckpointDiff(res))
      .catch((err) => setCheckpointDiff({ ok: false, error: String(err?.message || 'unavailable') }));
  };

  return (
    <section className="n-ws-strip" aria-label={s.missionStripHeading}>
      <div className="n-ws-strip__head">
        <strong>{s.missionStripHeading}</strong>
      </div>
      <div className="n-ws-strip__grid">
        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.todosLabel} ({todos.length})</div>
          {todos.length === 0 ? (
            <p className="n-ws-empty">{s.noTodos}</p>
          ) : (
            <ul className="n-ws-strip__list">
              {todos.map((item, idx) => (
                <li key={item.id || idx}>
                  <span className="n-tag">{item.status || 'open'}</span>{' '}
                  <span>{item.content || item.title || String(item)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.subagentsLabel} ({subagents.length})</div>
          {subagents.length === 0 ? (
            <p className="n-ws-empty">{s.noSubagents}</p>
          ) : (
            <ul className="n-ws-strip__list">
              {subagents.map((sub, idx) => (
                <li key={sub.id || idx}>
                  <span className="n-tag">{sub.status || 'active'}</span>{' '}
                  <span>{sub.role || sub.agent || sub.id}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="n-ws-strip__col">
          <div className="n-ws-strip__label">{s.checkpointsLabel} ({checkpoints.length})</div>
          {checkpoints.length === 0 ? (
            <p className="n-ws-empty">{s.noCheckpoints}</p>
          ) : (
            <ul className="n-ws-strip__list">
              {checkpoints.map((cp, idx) => {
                const cpId = String(cp.id || cp.identifier || cp.snapshot_id || `cp-${idx}`);
                return (
                  <li key={cpId} className="n-ws-strip__cprow">
                    <code>{cpId.slice(0, 18)}</code>
                    <span>{cp.summary || cp.path || cp.kind || ''}</span>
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

      {selectedCheckpointId && checkpointDiff && (
        <div className="n-ws-cpdiff">
          <div className="n-ws-review__head">
            <strong>{fmt(s.checkpointDiffHeading, { id: selectedCheckpointId })}</strong>
            <button
              type="button"
              className="n-btn"
              onClick={() => { setSelectedCheckpointId(null); setCheckpointDiff(null); }}
            >
              {s.closeDiffBtn}
            </button>
          </div>
          <pre className="n-ws-pre">
            {typeof checkpointDiff.diff === 'string'
              ? checkpointDiff.diff
              : JSON.stringify(checkpointDiff, null, 2)}
          </pre>
        </div>
      )}
    </section>
  );
}
