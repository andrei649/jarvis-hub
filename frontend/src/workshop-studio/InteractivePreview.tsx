import React, { useEffect, useState } from 'react';
import './InteractivePreview.css';
import { WorkshopCalculator } from './WorkshopCalculator';
import { defineStrings } from '../frame/strings';

type Access = 'network' | 'local_files' | 'secrets' | 'navigation';
type Counter = { id: string; label: string; initial: number };
type Section = { id: string; text: string; visible: boolean };
type Action = { kind: 'increment'; target: string; amount: number } | { kind: 'toggle'; target: string };
type Button = { label: string; action: Action };
export type Calculator = { fields: { id: string; label: string; initial: number }[];
  results: { id: string; label: string; op: 'sum' | 'subtract' | 'multiply' | 'divide'; inputs: string[] }[];
  chart?: string[] };
type Spec = { nerva_preview: 1; title: string; text?: string; requests: Access[];
  counters: Counter[]; sections: Section[]; buttons: Button[]; calculator?: Calculator };
type ParseResult = { ok: true; spec: Spec } | { ok: false; error: 'format' | 'limit' | 'target' };

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const keys = (value: Record<string, unknown>, allowed: string[]) => Object.keys(value).every((key) => allowed.includes(key));
const bounded = (value: unknown, max: number): value is string => typeof value === 'string' && value.length > 0 && value.length <= max;
const id = (value: unknown): value is string => bounded(value, 40) && /^[A-Za-z][A-Za-z0-9_-]*$/.test(value);
const accesses: Access[] = ['network', 'local_files', 'secrets', 'navigation'];

/** Fixed data format. No HTML, CSS, JS, URLs, file handles or dynamic expressions are interpreted. */
export function parseInteractivePreview(source: string): ParseResult {
  if (source.length > 8192) return { ok: false, error: 'limit' };
  let raw: unknown;
  try { raw = JSON.parse(source); } catch { return { ok: false, error: 'format' }; }
  if (!object(raw) || !keys(raw, ['nerva_preview', 'title', 'text', 'requests', 'counters', 'sections', 'buttons', 'calculator'])
    || raw.nerva_preview !== 1 || !bounded(raw.title, 100)
    || (raw.text !== undefined && !bounded(raw.text, 2000))) return { ok: false, error: 'format' };
  const requests = raw.requests ?? [];
  const counters = raw.counters ?? [];
  const sections = raw.sections ?? [];
  const buttons = raw.buttons ?? [];
  if (!Array.isArray(requests) || requests.length > 4 || !requests.every((request) => accesses.includes(request))
    || new Set(requests).size !== requests.length
    || !Array.isArray(counters) || counters.length > 8
    || !Array.isArray(sections) || sections.length > 8
    || !Array.isArray(buttons) || buttons.length > 12) return { ok: false, error: 'limit' };
  let calculator: Calculator | undefined;
  if (raw.calculator !== undefined) {
    const calc = raw.calculator;
    if (!object(calc) || !keys(calc, ['fields', 'results', 'chart']) || !Array.isArray(calc.fields)
      || calc.fields.length < 1 || calc.fields.length > 12 || !Array.isArray(calc.results)
      || calc.results.length < 1 || calc.results.length > 8 || counters.length > 0 || sections.length > 0 || buttons.length > 0
      || (calc.chart !== undefined && (!Array.isArray(calc.chart) || calc.chart.length < 1 || calc.chart.length > 12)))
      return { ok: false, error: 'limit' };
    if (!calc.fields.every((row) => object(row) && keys(row, ['id', 'label', 'initial'])
      && id(row.id) && typeof row.label === 'string' && row.label.trim().length > 0 && row.label.length <= 60
      && typeof row.initial === 'number' && Number.isFinite(row.initial) && Math.abs(row.initial) <= 1e9))
      return { ok: false, error: 'format' };
    const seen = new Set<string>();
    for (const row of calc.fields) {
      if (seen.has(row.id)) return { ok: false, error: 'target' };
      seen.add(row.id);
    }
    for (const row of calc.results) {
      if (!object(row) || !keys(row, ['id', 'label', 'op', 'inputs']) || !id(row.id)
        || typeof row.label !== 'string' || !row.label.trim() || row.label.length > 60
        || !['sum', 'subtract', 'multiply', 'divide'].includes(row.op as string)
        || !Array.isArray(row.inputs) || row.inputs.length < 2 || row.inputs.length > 12
        || ((row.op === 'subtract' || row.op === 'divide') && row.inputs.length !== 2))
        return { ok: false, error: 'format' };
      if (seen.has(row.id) || !row.inputs.every((input) => typeof input === 'string' && seen.has(input)))
        return { ok: false, error: 'target' };
      seen.add(row.id);
    }
    const chart = calc.chart as string[] | undefined;
    if (chart !== undefined && (new Set(chart).size !== chart.length
      || !chart.every((entry) => typeof entry === 'string' && seen.has(entry))))
      return { ok: false, error: 'target' };
    calculator = calc as Calculator;
  }
  if (!counters.every((row) => object(row) && keys(row, ['id', 'label', 'initial'])
    && id(row.id) && bounded(row.label, 60) && Number.isSafeInteger(row.initial) && Math.abs(row.initial as number) <= 1000)
    || !sections.every((row) => object(row) && keys(row, ['id', 'text', 'visible'])
      && id(row.id) && bounded(row.text, 1000) && typeof row.visible === 'boolean')) return { ok: false, error: 'format' };
  const counterIds = new Set((counters as Counter[]).map((row) => row.id));
  const sectionIds = new Set((sections as Section[]).map((row) => row.id));
  if (counterIds.size !== counters.length || sectionIds.size !== sections.length
    || [...counterIds].some((value) => sectionIds.has(value))) return { ok: false, error: 'target' };
  for (const row of buttons) {
    if (!object(row) || !keys(row, ['label', 'action']) || !bounded(row.label, 60) || !object(row.action))
      return { ok: false, error: 'format' };
    const action = row.action;
    if (action.kind === 'increment') {
      if (!keys(action, ['kind', 'target', 'amount']) || !counterIds.has(action.target as string)
        || !Number.isSafeInteger(action.amount) || Math.abs(action.amount as number) > 10 || action.amount === 0)
        return { ok: false, error: 'target' };
    } else if (action.kind === 'toggle') {
      if (!keys(action, ['kind', 'target']) || !sectionIds.has(action.target as string))
        return { ok: false, error: 'target' };
    } else return { ok: false, error: 'format' };
  }
  return { ok: true, spec: { nerva_preview: 1, title: raw.title,
    text: raw.text as string | undefined, requests: requests as Access[], counters: counters as Counter[],
    sections: sections as Section[], buttons: buttons as Button[], calculator } };
}

const copy = defineStrings({
  en: { open: 'Open preview', close: 'Close preview', reset: 'Reset preview', allowed: 'Allowed: local counters and visibility only.',
    requested: 'Requested access', denied: 'denied', none: 'none', format: 'Interactive preview format is invalid. Use Nerva interactive JSON.',
    limit: 'Interactive preview exceeds a size or item limit.', target: 'Interactive preview has an invalid action target.',
    countLimit: 'Counter limit reached; reset the preview to continue.', preview: 'Interactive preview',
    rename: 'Rename a button', choose: 'Choose a button to rename', label: 'Button label', save: 'Save label', cancel: 'Cancel' },
  ro: { open: 'Deschide previzualizarea', close: 'Închide previzualizarea', reset: 'Resetează previzualizarea',
    allowed: 'Permis: doar contoare locale și vizibilitate.', requested: 'Acces cerut', denied: 'refuzat', none: 'niciunul',
    format: 'Formatul previzualizării interactive este invalid. Folosește JSON interactiv Nerva.',
    limit: 'Previzualizarea depășește limita de dimensiune sau elemente.', target: 'Previzualizarea are o țintă invalidă.',
    countLimit: 'Contorul a atins limita; resetează previzualizarea.', preview: 'Previzualizare interactivă',
    rename: 'Redenumește un buton', choose: 'Alege butonul de redenumit', label: 'Eticheta butonului', save: 'Salvează eticheta', cancel: 'Anulează' },
});

export function InteractivePreview({ source, lang, busy, onSave, initiallyOpen = false }: {
  source: string; lang: string; busy?: boolean; onSave?: (content: string) => Promise<boolean>; initiallyOpen?: boolean;
}) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const parsed = parseInteractivePreview(source);
  const spec = parsed.ok ? parsed.spec : null;
  const parseError = 'error' in parsed ? s[parsed.error] : '';
  const initialCounts = () => Object.fromEntries((spec?.counters || []).map((row) => [row.id, row.initial])) as Record<string, number>;
  const initialVisibility = () => Object.fromEntries((spec?.sections || []).map((row) => [row.id, row.visible])) as Record<string, boolean>;
  const [open, setOpen] = useState(initiallyOpen);
  const [resetRevision, setResetRevision] = useState(0);
  const [counts, setCounts] = useState<Record<string, number>>(initialCounts);
  const [visible, setVisible] = useState<Record<string, boolean>>(initialVisibility);
  const [error, setError] = useState('');
  const [editor, setEditor] = useState<{ index: number | null; label: string } | null>(null);
  useEffect(() => { setOpen(initiallyOpen); setCounts(initialCounts()); setVisible(initialVisibility()); setError(''); setEditor(null); }, [source, initiallyOpen]);
  const saveLabel = async () => {
    if (!onSave || !spec || editor?.index == null) return;
    const label = editor.label.trim();
    if (!bounded(label, 60) || label === spec.buttons[editor.index].label) return;
    // Keep optional fields and the source's indentation when revising this control.
    const updated = JSON.parse(source);
    updated.buttons[editor.index].label = label;
    const indentation = source.match(/\n([ \t]+)"/)?.[1];
    const content = JSON.stringify(updated, null, indentation);
    if (content.length > 8192) { setError(s.limit); return; }
    if (await onSave(content)) setEditor(null);
  };
  const reset = () => { setCounts(initialCounts()); setVisible(initialVisibility()); setError(''); setResetRevision((value) => value + 1); };
  const act = (action: Action) => {
    if (action.kind === 'toggle') { setVisible((old) => ({ ...old, [action.target]: !old[action.target] })); return; }
    const next = counts[action.target] + action.amount;
    if (Math.abs(next) > 10000) { setError(s.countLimit); return; }
    setCounts((old) => ({ ...old, [action.target]: next })); setError('');
  };
  return <section className="n-ws-interactive">
    {parseError && <p role="alert">{parseError}</p>}
    {spec && <>
      <p>{spec.calculator ? (lang === 'ro' ? 'Calculele rulează local; datele introduse rămân temporare până când le salvezi.' : 'Calculations run locally; entered values stay temporary until you save them.') : s.allowed}</p>
      <p>{s.requested}: {spec.requests.length ? spec.requests.map((request) => `${request} (${s.denied})`).join(', ') : s.none}</p>
      {!open ? <button type="button" className="n-btn" onClick={() => setOpen(true)}>{s.open}</button> : <>
        <div className="n-ws-interactive__controls">
          <button type="button" className="n-btn" onClick={reset}>{s.reset}</button>
          <button type="button" className="n-btn" onClick={() => { reset(); setEditor(null); setOpen(false); }}>{s.close}</button>
          {onSave && spec.buttons.length > 0 && !editor && <button type="button" className="n-btn" disabled={busy}
            onClick={() => setEditor({ index: null, label: '' })}>{s.rename}</button>}
        </div>
        <div role="region" aria-label={s.preview}>
          <h4>{spec.title}</h4>{spec.text && <p>{spec.text}</p>}
          {spec.calculator && <WorkshopCalculator key={`${source}:${resetRevision}`} title={spec.title} source={source} calculator={spec.calculator}
            lang={lang} busy={busy} onSave={onSave} />}
          {spec.counters.map((row) => <p key={row.id}>{row.label}: {counts[row.id]}</p>)}
          {spec.sections.filter((row) => visible[row.id]).map((row) => <p key={row.id}>{row.text}</p>)}
          {editor && <p>{s.choose}</p>}
          <div className="n-ws-interactive__buttons">{spec.buttons.map((row, index) => <button key={index} type="button" className="n-btn"
            disabled={Boolean(editor && busy)} aria-pressed={editor ? editor.index === index : undefined}
            onClick={() => editor ? setEditor({ index, label: row.label }) : act(row.action)}>
            {editor ? `${row.label} · ${row.action.target}` : row.label}</button>)}</div>
          {editor && <form className="n-ws-interactive__controls" onSubmit={(event) => { event.preventDefault(); void saveLabel(); }}>
            {editor.index !== null && <>
              <label>{s.label} <input className="n-field" autoFocus maxLength={60} value={editor.label} disabled={busy}
                onChange={(event) => setEditor({ ...editor, label: event.target.value })} /></label>
              <button type="submit" className="n-btn" disabled={busy || !editor.label.trim() || editor.label.trim() === spec.buttons[editor.index].label}>{s.save}</button>
            </>}
            <button type="button" className="n-btn" disabled={busy} onClick={() => { setEditor(null); setError(''); }}>{s.cancel}</button>
          </form>}
        </div>
      </>}
      {error && <p role="alert">{error}</p>}
    </>}
  </section>;
}
