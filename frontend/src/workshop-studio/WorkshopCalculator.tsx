/// <reference types="vite/client" />
import React, { useState } from 'react';
import type { Calculator } from './InteractivePreview';
import { calculate, display } from './calculatorMath.js';
import mathSource from './calculatorMath.js?raw';
import offlinePage from './calculatorOffline.html?raw';

function downloadCalculator(title: string, calculator: Calculator, lang: string) {
  // Only the fixed Workshop module runs. Keep all card data in an inert JSON block.
  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))));
  const data = JSON.stringify({ title, calculator }).replace(/</g, '\\u003c');
  const html = offlinePage.replace('LANGUAGE', lang === 'ro' ? 'ro' : 'en')
    .split('NONCE').join(nonce)
    .replace('CALCULATOR_MATH', () => mathSource)
    .replace('CALCULATOR_DATA', () => data);
  const link = document.createElement('a');
  link.download = 'nerva-calculator.html';
  link.href = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }));
  try { link.click(); } finally { setTimeout(() => URL.revokeObjectURL(link.href), 1000); }
}

export function WorkshopCalculator({ title, source, calculator, lang, busy, onSave }: {
  title: string; source: string; calculator: Calculator; lang: string; busy?: boolean;
  onSave?: (content: string) => Promise<boolean>;
}) {
  const prefix = React.useId();
  const ro = lang === 'ro';
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(calculator.fields.map((field) => [field.id, String(field.initial)])));
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const calculated = calculate(calculator, values, lang);
  const currentFields = () => calculator.fields.map((field) => ({ ...field, initial: calculated[field.id] }));
  const changed = calculator.fields.some((field) => calculated[field.id] !== field.initial);
  const valid = calculator.fields.every((field) => calculated[field.id] !== undefined);
  const labels = Object.fromEntries([...calculator.fields, ...calculator.results].map((item) => [item.id, item.label]));
  const chartMax = Math.max(0, ...(calculator.chart || []).map((id) => Math.abs(calculated[id] ?? 0)));

  const save = async () => {
    if (!onSave || busy || saving || !valid || !changed) return;
    const updated = JSON.parse(source);
    updated.calculator.fields = currentFields();
    const indentation = source.match(/\n([ \t]+)"/)?.[1];
    const content = JSON.stringify(updated, null, indentation);
    if (content.length > 8192) { setMessage(ro ? 'Versiunea depășește limita de dimensiune.' : 'The version exceeds the size limit.'); return; }
    setSaving(true); setMessage('');
    try {
      const saved = await onSave(content);
      setMessage(saved ? (ro ? 'Valorile au fost salvate într-o versiune nouă.' : 'Values saved as a new version.')
        : (ro ? 'Salvarea nu a reușit. Valorile introduse sunt încă aici.' : 'Save failed. Your entered values are still here.'));
    } catch {
      setMessage(ro ? 'Salvarea nu a reușit. Valorile introduse sunt încă aici.' : 'Save failed. Your entered values are still here.');
    } finally { setSaving(false); }
  };

  const resetValues = () => {
    setValues(Object.fromEntries(calculator.fields.map((field) => [field.id, String(field.initial)])));
    setMessage(ro ? 'Valorile au fost restabilite la cele salvate.' : 'Inputs reset to saved values.');
  };

  const copyResult = async (label: string, formatted: string) => {
    try {
      await navigator.clipboard?.writeText(formatted);
      setMessage(ro ? `${label} copiat (${formatted}).` : `Copied ${label} (${formatted}).`);
    } catch {
      setMessage(ro ? 'Copierea în clipboard nu a reușit.' : 'Could not copy to clipboard.');
    }
  };

  return <div className="n-ws-calculator">
    <div className="n-ws-calculator__fields">
      {calculator.fields.map((field) => <label key={field.id} className="n-ws-calculator__field">
        <span>{field.label}</span>
        <input className="n-field" type="text" inputMode="decimal" aria-label={field.label} value={values[field.id]} disabled={busy || saving}
          aria-invalid={calculated[field.id] === undefined} aria-describedby={calculated[field.id] === undefined ? `${prefix}-calc-error-${field.id}` : undefined}
          onChange={(event) => { setValues((old) => ({ ...old, [field.id]: event.target.value })); setMessage(''); }} />
        {calculated[field.id] === undefined && <small id={`${prefix}-calc-error-${field.id}`}>
          {ro ? 'Introdu un număr finit între -1 miliard și 1 miliard.' : 'Enter a finite number between -1 billion and 1 billion.'}
        </small>}
      </label>)}
    </div>
    {changed && <div className="n-ws-calculator__reset">
      <button type="button" className="n-btn" disabled={busy || saving} onClick={resetValues}>
        {ro ? 'Restabilește valorile' : 'Reset values'}
      </button>
    </div>}
    <div className="n-ws-calculator__results" aria-live="polite">
      {calculator.results.map((result) => {
        const formatted = display(calculated[result.id], lang);
        const hasValue = calculated[result.id] !== undefined;
        return <div key={result.id} className="n-ws-calculator__result">
          <span>{result.label}</span>
          <output aria-label={`${result.label}: ${formatted}`}>{formatted}</output>
          {hasValue && <button type="button" className="n-btn n-ws-calculator__copy"
            aria-label={ro ? `Copiază ${result.label}` : `Copy ${result.label}`}
            onClick={() => void copyResult(result.label, formatted)}>
            {ro ? 'Copiază' : 'Copy'}
          </button>}
        </div>;
      })}
    </div>
    {calculator.results.some((result) => calculated[result.id] === undefined) && <p>
      {ro ? '— înseamnă rezultat indisponibil: valoare invalidă, împărțire la zero sau depășire numerică.'
        : '— means unavailable: invalid input, division by zero, or numeric overflow.'}
    </p>}
    {calculator.chart && <div role="group" className="n-ws-calculator__chart" aria-label={ro ? 'Comparație' : 'Comparison'}>
      {calculator.chart.map((id) => <div key={id} className="n-ws-calculator__bar-row">
        <span>{labels[id]}</span><div className="n-ws-calculator__bar-track" aria-hidden="true">
          {calculated[id] !== undefined && <i className={calculated[id] < 0 ? 'is-negative' : ''}
            style={{ width: `${chartMax ? 50 * Math.abs(calculated[id]) / chartMax : 0}%` }} />}
        </div><output aria-label={`${labels[id]}: ${display(calculated[id], lang)}`}>{display(calculated[id], lang)}</output>
      </div>)}
    </div>}
    {!onSave && <p>{ro ? 'Valorile de probă se pierd când închizi sau accepți propunerea.' : 'Trial values reset when you close or accept the proposal.'}</p>}
    {onSave && <div className="n-ws-calculator__save">
      <p>{ro ? 'Salvarea creează o versiune nouă a cardului. AI-ul păstrează valorile câmpurilor cu același identificator. Valorile salvate sunt disponibile pentru AI și exporturi.'
        : 'Saving creates a new card version. AI revisions keep saved values for matching field IDs. Saved values are available to AI and exports.'}</p>
      <button type="button" className="n-btn" disabled={busy || saving || !valid || !changed} onClick={() => void save()}>
        {saving ? (ro ? 'Se salvează…' : 'Saving…') : (ro ? 'Salvează valorile într-o versiune nouă' : 'Save inputs as new version')}
      </button>
    </div>}
    <div className="n-ws-calculator__save">
      <p>{ro ? 'Fișierul HTML include titlul, calculele, graficul și valorile afișate acum, inclusiv cele nesalvate. Descrierea și conversația rămân pe planșă. Fișierul se deschide în browser fără Nerva.'
        : 'The HTML file includes the title, calculations, chart and current inputs, including unsaved values. The description and conversation stay on the board. Open the file in a browser without Nerva.'}</p>
      <button type="button" className="n-btn" disabled={busy || saving || !valid}
        onClick={() => {
          try { downloadCalculator(title, { ...calculator, fields: currentFields() }, lang); setMessage(''); }
          catch { setMessage(ro ? 'Descărcarea nu a pornit. Verifică setările browserului.' : 'Download could not start. Check your browser settings.'); }
        }}>
        {ro ? 'Descarcă un calculator offline' : 'Download offline calculator'}
      </button>
    </div>
    {message && <p role="status">{message}</p>}
  </div>;
}
