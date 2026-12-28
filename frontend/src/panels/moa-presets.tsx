import React, { useEffect, useRef, useState } from 'react';
import { opensWith } from '../romanian/words';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { Card, Tag } from '../panel-kit';
import { LABEL } from '../theme/type';

type MoAPreset = {
  name: string;
  model_id: string;
  description: string;
  proposers: string[];
  aggregator: string;
  min_quorum: number;
  timeout_s: number;
  temperature: number;
  pure_local: boolean;
  local_only?: boolean;
  proposer_max_tokens?: number;
  redact_proposals?: boolean;
  max_seconds?: number;
  max_output_tokens?: number;
  max_cost_usd?: number;
};

/** What one model did in a run. Counts and cost are null when no provider reported them. */
type MemberUse = {
  spec: string;
  model: string;
  latency_ms: number;
  asked?: boolean;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
};

type ProposerMetric = MemberUse & {
  mark?: number;
  why?: string;
  route: string;
  ok: boolean;
  tokens_est: number;
  reason?: string | null;
};

type MoATelemetry = {
  ts: number;
  preset: string;
  agent: string;
  ok: boolean;
  quorum_met: boolean;
  succeeded: number;
  min_quorum: number;
  total_proposers: number;
  proposer_wall_ms: number;
  sum_proposer_ms: number;
  parallel_speedup: number;
  total_ms: number;
  proposers: ProposerMetric[];
  aggregator?: MemberUse;
  cost_usd?: number | null;
  budget?: Budget;
};

/** What all models of one answer shared (H419); a limit of 0 is none. */
type Budget = {
  max_seconds: number;
  max_output_tokens: number;
  max_cost_usd: number;
  seconds: number;
  output_tokens: number;
  output_basis: string;
  cost_usd: number;
};

type MoACatalog = {
  presets: MoAPreset[];
  active: string | null;
  recent_runs: MoATelemetry[];
};

type MoARunResult = {
  ok: boolean;
  model: string;
  route: string;
  answer: string;
  telemetry?: MoATelemetry | null;
  said?: { mark: number; spec: string; model: string; text: string }[];
  differences?: { text: string; cites: number[] }[];
};

/** A member the model panel asks to put in the editor (H144): the owner reviews and saves. */
export type MoaSeed = { nonce: number; field: 'proposer' | 'aggregator'; spec: string };

const splitMembers = (text: string) => text.split(',').map((s) => s.trim()).filter(Boolean);

function formatError(err: unknown): string {
  const e = err as { status?: number; body?: { detail?: string; error?: string } };
  const detail = e?.body?.detail || e?.body?.error || 'request failed';
  return `refused · HTTP ${e?.status || 'error'} · ${detail}`;
}

const money = (cost: number | null | undefined) =>
  cost == null ? 'cost unknown' : cost === 0 ? 'no charge' : cost < 0.0001 ? 'under $0.0001' : `$${cost.toFixed(4)}`;
const tokens = (row: MemberUse) =>
  row.input_tokens == null || row.output_tokens == null ? 'tokens unknown'
    : `${row.input_tokens.toLocaleString('en-US')} in, ${row.output_tokens.toLocaleString('en-US')} out`;
const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

const dollars = (amount: number) => (amount === 0 ? '$0' : `$${Number(amount.toFixed(4))}`);

/** The budget of a preset, as the list shows it. */
function budgetWords(p: MoAPreset): string {
  const parts = [
    ...(p.max_seconds ? [`${p.max_seconds} s`] : []),
    ...(p.max_output_tokens ? [`${p.max_output_tokens.toLocaleString('en-US')} tokens`] : []),
    ...(p.max_cost_usd ? [dollars(p.max_cost_usd)] : []),
  ];
  return parts.length ? `budget ${parts.join(', ')}` : 'no budget';
}

function budgetUsed(b: Budget): string {
  const of = (used: string, limit: string) => (limit ? `${used} of ${limit}` : used);
  return [
    of(`${b.seconds.toFixed(1)} s`, b.max_seconds ? `${b.max_seconds} s` : ''),
    `${of(`${b.output_basis ? `${b.output_basis} ` : ''}${b.output_tokens.toLocaleString('en-US')}`,
      b.max_output_tokens ? b.max_output_tokens.toLocaleString('en-US') : '')} output tokens`,
    ...(b.max_cost_usd ? [of(b.cost_usd ? `up to ${money(b.cost_usd)}` : '$0', dollars(b.max_cost_usd))] : []),
  ].join(' · ');
}

/** Each model of a run: who it is, how long it took, what it used and what that cost. */
function RunMembers({ run }: { run: MoATelemetry }) {
  if (!run.aggregator || run.proposers.length === 0) return null;
  const line = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
  return (
    <ul aria-label="models of this answer" style={{ ...line, margin: '6px 0 0 16px' }}>
      {run.proposers.map((row, idx) => (
        <li key={`${row.spec}-${idx}`}>
          M{row.mark ?? idx + 1} · {row.spec} · {row.ok ? seconds(row.latency_ms) : row.why || row.reason || 'no answer'}
          {row.asked === false ? '' : ` · ${tokens(row)} · ${money(row.cost_usd)}`}
        </li>
      ))}
      <li>writer · {run.aggregator.spec} · {seconds(run.aggregator.latency_ms)} · {tokens(run.aggregator)} · {money(run.aggregator.cost_usd)}</li>
      <li>together · {seconds(run.total_ms)} · {money(run.cost_usd)}</li>
      {run.budget && <li>budget · {budgetUsed(run.budget)}</li>}
    </ul>
  );
}

export function MoaPresetsPanel({ seed = null }: { seed?: MoaSeed | null } = {}) {
  const [catalog, setCatalog] = useState<MoACatalog | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [name, setName] = useState('');
  const [proposers, setProposers] = useState('local,local-deep');
  const [aggregator, setAggregator] = useState('local-deep');
  const [description, setDescription] = useState('');
  const [minQuorum, setMinQuorum] = useState('2');
  const [timeoutS, setTimeoutS] = useState('45');
  const [temperature, setTemperature] = useState('0.6');
  const [proposerTokens, setProposerTokens] = useState('0');
  const [maxSeconds, setMaxSeconds] = useState('600');
  const [maxTokens, setMaxTokens] = useState('65536');
  const [maxCost, setMaxCost] = useState('0');
  const [localOnly, setLocalOnly] = useState(false);
  const [redact, setRedact] = useState(false);
  const editor = useRef<HTMLDivElement>(null);
  const [runPreset, setRunPreset] = useState('');
  const [runPrompt, setRunPrompt] = useState('');
  const [runResult, setRunResult] = useState<MoARunResult | null>(null);

  const reload = async () => {
    const data = await apiGet<MoACatalog>('/api/llm/moa/presets', { admin: true });
    setCatalog(data);
    if (!runPreset && data.presets.length > 0) {
      setRunPreset(data.active || data.presets[0].name);
    }
  };

  useEffect(() => {
    const read = () => { void reload().catch((err) => setNote(formatError(err))); };
    read();
    window.addEventListener('focus', read);       // `nerva moa` can change them too
    return () => window.removeEventListener('focus', read);
  }, []);

  useEffect(() => {
    if (!seed) return;
    if (seed.field === 'aggregator') setAggregator(seed.spec);
    else setProposers((now) => [...new Set([...splitMembers(now), seed.spec])].join(','));
    setNote(`${seed.spec} is in the editor below; review it and save the preset`);
    editor.current?.scrollIntoView?.({ block: 'nearest' });
  }, [seed]);

  const editPreset = (p: MoAPreset) => {
    setName(p.name);
    setDescription(p.description);
    setProposers(p.proposers.join(','));
    setAggregator(p.aggregator);
    setMinQuorum(String(p.min_quorum));
    setTimeoutS(String(p.timeout_s));
    setTemperature(String(p.temperature));
    setProposerTokens(String(p.proposer_max_tokens ?? 0));
    setMaxSeconds(String(p.max_seconds ?? 0));
    setMaxTokens(String(p.max_output_tokens ?? 0));
    setMaxCost(String(p.max_cost_usd ?? 0));
    setLocalOnly(!!p.local_only);
    setRedact(!!p.redact_proposals);
    setNote(`editing moa:${p.name}`);
    editor.current?.scrollIntoView?.({ block: 'nearest' });
  };

  const savePreset = async () => {
    const cleanName = name.trim();
    const cleanProps = splitMembers(proposers);
    const cleanAgg = aggregator.trim();
    if (!cleanName || cleanProps.length < 2 || !cleanAgg) {
      setNote('provide preset name, 2..6 comma-separated proposers, and an aggregator');
      return;
    }
    const heat = Number(temperature);
    if (!temperature.trim() || !Number.isFinite(heat) || heat < 0 || heat > 1.5) {
      setNote('temperature is a number from 0 to 1.5');
      return;
    }
    const limit = Number(proposerTokens.trim() || 0);
    if (!Number.isInteger(limit) || (limit !== 0 && (limit < 32 || limit > 16384))) {
      setNote('proposer tokens is 0 (no limit of its own) or a whole number from 32 to 16384');
      return;
    }
    const budget = [maxSeconds, maxTokens, maxCost].map((text) => Number(text.trim() || 0));
    if (budget.some((n) => !Number.isFinite(n) || n < 0) || !Number.isInteger(budget[1])) {
      setNote('a budget is a number, and 0 is no limit');
      return;
    }
    setBusy(true);
    setNote('');
    try {
      await apiPut(
        `/api/llm/moa/presets/${encodeURIComponent(cleanName)}`,
        {
          proposers: cleanProps,
          aggregator: cleanAgg,
          description: description.trim(),
          min_quorum: Math.max(1, Number(minQuorum) || 2),
          timeout_s: Math.max(2, Number(timeoutS) || 45),
          temperature: heat,
          ...(localOnly ? { local_only: true } : {}),
          ...(limit ? { proposer_max_tokens: limit } : {}),
          ...(redact ? { redact_proposals: true } : {}),
          max_seconds: budget[0],
          max_output_tokens: budget[1],
          max_cost_usd: budget[2],
        },
        { admin: true },
      );
      setName('');
      setDescription('');
      await reload();
      setRunPreset(cleanName);
      setNote(`saved moa:${cleanName}`);
    } catch (err) {
      setNote(formatError(err));
    } finally {
      setBusy(false);
    }
  };

  const setActive = async (target: string | null) => {
    setBusy(true);
    setNote('');
    try {
      await apiPost('/api/llm/moa/active', { name: target }, { admin: true });
      await reload();
      setNote(target ? `activated moa:${target}` : 'cleared active MoA preset');
    } catch (err) {
      setNote(formatError(err));
    } finally {
      setBusy(false);
    }
  };

  const removePreset = async (target: string) => {
    setBusy(true);
    setNote('');
    try {
      await apiDelete(`/api/llm/moa/presets/${encodeURIComponent(target)}`, { admin: true });
      await reload();
      setNote(`deleted moa:${target}`);
    } catch (err) {
      setNote(formatError(err));
    } finally {
      setBusy(false);
    }
  };

  const executeRun = async () => {
    const chosen = runPreset.trim() || catalog?.active || catalog?.presets[0]?.name || '';
    const promptText = runPrompt.trim();
    if (!chosen || !promptText) {
      setNote('select a preset and enter a prompt to synthesize');
      return;
    }
    setBusy(true);
    setNote('');
    try {
      const res = await apiPost<MoARunResult>(
        '/api/llm/moa/run',
        { preset: chosen, prompt: promptText, agent: 'jarvis' },
        { admin: true },
      );
      setRunResult(res);
      await reload();
      setNote(`synthesized via ${res.model} (${res.route})`);
    } catch (err) {
      setNote(formatError(err));
    } finally {
      setBusy(false);
    }
  };

  const presets = catalog?.presets || [];
  const active = catalog?.active || null;
  const recent = catalog?.recent_runs || [];

  return (
    <Card
      title="MOA · COMMITTEE PRESETS"
      live={catalog ? true : undefined}
      sub={active ? `active · moa:${active}` : `${presets.length} preset(s)`}
      onReload={() => { void reload(); }}
    >
      <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 8 }}>
        Several models answer one question: 2–6 proposers at once, each within the time limit, then the aggregator writes one reply and says where they differ. Each model costs what it costs alone. In chat, send <code>/moa {presets[0]?.name || 'name'} your question</code> or, for every message of a conversation, <code>/model moa:{presets[0]?.name || 'name'}</code>.
      </p>
      {/* Status lines, the active-committee sentence and the committee's answer are words, so
          they inherit the interface face (contract §5). The model id, the quorum telemetry and
          the run history (figures and log records) keep mono. */}
      {note && (
        <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'refused') ? 'var(--red)' : 'var(--amber)', marginBottom: 8 }}>
          {note}
        </div>
      )}

      {active && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)' }}>
            global active committee: moa:{active}
          </span>
          <button type="button" className="tool-btn" disabled={busy} onClick={() => { void setActive(null); }}>
            clear active
          </button>
        </div>
      )}

      <div style={{ display: 'grid', gap: 6, marginBottom: 12 }}>
        {presets.length === 0 && (
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>no MoA presets configured yet</div>
        )}
        {presets.map((p) => (
          <div
            key={p.name}
            style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', padding: '6px 8px', border: '1px solid var(--panel-line)', borderRadius: 4 }}
          >
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-meta)' }}>{p.model_id}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: p.pure_local ? 'var(--green)' : 'var(--amber)' }}>
              {p.local_only ? 'local-only' : p.pure_local ? 'local' : 'hybrid'}
            </span>
            {!p.pure_local && <span title="The prompt leaves this machine"><Tag c="var(--amber)">EGRESS</Tag></span>}
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
              [{p.proposers.join(', ')}] → {p.aggregator} · quorum {p.min_quorum}/{p.proposers.length} · {budgetWords(p)}
            </span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
              <button type="button" className="tool-btn" disabled={busy} onClick={() => editPreset(p)}>
                edit {p.name}
              </button>
              {active !== p.name && (
                <button type="button" className="tool-btn" disabled={busy} onClick={() => { void setActive(p.name); }}>
                  activate {p.name}
                </button>
              )}
              <button type="button" className="tool-btn" disabled={busy} onClick={() => { void removePreset(p.name); }}>
                delete {p.name}
              </button>
            </span>
          </div>
        ))}
      </div>

      <div ref={editor} style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 10, marginBottom: 12 }}>
        <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
          SAVE COMMITTEE PRESET
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 6, marginBottom: 6 }}>
          <input aria-label="preset name" placeholder="name (e.g. council)" value={name} onChange={(e) => setName(e.target.value)} />
          <input aria-label="proposer specs" placeholder="proposers (local,local-deep)" value={proposers} onChange={(e) => setProposers(e.target.value)} />
          <input aria-label="aggregator spec" placeholder="aggregator (local-deep)" value={aggregator} onChange={(e) => setAggregator(e.target.value)} />
          <input aria-label="minimum quorum" placeholder="min quorum" value={minQuorum} onChange={(e) => setMinQuorum(e.target.value)} />
          <input aria-label="member timeout seconds" placeholder="timeout (s)" value={timeoutS} onChange={(e) => setTimeoutS(e.target.value)} />
          <input aria-label="temperature" placeholder="temperature (0-1.5)" value={temperature} onChange={(e) => setTemperature(e.target.value)} />
          <input aria-label="proposer token limit" placeholder="proposer tokens (0: no limit)" value={proposerTokens} onChange={(e) => setProposerTokens(e.target.value)} />
          <input aria-label="preset description" placeholder="description" value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        <fieldset style={{ display: 'flex', gap: 10, flexWrap: 'wrap', border: 0, padding: 0, margin: '0 0 6px', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          <legend style={{ padding: 0 }}>Budget of one answer, shared by all its models. 0 is no limit.</legend>
          <label>seconds <input aria-label="budget seconds" value={maxSeconds} onChange={(e) => setMaxSeconds(e.target.value)} style={{ width: 80 }} /></label>
          <label>output tokens <input aria-label="budget output tokens" value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} style={{ width: 90 }} /></label>
          <label>dollars for cloud models <input aria-label="budget dollars" value={maxCost} onChange={(e) => setMaxCost(e.target.value)} style={{ width: 80 }} /></label>
        </fieldset>
        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
          <label><input type="checkbox" checked={localOnly} onChange={(e) => setLocalOnly(e.target.checked)} /> only models on this computer</label>
          <label><input type="checkbox" checked={redact} onChange={(e) => setRedact(e.target.checked)} /> hide secrets and personal data in proposals from the aggregator</label>
        </div>
        <button type="button" className="tool-btn" disabled={busy} onClick={() => { void savePreset(); }}>
          save preset
        </button>
      </div>

      <div style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 10 }}>
        <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
          SYNTHESIS TESTBENCH &amp; QUORUM TELEMETRY
        </div>
        <div style={{ display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap' }}>
          <input
            aria-label="preset to run"
            placeholder="preset name"
            value={runPreset}
            onChange={(e) => setRunPreset(e.target.value)}
            style={{ width: 160 }}
          />
          <input
            aria-label="committee prompt"
            placeholder="prompt to synthesize across proposers"
            value={runPrompt}
            onChange={(e) => setRunPrompt(e.target.value)}
            style={{ flex: 1, minWidth: 220 }}
          />
          <button type="button" className="tool-btn" disabled={busy} onClick={() => { void executeRun(); }}>
            run committee
          </button>
        </div>
        {runResult && (
          <div style={{ padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4, marginBottom: 8 }}>
            <div style={{ fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap' }}>{runResult.answer}</div>
            {runResult.telemetry && (
              <div style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
                quorum {runResult.telemetry.succeeded}/{runResult.telemetry.total_proposers} · speedup {runResult.telemetry.parallel_speedup}x · {runResult.telemetry.total_ms} ms
              </div>
            )}
            {(runResult.differences || []).length > 0 && (
              <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
                Where the models differ:
                <ul style={{ margin: '2px 0 0 16px' }}>{runResult.differences!.map((point, idx) => <li key={idx}>{point.text}</li>)}</ul>
              </div>
            )}
            {runResult.telemetry && <RunMembers run={runResult.telemetry} />}
            {(runResult.said || []).map((one) => (
              <details key={one.mark} style={{ fontSize: 'var(--n-fs-meta)' }}>
                <summary>M{one.mark} · {one.spec} said</summary>
                <div style={{ whiteSpace: 'pre-wrap' }}>{one.text}</div>
              </details>
            ))}
          </div>
        )}
        {recent.slice(0, 5).map((r, idx) => (
          <div key={`${r.preset}-${r.ts}-${idx}`} style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            moa:{r.preset} · {r.ok ? 'ok' : 'failed'} · quorum {r.succeeded}/{r.total_proposers} · speedup {r.parallel_speedup}x · {r.total_ms} ms{r.cost_usd === undefined ? '' : ` · ${money(r.cost_usd)}`}
          </div>
        ))}
      </div>
    </Card>
  );
}
