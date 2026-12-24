import React, { useEffect, useState } from 'react';
import { pageHref } from '../hud-routing';
import { mono, useApi } from '../panel-kit';
import { useRomanian } from './memory-removal';

export const DAILY_SPEND_PATH = '/api/llm/daily-spend';

type SpendRow = { route: string; model: string; locality: 'cloud' | 'local' | 'unknown';
  calls: number; input_tokens: number; output_tokens: number; cost_usd: number; unpriced_calls: number;
  provider_usage_calls: number; estimated_calls: number; usage_source_unknown_calls: number;
  /** Of the tokens in, what the provider read from its prompt cache and what it wrote there (H363). */
  cache_read_tokens?: number; cache_write_tokens?: number };
type Spend = { ok: true; today: string; day: string; days: string[]; recorded: boolean;
  cost_usd: number; legacy_usd: number; unpriced_calls: number; unmeasured_calls: number;
  rows: SpendRow[]; cap_usd: number | null; today_usd: number; today_unpriced_calls: number; cap_reached: boolean };
const money = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 8 });
const dollars = (value: number) => value !== 0 && Math.abs(value) < 0.00000001
  ? '<$0.00000001' : `$${money.format(value)}`;
const rowKey = (row: SpendRow) => JSON.stringify([row.route, row.model, row.locality]);

export function DailySpend() {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [day, setDay] = useState('');
  const [scope, setScope] = useState('all');
  const [actual, setActual] = useState<{ value: string; day: string; scope: string } | null>(null);
  const path = day ? `${DAILY_SPEND_PATH}?day=${encodeURIComponent(day)}` : DAILY_SPEND_PATH;
  const { d, e, loading, reload } = useApi(path, true, true);
  const data = d as Spend | null;
  // useApi retains the previous answer while a selected day's request is in flight.
  const current = !e && data?.ok === true && Array.isArray(data.days) && Array.isArray(data.rows)
    && (!day || data.day === day) ? data : null;
  const availableDays = data?.ok === true && Array.isArray(data.days) ? data.days : [];
  const rows = current?.rows || [];
  const selected = scope === 'all' ? null : rows.find(row => rowKey(row) === scope);
  const scopeValid = scope === 'all' || !!selected;
  useEffect(() => {
    if (!current) return;
    if (!scopeValid) { setScope('all'); setActual(null); }
    else if (actual && (actual.day !== current.day || actual.scope !== scope)) setActual(null);
  }, [current?.day, scope, scopeValid, actual]);
  const estimate = selected ? selected.cost_usd : (current?.cost_usd || 0);
  const visibleActual = current && scopeValid && actual?.day === current.day && actual.scope === scope ? actual.value : '';
  const amount = visibleActual.trim() === '' ? null : Number(visibleActual);
  const difference = amount !== null && Number.isFinite(amount) && amount >= 0 ? amount - estimate : null;
  const locality = (value: SpendRow['locality']) => value === 'cloud' ? t('Cloud', 'În cloud')
    : value === 'local' ? t('Local', 'Local') : t('Unknown', 'Necunoscută');

  return <section aria-label={t('Daily spend', 'Cheltuieli zilnice')} style={{ borderTop: '1px solid var(--panel-line)', marginTop: 12, paddingTop: 10 }}>
    <h3 style={{ fontSize: 'var(--n-fs-label)', margin: '0 0 8px' }}>{t('Daily spend', 'Cheltuieli zilnice')}</h3>
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
      <label>{t('UTC day', 'Zi UTC')}{' '}
        <select aria-label={t('UTC day', 'Zi UTC')} value={day} onChange={(event) => {
          setDay(event.target.value); setScope('all'); setActual(null);
        }}>
          <option value="">{t('Today', 'Astăzi')}{data?.ok === true ? ` · ${data.today}` : ''}</option>
          {availableDays.filter(value => value !== data?.today).map(value =>
            <option key={value} value={value}>{value}</option>) }
        </select>
      </label>
      <button type="button" className="tool-btn" onClick={reload}>{t('Refresh spend', 'Reîncarcă cheltuielile')}</button>
    </div>
    {e && <p role="status">{t('Daily spend is unavailable. Try refreshing.', 'Cheltuielile zilnice nu sunt disponibile. Încearcă reîncărcarea.')}</p>}
    {!e && loading && !current && <p role="status">{t('Loading daily spend…', 'Se încarcă cheltuielile zilnice…')}</p>}
    {current && <>
      {!current.recorded ? <p>{t('No recorded spend for this UTC day.', 'Nu există cheltuieli înregistrate pentru această zi UTC.')}</p> : <>
        <p>{t('Estimated total', 'Total estimat')} <strong>{dollars(current.cost_usd)}</strong></p>
        <p>{t('Older recorded spend without route details', 'Cheltuieli vechi înregistrate fără detalii pe rute')} {dollars(current.legacy_usd)}</p>
        <p>{current.unpriced_calls} {current.unpriced_calls === 1 ? t('call without a price', 'apel fără preț') : t('calls without a price', 'apeluri fără preț')} · {current.unmeasured_calls} {current.unmeasured_calls === 1 ? t('call without measured usage', 'apel fără utilizare măsurată') : t('calls without measured usage', 'apeluri fără utilizare măsurată')}. {t('Their cost may be missing from the estimate.', 'Costul lor poate lipsi din estimare.')}</p>
        {rows.length > 0 && <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', textAlign: 'left' }}>
          <thead><tr><th>{t('Route / model', 'Rută / model')}</th><th>{t('Location', 'Locație')}</th><th>{t('Calls', 'Apeluri')}</th><th>{t('Tokens in / out', 'Tokenuri intrare / ieșire')}</th><th>{t('Token count source', 'Sursa numărului de tokenuri')}</th><th>{t('Cost estimate', 'Estimarea costului')}</th></tr></thead>
          <tbody>{rows.map(row => <tr key={rowKey(row)}>
            <td style={mono}>{row.route} · {row.model}</td><td>{locality(row.locality)}</td><td>{row.calls}</td>
            <td>{row.input_tokens} / {row.output_tokens}{(row.cache_read_tokens || row.cache_write_tokens) ? <div>
              {t('of the tokens in', 'din cele de intrare')}: {row.cache_read_tokens || 0} {t('read from the provider’s cache', 'citite din memoria cache a furnizorului')} · {row.cache_write_tokens || 0} {t('written to it', 'scrise în ea')}
            </div> : null}</td>
            <td>{row.provider_usage_calls} {t('provider reported', 'raportate de furnizor')} · {row.estimated_calls} {t('estimated', 'estimate')} · {row.usage_source_unknown_calls} {t('unknown', 'necunoscute')}</td>
            <td>{dollars(row.cost_usd)}{row.unpriced_calls ? ` · ${row.unpriced_calls} ${t('unpriced', 'fără preț')}` : ''}</td>
          </tr>)}</tbody>
        </table></div>}
        <div style={{ marginTop: 8 }}>
          <label>{t('Compare with', 'Compară cu')}{' '}
            <select aria-label={t('Compare with', 'Compară cu')} value={scope} onChange={(event) => { setScope(event.target.value); setActual(null); }}>
              <option value="all">{t('Day total', 'Totalul zilei')}</option>
              {rows.map(row => <option key={rowKey(row)} value={rowKey(row)}>{row.route} · {row.model} · {locality(row.locality)}</option>)}
            </select>
          </label>{' '}
          <label>{t('Actual amount (USD)', 'Suma reală (USD)')}{' '}
            <input aria-label={t('Actual amount (USD)', 'Suma reală (USD)')} type="number" min="0" step="any" value={visibleActual}
              onChange={(event) => setActual({ value: event.target.value, day: current.day, scope })} style={{ width: 100 }} />
          </label>
          <p>{t('Your amount stays on this page. It is never saved or sent.', 'Suma introdusă rămâne pe această pagină. Nu este salvată sau trimisă.')}</p>
          {difference !== null && <p role="status">{difference === 0
            ? t('Actual amount matches the selected estimate.', 'Suma reală coincide cu estimarea selectată.')
            : `${t('Actual amount is', 'Suma reală este')} ${dollars(Math.abs(difference))} ${difference > 0 ? t('above', 'peste') : t('below', 'sub')} ${t('the selected estimate.', 'estimarea selectată.')}`}</p>}
        </div>
      </>}
      <p>{current.cap_usd === null ? t('The daily cap is unavailable from the runtime.', 'Plafonul zilnic nu este disponibil din sistem.')
        : current.cap_usd === 0 ? t('The daily cap is disabled.', 'Plafonul zilnic este dezactivat.')
          : `${t('Daily cap', 'Plafon zilnic')} ${dollars(current.cap_usd)} · ${t('today so far', 'astăzi până acum')} ${dollars(current.today_usd)}${current.cap_reached ? ` · ${t('cap reached', 'plafon atins')}` : ''}`}
        {' · '}<a href={pageHref('/v2/console/settings') + '#daily-cloud-limit'}>{t('Change in Settings', 'Schimbă în Setări')}</a></p>
      {!!current.cap_usd && current.today_unpriced_calls > 0 && <p role="status">{t(
        'A call today has no known price. The daily cap holds further cloud requests until the next UTC day.',
        'Un apel de astăzi nu are un preț cunoscut. Plafonul oprește cererile cloud până la începutul zilei următoare în UTC.')}</p>}
      <p>{t('The cap checks recorded estimates before supported routing. Your bill may be higher.',
        'Plafonul verifică estimările înregistrate înainte de rutarea compatibilă. Factura poate fi mai mare.')}</p>
    </>}
  </section>;
}
