/* H634 — what was measured of a local model on this computer, in LOCAL MODELS.

   GET /api/models/local puts a `fitness` on every local chat model: `ok`, `unsafe` or `unknown`,
   why, and what to do. POST /api/models/local/measure starts a measurement (one at a time, it can
   take minutes and it loads the model), GET follows it and DELETE stops it. The hub refuses an unsafe
   model wherever one is chosen (409 `local_model_unsafe`); nothing here decides. "Not measured" is
   never shown as fine. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
import { note as noteS, refusalReason, Tag } from '../panel-kit';

const PATH = '/api/models/local/measure';
const POLL_MS = 2000;

export type Fitness = {
  verdict: 'ok' | 'unsafe' | 'unknown'; code?: string; reason?: string; remedy?: string; measured_at?: number;
  context?: { reported: number | null; measured: number; result: string };
  speed?: { writes: number | null; reads: number | null; clock: string };
  memory?: { file_bytes: number | null; used_bytes: number | null; gpu_bytes: number | null };
};
export type Run = { provider: string; model: string; status: string; step: string; tokens: number | null; detail: string };

const count = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;

/** A fitness the panel can show, or null (an older hub sends none). */
export function readFitness(value: any): Fitness | null {
  return value && typeof value === 'object' && ['ok', 'unsafe', 'unknown'].includes(value.verdict) ? value : null;
}

/** Follow the hub's one measurement; `done` runs when one ends. */
export function useMeasurement(done: () => void) {
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState('');
  const finished = useRef(done);
  finished.current = done;
  const running = run?.status === 'running';
  const ran = useRef(false);
  const read = useCallback(() => apiGet<{ run: Run | null }>(PATH, { admin: true }).then((r) => setRun(r?.run ?? null)), []);
  useEffect(() => { read().catch(() => { /* an older hub measures nothing */ }); }, [read]);
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => {
      read().then(() => setError('')).catch((err) => setError(refusalReason(err, 'hub unavailable')));
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, read]);
  useEffect(() => {
    if (ran.current && !running) finished.current();
    ran.current = running;
  }, [running]);
  const act = (work: Promise<{ run?: Run | null }>) => {
    setError('');
    work.then((r) => setRun(r?.run ?? null)).catch((err) => setError(refusalReason(err, 'request failed')));
  };
  return {
    run, running, error,
    start: (provider: string, model: string) => act(apiPost(PATH, { provider, model }, { admin: true })),
    stop: () => act(apiDelete(PATH, { admin: true })),
  };
}

export function FitnessTag({ fitness, ro }: { fitness: Fitness | null; ro: boolean }) {
  if (!fitness) return null;
  const [color, text] = fitness.verdict === 'ok' ? ['var(--green)', ro ? 'măsurat' : 'measured']
    : fitness.verdict === 'unsafe' ? ['var(--red)', ro ? 'nesigur' : 'unsafe']
      : ['var(--ink-2)', ro ? 'nemăsurat' : 'not measured'];
  return <Tag c={color}>{text}</Tag>;
}

/** Why, what to do, and the three measured things in plain words. */
export function FitnessFacts({ fitness, ro }: { fitness: Fitness | null; ro: boolean }) {
  if (!fitness) return null;
  const n = (value: number, digits = 0) => value.toLocaleString(ro ? 'ro-RO' : 'en-US', { maximumFractionDigits: digits });
  const gib = (value: number) => `${n(value / 1024 ** 3, 1)} GiB`;
  const { context, speed, memory } = fitness;
  const lines: string[] = [];
  if (context && count(context.measured)) {
    const of = count(context.reported) ? (ro ? ` din ${n(context.reported)} raportați de server` : ` of the ${n(context.reported)} the server reports`) : '';
    lines.push(ro ? `Context care chiar funcționează: ${n(context.measured)} tokeni${of}` : `Context that really works: ${n(context.measured)} tokens${of}`);
  }
  if (memory && count(memory.used_bytes) && memory.used_bytes > 0) {
    const extra = count(memory.file_bytes) && memory.used_bytes > memory.file_bytes ? memory.used_bytes - memory.file_bytes : 0;
    lines.push((ro ? `Memorie cât e încărcat: ${gib(memory.used_bytes)}` : `Memory while loaded: ${gib(memory.used_bytes)}`)
      + (extra ? (ro ? `, din care ${gib(extra)} pentru context` : `, of which ${gib(extra)} for the context`) : ''));
    if (count(memory.gpu_bytes)) {
      const share = memory.gpu_bytes / memory.used_bytes;
      lines.push(share > 0.99 ? (ro ? 'Este tot pe placa video' : 'All of it is on the graphics card')
        : share === 0 ? (ro ? 'Nimic pe placa video: lucrează procesorul, mai lent' : 'None on the graphics card: the processor does the work, which is slower')
          : ro ? `${n(share * 100)}% pe placa video; restul în memoria obișnuită, mai lentă` : `${n(share * 100)}% on the graphics card; the rest is in ordinary memory, which is slower`);
    }
  } else if (memory) {
    lines.push(ro ? 'Memorie: serverul nu spune cât ocupă modelul încărcat' : 'Memory: the server does not say what the loaded model takes');
  }
  if (speed && count(speed.writes) && speed.writes > 0) {
    const seconds = Math.max(1, Math.round(270 / speed.writes));
    const clock = speed.clock === 'server' ? '' : ro ? ' (cu tot cu așteptarea)' : ' (waiting included)';
    lines.push(ro ? `Viteză: scrie ${n(speed.writes, 1)} tokeni pe secundă${clock}; un răspuns de 200 de cuvinte durează cam ${seconds} s`
      : `Speed: writes ${n(speed.writes, 1)} tokens a second${clock}; an answer of 200 words takes about ${seconds} s`);
  }
  if (speed && count(speed.reads) && speed.reads > 0) {
    lines.push(ro ? `Citește ${n(speed.reads)} tokeni pe secundă` : `Reads ${n(speed.reads)} tokens a second`);
  }
  return <div data-testid="fitness" style={{ ...noteS, color: 'var(--ink-2)', whiteSpace: 'normal' }}>
    {fitness.reason && <div style={{ color: fitness.verdict === 'unsafe' ? 'var(--red)' : 'var(--ink-2)' }}>
      {`${fitness.reason}.${fitness.remedy ? ` ${fitness.remedy}.` : ''}`}
    </div>}
    {lines.map((line) => <div key={line}>{line}</div>)}
  </div>;
}

/** The running or last measurement, with its Stop button. */
export function MeasurementLine({ run, error, stop, ro }: { run: Run | null; error: string; stop: () => void; ro: boolean }) {
  if (error) return <div role="alert" style={{ ...noteS, color: 'var(--red)' }}>{error}</div>;
  if (!run || run.status === 'done') return null;
  const step = run.step === 'context' && run.tokens
    ? (ro ? `umple ${run.tokens.toLocaleString('ro-RO')} tokeni de context` : `filling ${run.tokens.toLocaleString('en-US')} tokens of context`)
    : (ro ? 'cronometrează un răspuns scurt' : 'timing a short answer');
  if (run.status === 'running') return <div role="status" data-testid="measurement" style={{ ...noteS, color: 'var(--amber)' }}>
    {`${ro ? 'Se măsoară' : 'Measuring'} ${run.model} · ${step} `}
    <button type="button" className="tool-btn" onClick={stop}>{ro ? 'Oprește' : 'Stop'}</button>
  </div>;
  return <div role="status" data-testid="measurement" style={{ ...noteS, color: 'var(--amber)' }}>
    {run.status === 'cancelled' ? (ro ? `Măsurarea ${run.model} a fost oprită; nu s-a salvat nimic` : `Measuring ${run.model} was stopped; nothing was saved`)
      : `${ro ? 'Nemăsurat' : 'Not measured'} · ${run.model} · ${run.detail}`}
  </div>;
}
