import React, { useEffect, useState } from 'react';
import { apiPost } from '../api/client';
import { pageHref } from '../hud-routing';
import { mono, useApi } from '../panel-kit';
import { useRomanian } from './memory-removal';

export const DAILY_SPEND_PATH = '/api/llm/daily-spend';
export const DAILY_SPEND_CHECK_PATH = '/api/llm/daily-spend/check';

type SpendRow = { route: string; model: string; locality: 'cloud' | 'local' | 'unknown';
  calls: number; input_tokens: number; output_tokens: number; cost_usd: number; unpriced_calls: number;
  provider_usage_calls: number; estimated_calls: number; usage_source_unknown_calls: number;
  /** Of the tokens in, what the provider read from its prompt cache and what it wrote there (H363). */
  cache_read_tokens?: number; cache_write_tokens?: number };
/** One provider's model that day, request by request, as the provider counted them (H370). */
type ProviderRow = { provider: string; model: string; requests: number; refused_requests: number;
  unconfirmed_requests: number; unpriced_requests: number; charged_requests: number; input_tokens: number;
  output_tokens: number; cache_read_tokens: number; cache_write_tokens: number; cost_usd: number; unconfirmed_usd: number };
type Scope = { key: string; label: string; usd: number; tokensIn: number; tokensOut: number };
type Actual = { value: string; tokensIn: string; tokensOut: string; day: string; scope: string };
type ProviderDay = Omit<ProviderRow, 'provider' | 'model'> & { rows: ProviderRow[] };
type Spend = { provider?: ProviderDay; today_set_aside_usd?: number;
  today_unconfirmed_requests?: number; ok: true; today: string; day: string; days: string[]; recorded: boolean;
  cost_usd: number; legacy_usd: number; unpriced_calls: number; unmeasured_calls: number;
  rows: SpendRow[]; cap_usd: number | null; today_usd: number; today_unpriced_calls: number; cap_reached: boolean };
const money = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 8 });
const dollars = (value: number) => value !== 0 && Math.abs(value) < 0.00000001
  ? '<$0.00000001' : `$${money.format(value)}`;
const rowKey = (row: SpendRow) => JSON.stringify([row.route, row.model, row.locality]);
const providerKey = (row: ProviderRow) => JSON.stringify(['provider', row.provider, row.model]);
const typed = (value: string) => {
  const amount = value.trim() === '' ? null : Number(value);
  return amount !== null && Number.isFinite(amount) && amount >= 0 ? amount : null;
};

function ProviderRequests({ total, today, ro }: { total: ProviderDay; today: boolean; ro: boolean }) {
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [check, setCheck] = useState<{ busy: boolean; said: string }>({ busy: false, said: '' });
  const ask = () => {
    setCheck({ busy: true, said: '' });
    apiPost(DAILY_SPEND_CHECK_PATH, {}, { admin: true })
      .then((found: any) => setCheck({ busy: false, said: String(found?.message || '') }))
      .catch((error: any) => setCheck({ busy: false, said: error?.body?.message
        || t('The check could not be made. Try again.', 'Verificarea nu a putut fi făcută. Încearcă din nou.') }));
  };
  return <>
    <h4 style={{ fontSize: 'var(--n-fs-label)', margin: '8px 0' }}>{t('Requests to cloud providers', 'Cereri către furnizorii cloud')}</h4>
    <p>{t('At the providers’ own counts', 'După numărătoarea furnizorilor')} <strong>{dollars(total.cost_usd)}</strong>
      {total.unconfirmed_requests > 0 ? ` · ${t('up to', 'cel mult')} ${dollars(total.unconfirmed_usd)} ${t('more not confirmed', 'în plus neconfirmat')} (${total.unconfirmed_requests} ${total.unconfirmed_requests === 1 ? t('request', 'cerere') : t('requests', 'cereri')} ${t('running, stopped or cut off', 'în curs, oprite sau întrerupte')})` : ''}</p>
    <div style={{ overflowX: 'auto' }}><table aria-label={t('Requests to cloud providers', 'Cereri către furnizorii cloud')} style={{ width: '100%', textAlign: 'left' }}>
      <thead><tr><th>{t('Provider / model', 'Furnizor / model')}</th><th>{t('Requests', 'Cereri')}</th><th>{t('Tokens in / out', 'Tokenuri intrare / ieșire')}</th><th>{t('Cost', 'Cost')}</th></tr></thead>
      <tbody>{total.rows.map(row => <tr key={providerKey(row)}>
        <td style={mono}>{row.provider} · {row.model}</td>
        <td>{row.requests}{row.unconfirmed_requests ? ` · ${row.unconfirmed_requests} ${t('not confirmed', 'neconfirmate')}` : ''}{row.refused_requests ? ` · ${row.refused_requests} ${t('refused by the provider', 'refuzate de furnizor')}` : ''}</td>
        <td>{row.input_tokens} / {row.output_tokens}{(row.cache_read_tokens || row.cache_write_tokens) ? ` · ${row.cache_read_tokens} ${t('read from its cache', 'citite din memoria lui cache')} · ${row.cache_write_tokens} ${t('written to it', 'scrise în ea')}` : ''}</td>
        <td>{dollars(row.cost_usd)}{row.unconfirmed_usd ? ` · ${t('up to', 'cel mult')} ${dollars(row.unconfirmed_usd)} ${t('more', 'în plus')}` : ''}{row.unpriced_requests ? ` · ${row.unpriced_requests} ${t('unpriced', 'fără preț')}` : ''}{row.charged_requests ? ` · ${t('charge reported by the provider', 'sumă raportată de furnizor')}` : ''}</td>
      </tr>)}</tbody>
    </table></div>
    {today && total.rows.some(row => row.provider === 'openrouter') && <p>
      <button type="button" className="tool-btn" disabled={check.busy} onClick={ask}>{t('Check with OpenRouter', 'Verifică la OpenRouter')}</button>{' '}
      {t('Asks what your key was charged today.', 'Întreabă cât a fost taxată cheia ta astăzi.')}</p>}
    {check.said && <p role="status">{check.said}</p>}
  </>;
}

export function DailySpend() {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const [day, setDay] = useState('');
  const [scope, setScope] = useState('all');
  const [actual, setActual] = useState<Actual | null>(null);
  const path = day ? `${DAILY_SPEND_PATH}?day=${encodeURIComponent(day)}` : DAILY_SPEND_PATH;
  const { d, e, loading, reload } = useApi(path, true, true);
  const data = d as Spend | null;
  // useApi retains the previous answer while a selected day's request is in flight.
  const current = !e && data?.ok === true && Array.isArray(data.days) && Array.isArray(data.rows)
    && (!day || data.day === day) ? data : null;
  const availableDays = data?.ok === true && Array.isArray(data.days) ? data.days : [];
  const rows = current?.rows || [];
  const sent = current?.provider?.rows?.length ? current.provider : null;
  const locality = (value: SpendRow['locality']) => value === 'cloud' ? t('Cloud', 'În cloud')
    : value === 'local' ? t('Local', 'Local') : t('Unknown', 'Necunoscută');
  const sum = (key: 'input_tokens' | 'output_tokens') => rows.reduce((total, row) => total + row[key], 0);
  const scopes: Scope[] = [
    sent ? { key: 'all', label: t('All cloud requests', 'Toate cererile cloud'), usd: sent.cost_usd, tokensIn: sent.input_tokens, tokensOut: sent.output_tokens }
      : { key: 'all', label: t('Day total', 'Totalul zilei'), usd: current?.cost_usd || 0, tokensIn: sum('input_tokens'), tokensOut: sum('output_tokens') },
    ...(sent ? sent.rows.map(row => ({ key: providerKey(row), label: `${row.provider} · ${row.model}`, usd: row.cost_usd,
      tokensIn: row.input_tokens, tokensOut: row.output_tokens })) : []),
    ...rows.map(row => ({ key: rowKey(row), label: `${row.route} · ${row.model} · ${locality(row.locality)}`, usd: row.cost_usd,
      tokensIn: row.input_tokens, tokensOut: row.output_tokens })),
  ];
  const selected = scopes.find(item => item.key === scope);
  const scopeValid = !!selected;
  useEffect(() => {
    if (!current) return;
    if (!scopeValid) { setScope('all'); setActual(null); }
    else if (actual && (actual.day !== current.day || actual.scope !== scope)) setActual(null);
  }, [current?.day, scope, scopeValid, actual]);
  const visible = current && scopeValid && actual?.day === current.day && actual.scope === scope ? actual
    : { value: '', tokensIn: '', tokensOut: '' };
  const enter = (part: Partial<Actual>) => current && setActual({ ...visible, ...part, day: current.day, scope });
  const amount = typed(visible.value);
  // Sums of prices that are not whole numbers in binary: less than a billionth is no difference.
  const gap = amount === null || !selected ? null : amount - selected.usd;
  const difference = gap !== null && Math.abs(gap) < 1e-9 ? 0 : gap;
  const tokenGaps = ([[t('Tokens in', 'Tokenuri intrare'), typed(visible.tokensIn), selected?.tokensIn || 0],
    [t('Tokens out', 'Tokenuri ieșire'), typed(visible.tokensOut), selected?.tokensOut || 0]] as [string, number | null, number][])
    .filter(([, count]) => count !== null).map(([name, count, own]) => `${name}: ${count === own ? t('the same', 'la fel')
      : `${Math.abs(count! - own)} ${count! > own ? t('more than Nerva counted', 'mai mult decât a numărat Nerva') : t('fewer than Nerva counted', 'mai puțin decât a numărat Nerva')}`}`);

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
        {sent && <ProviderRequests key={current.day} total={sent} today={current.day === current.today} ro={ro} />}
        {sent && rows.length > 0 && <h4 style={{ fontSize: 'var(--n-fs-label)', margin: '8px 0' }}>{t('By route', 'Pe rute')}</h4>}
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
              {scopes.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}
            </select>
          </label>{' '}
          <label>{t('Actual amount (USD)', 'Suma reală (USD)')}{' '}
            <input aria-label={t('Actual amount (USD)', 'Suma reală (USD)')} type="number" min="0" step="any" value={visible.value}
              onChange={(event) => enter({ value: event.target.value })} style={{ width: 100 }} />
          </label>{' '}
          {([['tokensIn', t('Actual tokens in', 'Tokenuri reale intrare')], ['tokensOut', t('Actual tokens out', 'Tokenuri reale ieșire')]] as ['tokensIn' | 'tokensOut', string][]).map(([part, name]) =>
            <label key={part}>{name}{' '}
              <input aria-label={name} type="number" min="0" step="1" value={visible[part]}
                onChange={(event) => enter({ [part]: event.target.value })} style={{ width: 100 }} />{' '}
            </label>)}
          <p>{t('What you type stays on this page. It is never saved or sent.', 'Ce introduci rămâne pe această pagină. Nu este salvat sau trimis.')}</p>
          {tokenGaps.length > 0 && <p role="status">{tokenGaps.join(' · ')}</p>}
          {difference !== null && <p role="status">{difference === 0
            ? t('Actual amount matches the selected estimate.', 'Suma reală coincide cu estimarea selectată.')
            : `${t('Actual amount is', 'Suma reală este')} ${dollars(Math.abs(difference))} ${difference > 0 ? t('above', 'peste') : t('below', 'sub')} ${t('the selected estimate.', 'estimarea selectată.')}`}</p>}
        </div>
      </>}
      <p>{current.cap_usd === null ? t('The daily cap is unavailable from the runtime.', 'Plafonul zilnic nu este disponibil din sistem.')
        : current.cap_usd === 0 ? t('The daily cap is disabled.', 'Plafonul zilnic este dezactivat.')
          : `${t('Daily cap', 'Plafon zilnic')} ${dollars(current.cap_usd)} · ${t('today so far', 'astăzi până acum')} ${dollars(current.today_usd)}${current.today_set_aside_usd ? ` (${t('of which set aside for unconfirmed requests', 'din care rezervat pentru cereri neconfirmate')} ${dollars(current.today_set_aside_usd)})` : ''}${current.cap_reached ? ` · ${t('cap reached', 'plafon atins')}` : ''}`}
        {' · '}<a href={pageHref('/v2/console/settings') + '#daily-cloud-limit'}>{t('Change in Settings', 'Schimbă în Setări')}</a></p>
      {!!current.cap_usd && current.today_unpriced_calls > 0 && <p role="status">{t(
        'A call today has no known price. The daily cap holds further cloud requests until the next UTC day.',
        'Un apel de astăzi nu are un preț cunoscut. Plafonul oprește cererile cloud până la începutul zilei următoare în UTC.')}</p>}
      <p>{t('Before each request to a cloud model the cap sets aside the most it is expected to cost and holds a request that does not fit. Cloud voices, cloud image and video generation and other profiles are not counted.',
        'Înainte de fiecare cerere către un model cloud, plafonul rezervă costul maxim estimat și oprește o cerere care nu încape. Vocile cloud, generarea de imagini și video în cloud și celelalte profiluri nu sunt incluse.')}</p>
    </>}
  </section>;
}
