import React, { useEffect, useRef, useState } from 'react';
import { say } from './romanian/words';

import { apiGet, apiPost } from './api/client';
import { appUrl } from './base-path';
import { isWritten, pageDialog, PageQuestion, WrittenStepField, writtenStep, type PageDialog, type WrittenStep } from './browser-page-questions';
import { BrowserRecordings, useBrowserRecordings, videoSize } from './browser-recordings';
import { navigatePage } from './hud-routing';
import {
  DESKTOP_ACTIONS,
  DESKTOP_FOREGROUND_ACTIONS,
  DESKTOP_READ_ACTIONS,
  canonicalizeDesktopSteps,
  desktopPlanSignature,
  reduceDesktopOutcome,
  sanitizeDesktopResult,
  type CanonicalDesktopAction,
  type CanonicalDesktopStep,
  type DesktopOutcome,
  type SafeDesktopResult,
} from './operator-contract';
import {
  DesktopHoldBar, DesktopStepFields, EMPTY_DESKTOP_DRAFT, describeDesktopStep, desktopPrimaryLabel, draftedDesktopStep,
} from './operator-desktop';
import { note } from './panel-kit';
import { approvalQueued } from './preview/pages';
import { remember } from './preview/remembered';
import { LABEL, LABEL_STRONG } from './theme/type';

type BrowserAction = 'navigate' | 'extract' | 'click' | 'type' | 'submit';
type BrowserStep =
  | { action: 'navigate'; url: string }
  | { action: 'extract' | 'click' | 'submit'; selector: string }
  | { action: 'type'; selector: string; text: string };

interface BrowserCheckResult {
  allowed: boolean;
  reason: string;
}

interface BrowserPreviewRow {
  index: number;
  action: string;
  kind: string;
  decision: string;
  reason: string;
}

interface BrowserSessionView {
  id: string;
  origin: string;
  generation: number;
  refs: { ref: string; role: string; name: string }[];
  active: boolean;
  paused?: boolean;
  dialog?: PageDialog | null;
  expires_in: number;
}

interface BrowserTaskOutcome {
  status: string;
  ok?: boolean;
  steps?: number;
  reason?: string;
  detail?: string;
  error?: string;
  observations?: BrowserObservation[];
  observations_truncated?: boolean;
  recording?: string;
}

type BrowserObservation =
  | { action: 'console'; records: { level: string; text: string; source_origin: string }[];
      dropped?: number; truncated?: boolean }
  | { action: 'get_images'; images: { source_url: string; alt: string; width: number;
      height: number; fetchable: boolean; frame_origin: string; ref?: string }[];
      dropped?: number; truncated?: boolean }
  | { action: WrittenStep; text: string; dropped?: number; truncated?: boolean };

const OBSERVED: Record<string, string> = {
  console: 'Console', get_images: 'Visible images', read_js: 'Script read', execute_js: 'Script result',
  vision: 'The image model says',
};

function safeBrowserOrigin(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 253 || /[\u0000-\u0020\u007f]/.test(value)) return false;
  try {
    const parsed = new URL(value);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:')
      && !parsed.username && !parsed.password && parsed.pathname === '/' && !parsed.search && !parsed.hash;
  } catch { return false; }
}

function safeBrowserImageUrl(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 512 || /[\u0000-\u0020\u007f]/.test(value)) return false;
  if (!value) return true;
  try {
    const parsed = new URL(value);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:')
      && !parsed.username && !parsed.password && !parsed.hash;
  } catch { return false; }
}

function safeBrowserObservations(value: unknown): BrowserObservation[] {
  if (!Array.isArray(value)) return [];
  return value.slice(0, 20).flatMap((raw): BrowserObservation[] => {
    if (!isRecord(raw)) return [];
    const dropped = Number.isSafeInteger(raw.dropped) && Number(raw.dropped) >= 0
      ? { dropped: Math.min(Number(raw.dropped), 1_000_000) } : {};
    const truncated = typeof raw.truncated === 'boolean' ? { truncated: raw.truncated } : {};
    if (raw.action === 'console' && Array.isArray(raw.records)) {
      const records = raw.records.slice(0, 32).filter((item) => isRecord(item)
        && ['log', 'info', 'warning', 'error', 'debug', 'other'].includes(String(item.level))
        && typeof item.text === 'string' && item.text.length <= 512
        && (item.source_origin === '' || safeBrowserOrigin(item.source_origin)))
        .map((item) => ({ level: String(item.level), text: String(item.text),
          source_origin: String(item.source_origin) }));
      return [{ action: 'console', records, ...dropped, ...truncated }];
    }
    if (raw.action === 'get_images' && Array.isArray(raw.images)) {
      const images = raw.images.slice(0, 24).filter((item) => isRecord(item)
        && typeof item.alt === 'string' && item.alt.length <= 128
        && safeBrowserImageUrl(item.source_url)
        && safeBrowserOrigin(item.frame_origin)
        && typeof item.fetchable === 'boolean'
        && Number.isSafeInteger(item.width) && Number(item.width) >= 0 && Number(item.width) <= 100_000
        && Number.isSafeInteger(item.height) && Number(item.height) >= 0 && Number(item.height) <= 100_000)
        .map((item) => ({ alt: String(item.alt), source_url: String(item.source_url),
          frame_origin: String(item.frame_origin), fetchable: item.fetchable === true,
          width: Number(item.width), height: Number(item.height),
          ...(typeof item.ref === 'string' && /^@e[1-9][0-9]{0,5}$/.test(item.ref)
            ? { ref: item.ref } : {}) }));
      return [{ action: 'get_images', images, ...dropped, ...truncated }];
    }
    if (typeof raw.action === 'string' && isWritten(raw.action) && typeof raw.text === 'string') {
      return [{ action: raw.action, text: raw.text.slice(0, 4_000), ...truncated }];
    }
    return [];
  });
}

interface DesktopPreviewRow {
  action: string;
  decision: string;
}

interface DesktopGrant {
  signature: string;
  snapshot: CanonicalDesktopStep[];
}

interface DesktopOutcomeView {
  outcome: DesktopOutcome | 'unknown';
  result: SafeDesktopResult;
  error?: string;
}

const MAX_STEPS = 20;
const MAX_URL = 2_000;
const MAX_DOMAIN = 253;
const KEYS_EXAMPLE = 'ctrl+s';
const MAX_SELECTOR = 512;
const MAX_TYPE_TEXT = 4_000;

const MAX_REASON = 240;
const BROWSER_DECISIONS = new Set(['run', 'approve', 'block']);

/* Identifiers only (contract §5): domains, URLs, selectors, plan steps, console records.
   Messages, statuses and explanations take panel-kit's `note`. */
const mono: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-meta)' };
const inputStyle: React.CSSProperties = {
  background: 'var(--surface)',
  color: 'var(--ink)',
  border: '1px solid var(--panel-line)',
  borderRadius: 4,
  padding: 5,
  ...mono,
};
const fieldsetStyle: React.CSSProperties = {
  border: '1px solid var(--panel-line)',
  borderRadius: 4,
  padding: 10,
  margin: '0 0 10px',
};
const rowStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  padding: '5px 0',
  borderBottom: '1px solid var(--panel-line)',
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function boundedString(value: unknown, cap: number): string {
  return typeof value === 'string' ? value.slice(0, cap) : '';
}

function boundedError(error: unknown): string {
  if (error instanceof Error && error.message) return error.message.slice(0, MAX_REASON);
  return 'request_failed';
}

/** The run's video in one line: its file, or why there is none. */
function describeRecording(value: unknown): string {
  if (!isRecord(value)) return '';
  if (typeof value.file === 'string' && typeof value.bytes === 'number') {
    return `Video: ${value.file.slice(0, 64)} · ${videoSize(value.bytes)}${value.stopped_early === true ? ' · stopped at the size limit' : ''}`;
  }
  return `No video was kept: ${boundedString(value.reason, 64) || 'unknown'}`;
}

function describeBrowserStep(step: BrowserStep): string {
  if (step.action === 'navigate') return `navigate · ${step.url}`;
  if (step.action === 'type') return `type · ${step.selector}`;
  return `${step.action} · ${step.selector}`;
}

function cloneBrowserPlan(plan: BrowserStep[]): BrowserStep[] {
  return plan.map((step) => {
    if (step.action === 'navigate') return { action: 'navigate', url: step.url };
    if (step.action === 'type') return { action: 'type', selector: step.selector, text: step.text };
    return { action: step.action, selector: step.selector };
  });
}

function browserCheckSignature(url: string, allowlist: string[]): string {
  return JSON.stringify({ url: url.trim(), allowlist: [...allowlist] });
}

function browserPreviewSignature(allowlist: string[], plan: BrowserStep[]): string {
  return JSON.stringify({ allowlist: [...allowlist], plan: cloneBrowserPlan(plan) });
}

function sanitizeBrowserPreview(value: unknown, snapshot: BrowserStep[]): BrowserPreviewRow[] | null {
  if (
    !isRecord(value)
    || !Array.isArray(value.steps)
    || value.steps.length !== snapshot.length
  ) return null;
  const rows: BrowserPreviewRow[] = [];
  for (let index = 0; index < snapshot.length; index += 1) {
    const raw = value.steps[index];
    if (
      !isRecord(raw)
      || raw.index !== index
      || typeof raw.action !== 'string'
      || raw.action !== snapshot[index].action
      || typeof raw.decision !== 'string'
      || !BROWSER_DECISIONS.has(raw.decision)
      || typeof raw.reason !== 'string'
    ) return null;
    rows.push({
      index,
      action: snapshot[index].action,
      kind: boundedString(raw.kind, 32),
      decision: boundedString(raw.decision, 32),
      reason: boundedString(raw.reason, MAX_REASON),
    });
  }
  return rows;
}

function sanitizeDesktopPreview(value: unknown, snapshot: CanonicalDesktopStep[]): DesktopPreviewRow[] | null {
  if (
    !isRecord(value)
    || ('ok' in value && typeof value.ok !== 'boolean')
    || value.ok === false
    || !Array.isArray(value.steps)
    || value.steps.length !== snapshot.length
  ) {
    return null;
  }
  const rows: DesktopPreviewRow[] = [];
  for (let index = 0; index < snapshot.length; index += 1) {
    const raw = value.steps[index];
    const action = snapshot[index].action;
    const expectedMutating = !DESKTOP_READ_ACTIONS.has(action);
    if (
      !isRecord(raw)
      || typeof raw.action !== 'string'
      || raw.action.trim().toLowerCase() !== action
      || typeof raw.mutating !== 'boolean'
      || typeof raw.requires_approval !== 'boolean'
      || typeof raw.would_run !== 'boolean'
      || raw.mutating !== expectedMutating
      || raw.requires_approval !== expectedMutating
      || raw.would_run !== !expectedMutating
    ) {
      return null;
    }
    rows.push({ action, decision: expectedMutating ? 'approval required' : 'would run' });
  }
  return rows;
}

function Alert({ value }: { value: string | null }) {
  return value ? <div role="alert" style={{ ...note, color: 'var(--red)', marginTop: 8 }}>{value}</div> : null;
}

function BrowserResult({ check, preview }: {
  check: BrowserCheckResult | null;
  preview: BrowserPreviewRow[] | null;
}) {
  return (
    <>
      {check && (
        <div role="status" aria-label="browser check result" style={{ ...note, marginTop: 8, color: check.allowed ? 'var(--green)' : 'var(--amber)' }}>
          {check.allowed ? 'Allowed' : 'Blocked'}{check.reason ? <> · <span>{check.reason}</span></> : null}
        </div>
      )}
      {preview && (
        <div role="status" style={{ marginTop: 8 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>Policy dry run · preview only</div>
          <ol aria-label="browser preview result" style={{ margin: '4px 0 0', paddingLeft: 22 }}>
            {preview.map((row) => (
              <li key={`${row.index}:${row.action}`} style={note}>
                {[row.action || 'unknown', row.decision || row.kind || 'previewed'].filter(Boolean).join(' · ')}
                {row.reason ? <> · <span>{row.reason}</span></> : null}
              </li>
            ))}
          </ol>
        </div>
      )}
    </>
  );
}

function DesktopOutcomeRegion({ value }: { value: DesktopOutcomeView | null }) {
  if (!value) return null;
  const { outcome, result } = value;
  let headline = '';
  if (outcome === 'proposed') headline = 'Preview only · nothing executed';
  if (outcome === 'queued') headline = `Queued · task ${result.task_id || 'pending'} · Decision Inbox`;
  if (outcome === 'blocked') headline = `Blocked${result.reason ? ` · ${result.reason}` : ''}`;
  if (outcome === 'failed') headline = `Failed${result.reason ? ` · ${result.reason}` : ''}`;
  if (outcome === 'partial') headline = 'Partial';
  if (outcome === 'executed') headline = 'Executed';
  if (outcome === 'unknown') headline = 'Submission outcome unknown';

  return (
    <div role={outcome === 'unknown' ? 'alert' : 'status'} aria-label="desktop outcome" style={{ marginTop: 8 }}>
      <div style={{ ...note, color: outcome === 'executed' ? 'var(--green)' : outcome === 'unknown' ? 'var(--red)' : 'var(--amber)' }}>{headline}</div>
      {(outcome === 'blocked' || outcome === 'failed') && result.detail && (
        <div style={{ ...note, color: 'var(--ink-2)', marginTop: 4 }}>{result.detail}</div>
      )}
      {outcome === 'unknown' && (
        <>
          <div role="note" aria-label="submission error detail" style={{ ...note, color: 'var(--ink-2)', marginTop: 4 }}>
            {value.error || 'request_failed'}
          </div>
          <div style={{ ...note, color: 'var(--amber)', marginTop: 4 }}>
            Check Decision Inbox before any retry
          </div>
          <div style={{ ...note, color: 'var(--red)', marginTop: 4 }}>
            Do not resubmit until the prior attempt is checked
          </div>
        </>
      )}
      {outcome === 'partial' && (
        <div style={{ ...note, color: 'var(--red)', marginTop: 4 }}>
          Do not retry the whole plan: some steps already ran
        </div>
      )}
      {result.ran.length > 0 && (
        <ol aria-label="desktop outcome steps" style={{ margin: '5px 0 0', paddingLeft: 22 }}>
          {result.ran.map((step, index) => (
            <li key={`${index}:${step.action || 'unknown'}`} style={note}>
              <span>{[step.action || 'unknown', step.status, step.reason].filter(Boolean).join(' · ')}</span>
              {step.detail && <div style={{ color: 'var(--ink-2)' }}>{step.detail}</div>}
              {step.result?.focusKept === false && <div style={{ color: 'var(--ink-2)' }}>The program came to the front of the screen.</div>}
              {step.result?.open?.map((line, at) => <div key={at} style={{ color: 'var(--ink-2)' }}>{line}</div>)}
              {step.result?.text && <div style={{ color: 'var(--ink-2)' }}>{step.result.text}</div>}
              {step.result?.element && (
                <div style={{ color: 'var(--ink-2)' }}>
                  {[step.result.element.role, step.result.element.name].filter(Boolean).join(' · ')}
                </div>
              )}
              {step.result?.elements?.map((element, elementIndex) => (
                <div key={elementIndex} style={{ color: 'var(--ink-2)' }}>
                  {[element.role, element.name].filter(Boolean).join(' · ')}
                </div>
              ))}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function OperatorPanel() {
  const [browserUrl, setBrowserUrl] = useState('');
  const browserUrlRef = useRef('');
  const [domainDraft, setDomainDraft] = useState('');
  const [allowlist, setAllowlist] = useState<string[]>([]);
  const allowlistRef = useRef<string[]>([]);
  const [browserAction, setBrowserAction] = useState<BrowserAction>('navigate');
  const [browserPrimary, setBrowserPrimary] = useState('');
  const [browserTypeText, setBrowserTypeText] = useState('');
  const [browserPlan, setBrowserPlan] = useState<BrowserStep[]>([]);
  const browserPlanRef = useRef<BrowserStep[]>([]);
  const browserCheckRevisionRef = useRef(0);
  const browserPreviewRevisionRef = useRef(0);
  const browserCheckRequestRef = useRef(0);
  const browserPreviewRequestRef = useRef(0);
  const [browserBusy, setBrowserBusy] = useState<'check' | 'preview' | 'run' | 'session' | null>(null);
  const [browserError, setBrowserError] = useState<string | null>(null);
  const [recordRun, setRecordRun] = useState(false);
  const [browserAvailable, setBrowserAvailable] = useState(false);
  const [browserOwnerAvailable, setBrowserOwnerAvailable] = useState(false);
  const [browserRunTaskId, setBrowserRunTaskId] = useState<number | null>(null);
  const [browserTaskOutcome, setBrowserTaskOutcome] = useState<BrowserTaskOutcome | null>(null);
  const [browserCheck, setBrowserCheck] = useState<BrowserCheckResult | null>(null);
  const [browserPreview, setBrowserPreview] = useState<BrowserPreviewRow[] | null>(null);
  const [browserSessions, setBrowserSessions] = useState<BrowserSessionView[]>([]);
  const [browserSessionId, setBrowserSessionId] = useState('');
  const [browserSessionNotice, setBrowserSessionNotice] = useState<{ id: string; text: string } | null>(null);
  const [browserSessionAction, setBrowserSessionAction] = useState<'snapshot' | 'console' | 'get_images' | 'click' | 'scroll' | 'back' | 'press' | WrittenStep>('snapshot');
  const [browserSessionWords, setBrowserSessionWords] = useState('');
  const [browserSessionRef, setBrowserSessionRef] = useState('');
  const shownSessionRef = useRef('');
  useEffect(() => {
    // Refs restart at @e1 in every session: whenever another session is selected (a poll
    // replacing one that ended, a close, a pick), the ref chosen on the old one is dropped
    // rather than queued against the new one (review of #1321).
    if (shownSessionRef.current !== browserSessionId) {
      shownSessionRef.current = browserSessionId;
      setBrowserSessionRef('');
    }
  }, [browserSessionId]);
  const [browserSessionKey, setBrowserSessionKey] = useState('Enter');
  const [browserSessionDirection, setBrowserSessionDirection] = useState<'up' | 'down'>('down');
  const selectedBrowserSession = browserSessions.find((item) => item.id === browserSessionId);

  const refreshBrowserSessions = async (live = () => true) => {
    try {
      const value = await apiGet('/api/browser/sessions', { admin: true });
      if (!live()) return;
      if (!isRecord(value) || !Array.isArray(value.sessions)) {
        setBrowserOwnerAvailable(false);
        return;
      }
      setBrowserOwnerAvailable(true);
      const safe = value.sessions.filter((item): item is BrowserSessionView =>
        isRecord(item) && typeof item.id === 'string' && /^[0-9a-f]{32}$/.test(item.id)
        && typeof item.origin === 'string' && Number.isSafeInteger(item.generation)
        && Array.isArray(item.refs) && typeof item.active === 'boolean'
        && (item.paused === undefined || typeof item.paused === 'boolean')
        && typeof item.expires_in === 'number').slice(0, 4).map((item) => ({ ...item, dialog: pageDialog(item.dialog) }));
      setBrowserSessions(safe);
      setBrowserSessionId((old) => safe.some((item) => item.id === old) ? old : (safe[0]?.id || ''));
    } catch {
      if (live()) { setBrowserSessions([]); setBrowserOwnerAvailable(false); }
    }
  };

  useEffect(() => {
    let live = true;
    const refresh = () => apiGet('/api/browser/status').then((value) => {
      if (live) setBrowserAvailable(isRecord(value) && value.available === true);
    }).catch(() => { if (live) setBrowserAvailable(false); });
    const refreshSessions = () => refreshBrowserSessions(() => live);
    void refresh();
    void refreshSessions();
    const timer = window.setInterval(() => { void refresh(); void refreshSessions(); }, 5_000);
    return () => { live = false; window.clearInterval(timer); };
  }, []);

  useEffect(() => {
    if (browserRunTaskId === null) return;
    let live = true;
    const refresh = () => apiGet(`/api/browser/tasks/${browserRunTaskId}`, { admin: true }).then((value) => {
      if (!live || !isRecord(value) || value.found !== true || typeof value.status !== 'string') return;
      setBrowserTaskOutcome({ status: value.status.slice(0, 32),
        ...(typeof value.ok === 'boolean' ? { ok: value.ok } : {}),
        ...(Number.isSafeInteger(value.steps) && Number(value.steps) >= 0 ? { steps: Number(value.steps) } : {}),
        ...(typeof value.reason === 'string' ? { reason: value.reason.slice(0, MAX_REASON) } : {}),
        ...(typeof value.detail === 'string' ? { detail: value.detail.slice(0, 600) } : {}),
        ...(typeof value.error === 'string' ? { error: value.error.slice(0, 300) } : {}),
        ...(Array.isArray(value.observations) ? { observations: safeBrowserObservations(value.observations) } : {}),
        ...(typeof value.observations_truncated === 'boolean'
          ? { observations_truncated: value.observations_truncated } : {}),
        ...(isRecord(value.recording) ? { recording: describeRecording(value.recording) } : {}),
      });
    }).catch(() => { /* A missing task never becomes a success claim. */ });
    void refresh();
    const timer = window.setInterval(() => { void refresh(); }, 5_000);
    return () => { live = false; window.clearInterval(timer); };
  }, [browserRunTaskId]);
  const recordings = useBrowserRecordings();
  // A finished run may have added a video.
  useEffect(() => { if (browserTaskOutcome?.recording) void recordings.reload(); }, [browserTaskOutcome?.recording]); // eslint-disable-line react-hooks/exhaustive-deps

  const [desktopAction, setDesktopAction] = useState<CanonicalDesktopAction>('read');
  const [desktopPrimary, setDesktopPrimary] = useState('');
  const [desktopTypeText, setDesktopTypeText] = useState('');
  const [desktopDraft, setDesktopDraft] = useState(EMPTY_DESKTOP_DRAFT);
  const [desktopSteps, setDesktopSteps] = useState<CanonicalDesktopStep[]>([]);
  const desktopStepsRef = useRef<CanonicalDesktopStep[]>([]);
  const desktopRevisionRef = useRef(0);
  const previewRequestRef = useRef(0);
  const [desktopBusy, setDesktopBusy] = useState<'preview' | 'run' | null>(null);
  const [desktopError, setDesktopError] = useState<string | null>(null);
  const [desktopPreview, setDesktopPreview] = useState<DesktopPreviewRow[] | null>(null);
  const [desktopGrant, setDesktopGrant] = useState<DesktopGrant | null>(null);
  const [desktopOutcome, setDesktopOutcome] = useState<DesktopOutcomeView | null>(null);

  const replaceBrowserUrl = (next: string) => {
    browserUrlRef.current = next;
    browserCheckRevisionRef.current += 1;
    setBrowserUrl(next);
    setBrowserCheck(null);
    setBrowserError(null);
  };

  const replaceAllowlist = (next: string[]) => {
    const snapshot = [...next];
    allowlistRef.current = snapshot;
    browserCheckRevisionRef.current += 1;
    browserPreviewRevisionRef.current += 1;
    setAllowlist(snapshot);
    setBrowserCheck(null);
    setBrowserPreview(null);
    setBrowserError(null);
  };

  const replaceBrowserPlan = (next: BrowserStep[]) => {
    const snapshot = cloneBrowserPlan(next);
    browserPlanRef.current = snapshot;
    browserPreviewRevisionRef.current += 1;
    setBrowserPlan(snapshot);
    setBrowserRunTaskId(null);
    setBrowserPreview(null);
    setBrowserError(null);
  };

  const replaceDesktopSteps = (next: CanonicalDesktopStep[]) => {
    const canonical = next.length ? canonicalizeDesktopSteps(next) : [];
    desktopStepsRef.current = canonical;
    desktopRevisionRef.current += 1;
    setDesktopSteps(canonical);
    setDesktopGrant(null);
    setDesktopPreview(null);
    setDesktopOutcome(null);
    setDesktopError(null);
  };

  const addDomain = () => {
    setBrowserError(null);
    const domain = domainDraft.trim();
    if (!domain) return setBrowserError('Enter an explicit allowlisted domain');
    if (domain.length > MAX_DOMAIN) return setBrowserError('Domains are capped at 253 characters');
    if (allowlistRef.current.length >= MAX_STEPS) return setBrowserError('The Operator allowlist is capped at 20 entries');
    replaceAllowlist([...allowlistRef.current, domain]);
    setDomainDraft('');
  };

  const addBrowserStep = () => {
    setBrowserError(null);
    if (browserPlanRef.current.length >= MAX_STEPS) return setBrowserError('Browser plans are capped at 20 steps');
    const primary = browserPrimary.trim();
    if (!primary) return setBrowserError(browserAction === 'navigate' ? 'Enter a browser step URL' : 'Enter a selector');
    let step: BrowserStep;
    if (browserAction === 'navigate') {
      if (browserPrimary.length > MAX_URL) return setBrowserError('Browser URLs are capped at 2,000 characters');
      step = { action: 'navigate', url: primary };
    } else {
      if (primary.length > MAX_SELECTOR) return setBrowserError('Browser selectors are capped at 512 characters');
      if (browserAction === 'type') {
        if (browserTypeText.length > MAX_TYPE_TEXT) return setBrowserError('Browser type text is capped at 4,000 characters');
        step = { action: 'type', selector: primary, text: browserTypeText };
      } else {
        step = { action: browserAction, selector: primary };
      }
    }
    replaceBrowserPlan([...browserPlanRef.current, step]);
    setBrowserPrimary('');
    setBrowserTypeText('');
  };

  const validateBrowserBoundary = (): string | null => {
    if (allowlistRef.current.length === 0) return 'Empty allowlist is fail-closed; add an explicit domain first';
    if (allowlistRef.current.length > MAX_STEPS) return 'The Operator allowlist is capped at 20 entries';
    return null;
  };

  const checkPolicy = async () => {
    setBrowserError(null);
    setBrowserCheck(null);
    const boundaryError = validateBrowserBoundary();
    if (boundaryError) return setBrowserError(boundaryError);
    const urlSnapshot = browserUrlRef.current.trim();
    if (!urlSnapshot) return setBrowserError('Enter a browser URL');
    if (browserUrlRef.current.length > MAX_URL) return setBrowserError('Browser URLs are capped at 2,000 characters');
    const allowlistSnapshot = [...allowlistRef.current];
    const signature = browserCheckSignature(urlSnapshot, allowlistSnapshot);
    const revision = browserCheckRevisionRef.current;
    const requestId = browserCheckRequestRef.current + 1;
    browserCheckRequestRef.current = requestId;
    const isCurrent = () => revision === browserCheckRevisionRef.current
      && requestId === browserCheckRequestRef.current
      && signature === browserCheckSignature(browserUrlRef.current, allowlistRef.current);
    setBrowserBusy('check');
    try {
      const raw = await apiPost('/api/browser/check', { url: urlSnapshot, allowlist: allowlistSnapshot });
      if (!isCurrent()) return;
      if (!isRecord(raw) || typeof raw.allowed !== 'boolean') throw new Error('Invalid browser policy response');
      setBrowserCheck({ allowed: raw.allowed, reason: boundedString(raw.reason, MAX_REASON) });
    } catch (error) {
      if (isCurrent()) setBrowserError(boundedError(error));
    } finally {
      if (requestId === browserCheckRequestRef.current) setBrowserBusy(null);
    }
  };

  const previewBrowserPlan = async () => {
    setBrowserError(null);
    setBrowserPreview(null);
    const boundaryError = validateBrowserBoundary();
    if (boundaryError) return setBrowserError(boundaryError);
    if (!browserPlanRef.current.length) return setBrowserError('Add at least one browser step');
    const allowlistSnapshot = [...allowlistRef.current];
    const storedSnapshot = cloneBrowserPlan(browserPlanRef.current);
    const requestSnapshot = cloneBrowserPlan(browserPlanRef.current);
    const signature = browserPreviewSignature(allowlistSnapshot, storedSnapshot);
    const revision = browserPreviewRevisionRef.current;
    const requestId = browserPreviewRequestRef.current + 1;
    browserPreviewRequestRef.current = requestId;
    const isCurrent = () => revision === browserPreviewRevisionRef.current
      && requestId === browserPreviewRequestRef.current
      && signature === browserPreviewSignature(allowlistRef.current, browserPlanRef.current);
    setBrowserBusy('preview');
    try {
      const raw = await apiPost('/api/browser/plan/preview', {
        allowlist: allowlistSnapshot,
        plan: requestSnapshot,
      });
      if (!isCurrent()) return;
      const safe = sanitizeBrowserPreview(raw, storedSnapshot);
      if (!safe) throw new Error('Invalid browser preview response');
      setBrowserPreview(safe);
    } catch (error) {
      if (isCurrent()) setBrowserError(boundedError(error));
    } finally {
      if (requestId === browserPreviewRequestRef.current) setBrowserBusy(null);
    }
  };

  const runBrowserPlan = async () => {
    setBrowserError(null);
    setBrowserRunTaskId(null);
    setBrowserTaskOutcome(null);
    if (!browserAvailable) return setBrowserError('Browser execution is unavailable on this server');
    const stored = cloneBrowserPlan(browserPlanRef.current);
    if (!stored.length || stored[0].action !== 'navigate') {
      return setBrowserError('Start with a browser navigation step');
    }
    const revision = browserPreviewRevisionRef.current;
    setBrowserBusy('run');
    try {
      const readiness = await apiGet('/api/browser/status');
      if (!isRecord(readiness) || readiness.available !== true) {
        setBrowserAvailable(false);
        throw new Error('Browser execution is unavailable on this server');
      }
      // Execution policy and pinned hosts are resolved by the server. The editable
      // dry-run allowlist is intentionally absent from this request.
      const record = recordRun && recordings.state?.available === true;
      const raw = await apiPost('/api/toolrpc/call',
        { tool: 'browser_run', args: { steps: stored, ...(record ? { record: true } : {}) } },
        { accept: approvalQueued });
      setRecordRun(false);        // the box is for one run
      if (revision !== browserPreviewRevisionRef.current) return;
      if (!isRecord(raw) || raw.reason !== 'approval_required'
          || !Number.isSafeInteger(raw.task_id) || Number(raw.task_id) <= 0) {
        throw new Error('Browser approval task was not confirmed');
      }
      setBrowserRunTaskId(Number(raw.task_id));
    } catch (error) {
      if (revision !== browserPreviewRevisionRef.current) return;
      const body = isRecord(error) ? error.body : null;
      if (isRecord(body) && body.reason === 'approval_required'
          && Number.isSafeInteger(body.task_id) && Number(body.task_id) > 0) {
        setBrowserRunTaskId(Number(body.task_id));
        setRecordRun(false);
      } else {
        setBrowserError(isRecord(body) && typeof body.reason === 'string'
          ? boundedString(body.detail, 300) || body.reason.slice(0, MAX_REASON) : boundedError(error));
      }
    } finally {
      setBrowserBusy(null);
    }
  };

  const queueBrowserSession = async (args: Record<string, unknown>) => {
    setBrowserError(null);
    setBrowserRunTaskId(null);
    setBrowserTaskOutcome(null);
    setBrowserBusy('session');
    try {
      const raw = await apiPost('/api/toolrpc/call', { tool: 'browser_run', args }, { accept: approvalQueued });
      if (!isRecord(raw) || raw.reason !== 'approval_required'
          || !Number.isSafeInteger(raw.task_id) || Number(raw.task_id) <= 0) {
        throw new Error('Browser approval task was not confirmed');
      }
      setBrowserRunTaskId(Number(raw.task_id));
    } catch (error) {
      const body = isRecord(error) ? error.body : null;
      if (isRecord(body) && body.reason === 'approval_required'
          && Number.isSafeInteger(body.task_id) && Number(body.task_id) > 0) {
        setBrowserRunTaskId(Number(body.task_id));
      } else {
        setBrowserError(isRecord(body) && typeof body.reason === 'string'
          ? boundedString(body.detail, 400) || body.reason.slice(0, MAX_REASON) : boundedError(error));
      }
    } finally {
      setBrowserBusy(null);
    }
  };

  const startBrowserSession = () => {
    const first = browserPlanRef.current[0];
    if (!first || first.action !== 'navigate' || !browserAvailable || !browserOwnerAvailable) {
      setBrowserError('Start with a browser navigation step');
      return;
    }
    void queueBrowserSession({ mode: 'start', steps: [first, { action: 'snapshot' }] });
  };

  const actBrowserSession = () => {
    if (!browserSessionId) return setBrowserError('Select a live browser session');
    const action = browserSessionAction;
    const live = browserSessions.find((item) => item.id === browserSessionId);
    if (live?.paused) return setBrowserError('Session paused for handoff / Sesiune în pauză pentru predare');
    if (isWritten(action)) {
      if (!browserSessionWords.trim()) return setBrowserError(say(action === 'vision' ? 'Enter a question' : 'Enter a script'));
      return void queueBrowserSession({ mode: 'act', session_id: browserSessionId, steps: [writtenStep(action, browserSessionWords)] });
    }
    if (!['snapshot', 'console', 'get_images', 'back'].includes(action)
        && (!/^@e[1-9][0-9]{0,5}$/.test(browserSessionRef)
          || !live?.refs.some((item) => isRecord(item) && item.ref === browserSessionRef))) {
      return setBrowserError('Select a live element reference');
    }
    const step = ['snapshot', 'console', 'get_images', 'back'].includes(action) ? { action }
      : action === 'press' ? { action, ref: browserSessionRef, key: browserSessionKey }
      : action === 'scroll' ? { action, ref: browserSessionRef, direction: browserSessionDirection, pixels: 300 }
      : { action, ref: browserSessionRef };
    void queueBrowserSession({ mode: 'act', session_id: browserSessionId, steps: [step] });
  };

  const toggleBrowserHandoff = async () => {
    const session = selectedBrowserSession;
    if (!session || browserBusy !== null) return;
    const paused = session.paused !== true;
    setBrowserError(null);
    setBrowserSessionNotice(null);
    setBrowserBusy('session');
    try {
      const value = await apiPost(`/api/browser/sessions/${session.id}/handoff`,
        { paused, expected_generation: session.generation }, { admin: true });
      if (!isRecord(value) || value.paused !== paused || !Number.isSafeInteger(value.generation)
          || Number(value.generation) <= session.generation) {
        throw new Error('Invalid handoff response');
      }
      setBrowserSessions((old) => old.map((item) => item.id === session.id
        ? { ...item, paused, generation: Number(value.generation) } : item));
      await refreshBrowserSessions();
      setBrowserSessionNotice({ id: session.id, text: paused
        ? 'Paused for handoff / Pauză pentru predare'
        : 'Session resumed; all interactions still require approval / Sesiune reluată; toate interacțiunile necesită aprobare' });
    } catch (error) {
      if (isRecord(error) && error.status === 409) {
        await refreshBrowserSessions();
        setBrowserSessionNotice({ id: session.id,
          text: 'Session busy or changed; refreshed state. Review before retry / Sesiune ocupată sau schimbată; verifică starea înainte de a reîncerca' });
      } else {
        setBrowserError(boundedError(error));
      }
    } finally {
      setBrowserBusy(null);
    }
  };

  const closeBrowserSession = async () => {
    if (!browserSessionId) return;
    setBrowserBusy('session');
    try {
      await apiPost(`/api/browser/sessions/${browserSessionId}/close`, {}, { admin: true });
      setBrowserSessions((old) => old.filter((item) => item.id !== browserSessionId));
      setBrowserSessionId('');
      setBrowserSessionRef('');
    } catch (error) {
      setBrowserError(boundedError(error));
    } finally {
      setBrowserBusy(null);
    }
  };

  const addDesktopStep = () => {
    setDesktopError(null);
    if (desktopStepsRef.current.length >= MAX_STEPS) return setDesktopError('Desktop plans are capped at 20 steps');
    const primary = desktopPrimary.trim();
    if (!primary && desktopPrimaryLabel(desktopAction)) return setDesktopError('Enter the required desktop target');
    if (primary.length > MAX_SELECTOR) return setDesktopError('Desktop query and name fields are capped at 512 characters');
    if (desktopAction === 'type' && desktopTypeText.length > MAX_TYPE_TEXT) {
      return setDesktopError('Desktop type text is capped at 4,000 characters');
    }
    if (DESKTOP_FOREGROUND_ACTIONS.has(desktopAction) && !desktopDraft.foreground) {
      return setDesktopError('This action takes the front of the screen or the pointer. Tick the box that allows it');
    }
    try {
      const [step] = canonicalizeDesktopSteps([draftedDesktopStep(desktopAction, desktopPrimary, desktopTypeText, desktopDraft)]);
      replaceDesktopSteps([...desktopStepsRef.current, step]);
      setDesktopPrimary('');
      setDesktopTypeText('');
      // The window stays for the next step; what was allowed was allowed for this one only.
      setDesktopDraft({ ...EMPTY_DESKTOP_DRAFT, window: desktopDraft.window });
    } catch {
      setDesktopError('Desktop step is outside the governed action contract');
    }
  };

  const previewDesktopPlan = async () => {
    setDesktopError(null);
    setDesktopGrant(null);
    setDesktopPreview(null);
    setDesktopOutcome(null);
    let snapshot: CanonicalDesktopStep[];
    try {
      snapshot = canonicalizeDesktopSteps(desktopStepsRef.current);
    } catch {
      return setDesktopError('Add at least one valid desktop step');
    }
    const signature = desktopPlanSignature(snapshot);
    const revision = desktopRevisionRef.current;
    const requestId = previewRequestRef.current + 1;
    previewRequestRef.current = requestId;
    const storedSnapshot = canonicalizeDesktopSteps(snapshot);
    const requestSnapshot = canonicalizeDesktopSteps(snapshot);
    setDesktopBusy('preview');
    try {
      const raw = await apiPost('/api/desktop/preview', { steps: requestSnapshot });
      if (revision !== desktopRevisionRef.current || requestId !== previewRequestRef.current) return;
      let currentSignature = '';
      try { currentSignature = desktopPlanSignature(desktopStepsRef.current); } catch { return; }
      if (currentSignature !== signature) return;
      if (isRecord(raw) && raw.ok === false) {
        throw new Error(boundedString(raw.reason, MAX_REASON) || 'Desktop preview refused');
      }
      const safePreview = sanitizeDesktopPreview(raw, storedSnapshot);
      if (!safePreview) throw new Error('Invalid desktop preview response');
      setDesktopPreview(safePreview);
      setDesktopGrant({ signature, snapshot: storedSnapshot });
      setDesktopOutcome({ outcome: reduceDesktopOutcome('preview', raw, storedSnapshot), result: { ran: [] } });
    } catch (error) {
      if (revision === desktopRevisionRef.current && requestId === previewRequestRef.current) {
        setDesktopError(boundedError(error));
      }
    } finally {
      if (requestId === previewRequestRef.current) setDesktopBusy(null);
    }
  };

  const runDesktopPlan = async () => {
    if (!desktopGrant) return;
    const grant = desktopGrant;
    setDesktopGrant(null);
    setDesktopPreview(null);
    setDesktopOutcome(null);
    setDesktopError(null);
    setDesktopBusy('run');
    let submitted = false;
    try {
      if (desktopPlanSignature(grant.snapshot) !== grant.signature) throw new Error('Desktop preview snapshot changed');
      const requestSnapshot = canonicalizeDesktopSteps(grant.snapshot);
      submitted = true;
      const raw = await apiPost('/api/desktop/run', { steps: requestSnapshot });
      const outcome = reduceDesktopOutcome('run', raw, grant.snapshot);
      const result = sanitizeDesktopResult(raw);
      setDesktopOutcome({ outcome, result });
    } catch (error) {
      const detail = boundedError(error);
      if (submitted) {
        setDesktopOutcome({ outcome: 'unknown', result: { ran: [] }, error: detail });
      } else {
        setDesktopError(detail);
      }
    } finally {
      setDesktopBusy(null);
    }
  };

  const browserPrimaryLabel = browserAction === 'navigate' ? 'Browser step URL' : 'Browser selector';
  const desktopLabel = desktopPrimaryLabel(desktopAction);

  return (
    <div className="panel" style={{ marginBottom: 'var(--gap)', breakInside: 'avoid' }}>
      <span className="bk tl" /><span className="bk tr" /><span className="bk bl" /><span className="bk br" />
      <div className="panel-head"><span className="ttl">OPERATOR</span></div>
      <div className="panel-body tight">
        <fieldset style={fieldsetStyle}>
          <legend style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>Browser policy dry run</legend>
          <p style={{ ...note, color: 'var(--ink-2)' }}>
            Empty allowlist is fail-closed. This checks policy and previews a plan; it does not run a browser.
          </p>
          <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-url">Browser URL</label>
          <input
            id="operator-browser-url"
            value={browserUrl}
            maxLength={MAX_URL}
            onChange={(event) => replaceBrowserUrl(event.target.value)}
            style={{ ...inputStyle, width: '100%', boxSizing: 'border-box', marginBottom: 6 }}
          />
          <div style={{ display: 'flex', gap: 6, alignItems: 'end' }}>
            <div style={{ flex: 1 }}>
              <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-domain">Allowlisted domain</label>
              <input
                id="operator-domain"
                value={domainDraft}
                maxLength={MAX_DOMAIN}
                onChange={(event) => setDomainDraft(event.target.value)}
                style={{ ...inputStyle, width: '100%', boxSizing: 'border-box' }}
              />
            </div>
            <button className="tool-btn" type="button" onClick={addDomain}>add domain</button>
          </div>
          <ol aria-label="browser allowlist" style={{ margin: '5px 0', paddingLeft: 22 }}>
            {allowlist.map((domain, index) => (
              <li key={`${domain}:${index}`} style={mono}>
                {domain}{' '}
                <button
                  className="tool-btn"
                  type="button"
                  aria-label={`remove domain ${domain}`}
                  onClick={() => replaceAllowlist(allowlistRef.current.filter((_, itemIndex) => itemIndex !== index))}
                ><span aria-hidden="true">×</span></button>
              </li>
            ))}
          </ol>
          <div style={{ display: 'grid', gridTemplateColumns: '120px 1fr', gap: 6 }}>
            <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-action">Browser action</label>
            <select
              id="operator-browser-action"
              value={browserAction}
              onChange={(event) => { setBrowserAction(event.target.value as BrowserAction); setBrowserPrimary(''); setBrowserTypeText(''); }}
              style={inputStyle}
            >
              {(['navigate', 'extract', 'click', 'type', 'submit'] as BrowserAction[]).map((action) => <option key={action} value={action}>{say(action)}</option>)}
            </select>
            <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-primary">{browserPrimaryLabel}</label>
            <input
              id="operator-browser-primary"
              aria-label={browserPrimaryLabel}
              value={browserPrimary}
              maxLength={browserAction === 'navigate' ? MAX_URL : MAX_SELECTOR}
              onChange={(event) => setBrowserPrimary(event.target.value)}
              style={inputStyle}
            />
            {browserAction === 'type' && (
              <>
                <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-type">Browser type text</label>
                <input
                  id="operator-browser-type"
                  type="password"
                  autoComplete="off"
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                  data-1p-ignore="true"
                  data-lpignore="true"
                  data-bwignore="true"
                  data-form-type="other"
                  value={browserTypeText}
                  maxLength={MAX_TYPE_TEXT}
                  onChange={(event) => setBrowserTypeText(event.target.value)}
                  style={inputStyle}
                />
              </>
            )}
          </div>
          <button className="tool-btn" type="button" onClick={addBrowserStep} style={{ marginTop: 6 }}>add browser step</button>
          <ol aria-label="browser plan" style={{ margin: '5px 0', paddingLeft: 22 }}>
            {browserPlan.map((step, index) => (
              <li key={index} style={mono}>
                {describeBrowserStep(step)}
                {step.action === 'type' ? <> · <span>{step.text.length} characters</span></> : null}{' '}
                <button
                  className="tool-btn"
                  type="button"
                  aria-label={`remove browser step ${index + 1}`}
                  onClick={() => replaceBrowserPlan(browserPlanRef.current.filter((_, itemIndex) => itemIndex !== index))}
                ><span aria-hidden="true">×</span></button>
              </li>
            ))}
          </ol>
          {recordings.state && <div style={{ ...note, marginBottom: 6 }}>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={recordRun && recordings.state.available}
                disabled={browserBusy !== null || !recordings.state.available}
                onChange={(event) => setRecordRun(event.target.checked)} />
              Record this run as a video
            </label>
            {!recordings.state.available && <div>{recordings.state.detail || recordings.state.reason}</div>}
            {recordRun && recordings.state.available && <div role="note" aria-label="Recording privacy">{recordings.state.note}</div>}
          </div>}
          <div style={{ display: 'flex', gap: 6 }}>
            <button className="tool-btn" type="button" disabled={browserBusy !== null} onClick={checkPolicy}>check policy</button>
            <button className="tool-btn" type="button" disabled={browserBusy !== null} onClick={previewBrowserPlan}>preview browser plan</button>
            <button className="tool-btn" type="button" disabled={browserBusy !== null || !browserAvailable}
              onClick={runBrowserPlan}>Run with approval</button>
            <button className="tool-btn" type="button" disabled={browserBusy !== null || !browserAvailable || !browserOwnerAvailable}
              onClick={startBrowserSession}>Start fresh session with approval</button>
          </div>
          <p style={note}>{browserAvailable ? 'Browser execution available for server-approved domains' : 'Browser execution unavailable'}</p>
          {browserRunTaskId && <p role="status">Browser task {browserRunTaskId} {browserTaskOutcome?.status || 'queued'} · <a href={appUrl('/v2/console#decision-inbox')}>Decision Inbox</a></p>}
          {browserRunTaskId && browserTaskOutcome && <p aria-label="browser task outcome" style={note}>
            Browser task {browserRunTaskId}: {browserTaskOutcome.status}
            {browserTaskOutcome.ok === true ? ` · ${browserTaskOutcome.steps ?? 0} steps completed` : ''}
            {browserTaskOutcome.ok === false ? ` · ${browserTaskOutcome.reason || 'browser_failed'}` : ''}
            {browserTaskOutcome.detail ? <><br />{browserTaskOutcome.detail}</> : null}
            {browserTaskOutcome.error ? <><br />The page said: {browserTaskOutcome.error}</> : null}
          </p>}
          {browserTaskOutcome?.recording && <p style={note}>{browserTaskOutcome.recording}</p>}
          <BrowserRecordings recordings={recordings} />
          {browserTaskOutcome?.observations && browserTaskOutcome.observations.length > 0 &&
            <section aria-label="browser observations" style={note}>
              <strong style={LABEL_STRONG}>Untrusted browser observations</strong>
              {browserTaskOutcome.observations.map((observation, index) =>
                <div key={`${index}:${observation.action}`}>
                  <div>{OBSERVED[observation.action]}
                    {observation.dropped ? ` · ${observation.dropped} dropped` : ''}
                    {observation.truncated ? ' · truncated' : ''}</div>
                  {observation.action === 'console' ?
                    <ol style={mono}>{observation.records.map((record, row) =>
                      <li key={row}>{record.level} · {record.source_origin || 'unknown origin'} · {record.text}</li>)}</ol>
                    : observation.action !== 'get_images' ?
                      <pre style={{ ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: 0 }}>{observation.text}</pre>
                    : <ol style={mono}>{observation.images.map((item, row) =>
                      <li key={row}>{item.alt} · {item.frame_origin} · {item.width}×{item.height}
                        {item.ref ? ` · ${item.ref}` : ''}
                        {item.fetchable ? ` · ${item.source_url}` : ' · source not fetchable'}</li>)}</ol>}
                </div>)}
              {browserTaskOutcome.observations_truncated && <div>Observation projection truncated</div>}
            </section>}
          {browserSessions.length > 0 && <div style={{ ...note, marginTop: 8 }}>
            <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-session">Live fresh-profile session</label>
            <select id="operator-browser-session" value={browserSessionId}
              onChange={(event) => { setBrowserSessionId(event.target.value); setBrowserSessionRef(''); setBrowserSessionNotice(null); }}>
              {browserSessions.map((session) => <option key={session.id} value={session.id}>
                {session.origin} · {session.expires_in}s remaining{session.paused ? ' · paused / în pauză' : ''}
              </option>)}
            </select>
            <p role="status" aria-label="session handoff status" style={note}>
              {browserSessionNotice?.id === browserSessionId ? browserSessionNotice.text
                : selectedBrowserSession?.paused
                  ? 'Paused for handoff / Pauză pentru predare'
                  : 'Active session; actions require approval / Sesiune activă; acțiunile necesită aprobare'}
            </p>
            {selectedBrowserSession?.dialog && <PageQuestion dialog={selectedBrowserSession.dialog}
              disabled={browserBusy !== null || selectedBrowserSession.paused === true}
              onAnswer={(step) => { void queueBrowserSession({ mode: 'act', session_id: browserSessionId, steps: [step] }); }} />}
            <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-session-action">Session action</label>
            <select id="operator-browser-session-action" value={browserSessionAction}
              onChange={(event) => setBrowserSessionAction(event.target.value as typeof browserSessionAction)}>
              {(['snapshot', 'console', 'get_images', 'click', 'scroll', 'back', 'press', 'read_js', 'execute_js', 'vision'] as const).map((action) =>
                <option key={action} value={action}>{say(action)}</option>)}
            </select>
            {isWritten(browserSessionAction) && <WrittenStepField action={browserSessionAction}
              value={browserSessionWords} onChange={setBrowserSessionWords} />}
            {!isWritten(browserSessionAction) && !['snapshot', 'console', 'get_images', 'back'].includes(browserSessionAction) && <>
              <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-browser-session-ref">Observed element</label>
              <select id="operator-browser-session-ref" value={browserSessionRef}
                onChange={(event) => setBrowserSessionRef(event.target.value)}>
                <option value="">Choose a current ref</option>
                {(browserSessions.find((item) => item.id === browserSessionId)?.refs || []).map((item) =>
                  <option key={item.ref} value={item.ref}>{item.ref} · {item.role} · {item.name.slice(0, 80)}</option>)}
              </select>
            </>}
            {browserSessionAction === 'press' && <select aria-label="Browser key" value={browserSessionKey}
              onChange={(event) => setBrowserSessionKey(event.target.value)}>
              {['Enter', 'Tab', 'Escape', 'ArrowUp', 'ArrowDown', 'Space'].map((key) =>
                <option key={key}>{key}</option>)}
            </select>}
            {browserSessionAction === 'scroll' && <select aria-label="Browser scroll direction"
              value={browserSessionDirection}
              onChange={(event) => setBrowserSessionDirection(event.target.value as 'up' | 'down')}>
              <option value="down">down</option><option value="up">up</option>
            </select>}
            <button className="tool-btn" type="button" disabled={browserBusy !== null || selectedBrowserSession?.paused === true}
              onClick={actBrowserSession}>Queue session action</button>
            <button className="tool-btn" type="button" disabled={browserBusy !== null}
              onClick={() => { void toggleBrowserHandoff(); }}>
              {selectedBrowserSession?.paused ? 'Resume session / Reia sesiunea' : 'Pause for handoff / Pauză pentru predare'}
            </button>
            <button className="tool-btn" type="button" disabled={browserBusy !== null}
              onClick={() => { void closeBrowserSession(); }}>Close fresh session</button>
            <button className="tool-btn" type="button"
              onClick={() => { remember({ open: true, file: null }); navigatePage('/v2/chat'); }}>See the page beside the conversation</button>
          </div>}
          <Alert value={browserError} />
          <BrowserResult check={browserCheck} preview={browserPreview} />
        </fieldset>

        <fieldset style={fieldsetStyle}>
          <legend style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>Governed desktop</legend>
          <p style={{ ...note, color: 'var(--ink-2)' }}>
            Desktop actuation is default-off and requires an explicitly enabled, isolated host.
          </p>
          <p style={{ ...note, color: 'var(--ink-2)' }}>
            Mutating work is queued through ToolRPC / Decision Inbox; this panel cannot approve it.
          </p>
          <DesktopHoldBar />
          <div style={{ display: 'grid', gridTemplateColumns: '120px 1fr', gap: 6 }}>
            <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-desktop-action">Desktop action</label>
            <select
              id="operator-desktop-action"
              value={desktopAction}
              disabled={desktopBusy === 'run'}
              onChange={(event) => { setDesktopAction(event.target.value as CanonicalDesktopAction); setDesktopPrimary(''); setDesktopTypeText(''); setDesktopDraft({ ...EMPTY_DESKTOP_DRAFT, window: desktopDraft.window }); }}
              style={inputStyle}
            >
              {DESKTOP_ACTIONS.map((action) => <option key={action} value={action}>{say(action === 'key' ? 'press a key' : action)}</option>)}
            </select>
            {desktopLabel && (
              <>
                <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-desktop-primary">{desktopLabel}</label>
                <input
                  id="operator-desktop-primary"
                  aria-label={desktopLabel}
                  value={desktopPrimary}
                  disabled={desktopBusy === 'run'}
                  maxLength={desktopAction === 'launch' ? 32 : MAX_SELECTOR}
                  placeholder={desktopAction === 'key' ? KEYS_EXAMPLE : undefined}
                  onChange={(event) => setDesktopPrimary(event.target.value)}
                  style={inputStyle}
                />
              </>
            )}
            {desktopAction === 'type' && (
              <>
                <label style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }} htmlFor="operator-desktop-type">Desktop type text</label>
                <input
                  id="operator-desktop-type"
                  type="password"
                  autoComplete="off"
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                  data-1p-ignore="true"
                  data-lpignore="true"
                  data-bwignore="true"
                  data-form-type="other"
                  value={desktopTypeText}
                  disabled={desktopBusy === 'run'}
                  maxLength={MAX_TYPE_TEXT}
                  onChange={(event) => setDesktopTypeText(event.target.value)}
                  style={inputStyle}
                />
              </>
            )}
            <DesktopStepFields action={desktopAction} draft={desktopDraft} disabled={desktopBusy === 'run'}
              inputStyle={inputStyle} onChange={setDesktopDraft} />
          </div>
          <button className="tool-btn" type="button" disabled={desktopBusy === 'run'} onClick={addDesktopStep} style={{ marginTop: 6 }}>add desktop step</button>
          <ol aria-label="desktop plan" style={{ margin: '5px 0', paddingLeft: 22 }}>
            {desktopSteps.map((step, index) => (
              <li key={index} style={mono}>
                {describeDesktopStep(step)}
                {step.action === 'type' ? <> · <span>{String(step.args.text).length} characters</span></> : null}{' '}
                <button
                  className="tool-btn"
                  type="button"
                  aria-label={`remove desktop step ${index + 1}`}
                  disabled={desktopBusy === 'run'}
                  onClick={() => replaceDesktopSteps(desktopStepsRef.current.filter((_, itemIndex) => itemIndex !== index))}
                ><span aria-hidden="true">×</span></button>
              </li>
            ))}
          </ol>
          {desktopPreview && (
            <ol aria-label="desktop preview result" style={{ margin: '5px 0', paddingLeft: 22 }}>
              {desktopPreview.map((row, index) => <li key={index} style={note}>{row.action} · {row.decision}</li>)}
            </ol>
          )}
          <div style={{ display: 'flex', gap: 6 }}>
            <button className="tool-btn" type="button" disabled={desktopBusy !== null} onClick={previewDesktopPlan}>preview desktop plan</button>
            <button className="tool-btn" type="button" disabled={desktopBusy !== null || desktopGrant === null} onClick={runDesktopPlan}>submit governed plan</button>
          </div>
          <Alert value={desktopError} />
          <DesktopOutcomeRegion value={desktopOutcome} />
        </fieldset>
      </div>
    </div>
  );
}
