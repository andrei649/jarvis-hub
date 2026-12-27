/* H417 — what the hub measured over a period (GET /api/analytics/insights, admin): tokens and
   estimated cost, the tools replies called, when messages came in, how agents' runs went, the
   skills used and what was learned. Every figure is the hub's own record. A store that could not
   be read is named and its part left out: nothing is shown as zero that nobody counted. */
import React, { useState } from 'react';
import { counted as inWords, say } from '../romanian/words';
import { asLive, Card, Row, State, inpS, note, useApi } from '../panel-kit';
import { showDateTime } from '../clock';
import { MONO } from '../theme/type';

export const INSIGHTS_PATH = '/api/analytics/insights';
const META: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)' };
const QUIET: React.CSSProperties = { color: 'var(--ink-2)' };
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const PARTS: Record<string, string> = {
  usage: 'the cost ledger', chats: 'the saved chats', agents: 'the run history', skills: 'the skill counters', learned: 'what was learned',
};

const n = (value: number) => value.toLocaleString('en-US');
const counted = (value: number, one: string) => inWords(value, one, `${one}s`, n(value));
const usd = (value: number) => `$${value.toFixed(value > 0 && value < 0.01 ? 6 : 2)}`;
const least = (whole: boolean) => (whole ? '' : 'at least ');

/** One name, its bar beside the others of its list, and the figure in words. */
function Bar({ label, value, most, words, ident = false }: { label: string; value: number; most: number; words: string; ident?: boolean }) {
  return <div style={{ display: 'grid', gridTemplateColumns: 'minmax(90px, 30%) 1fr auto', gap: 8, alignItems: 'center', padding: '2px 0' }}>
    <span style={{ ...(ident ? MONO : {}), overflowWrap: 'anywhere' }}>{label}</span>
    <span aria-hidden="true" style={{ height: 8, borderRadius: 4, background: 'var(--surface)' }}>
      <span style={{ display: 'block', height: 8, borderRadius: 4, background: 'var(--accent)', width: `${most ? 100 * value / most : 0}%` }} />
    </span>
    <span style={MONO}>{words}</span>
  </div>;
}

/** The columns of a day or a month: one name for the whole, a title for each. */
function Columns({ name, bars }: { name: string; bars: { label: string; value: number; words: string }[] }) {
  const most = Math.max(1, ...bars.map((bar) => bar.value));
  const top = bars.reduce((best, bar) => (bar.value > best.value ? bar : best), bars[0]);
  return <div role="img" aria-label={`${name}. Most: ${top.label}, ${top.words}.`}
    style={{ display: 'flex', alignItems: 'flex-end', gap: 2, height: 56, borderBottom: '1px solid var(--panel-line)', margin: '4px 0 2px' }}>
    {bars.map((bar) => <span key={bar.label} title={`${bar.label}: ${bar.words}`}
      style={{ flex: 1, minWidth: 1, height: bar.value ? `max(2px, ${100 * bar.value / most}%)` : 0, background: 'var(--accent)' }} />)}
  </div>;
}

export function UsageInsights() {
  const [days, setDays] = useState(30);
  const { d, e, loading, reload } = useApi(`${INSIGHTS_PATH}?days=${days}`, true, true);
  const found = d as any;
  const shown = found && Array.isArray(found.missing) ? found : null;
  const { usage, chats, tools, activity, learned } = shown || {};
  const spent = shown?.by_day || [];
  const messages = activity ? activity.by_hour.reduce((sum: number, value: number) => sum + value, 0) : 0;
  return <Card title="INSIGHTS" live={asLive(shown)} onReload={reload}>
    <label style={META}>period{' '}
      <select value={days} onChange={(event) => setDays(Number(event.target.value))} style={inpS}>
        {[7, 30, 90, 365].map((value) => <option key={value} value={value}>last {value} days</option>)}
      </select>
    </label>
    <State e={e} loading={loading && !shown} n={shown ? 1 : 0} />
    {shown && <div style={META} aria-busy={loading}>
      <p style={QUIET}>{shown.from} to {shown.to}, in whole UTC days. Read from this hub’s own records; no model is asked.</p>
      {shown.missing.length > 0 && <p role="alert" style={{ color: 'var(--amber)' }}>
        Not read: {shown.missing.map((name: string) => PARTS[name] || name).join(', ')}. Its figures are left out below; the hub’s log says why.</p>}

      {usage && <section aria-label="Models and cost">
        <h3>Models and cost</h3>
        <Row><span>calls</span><span style={{ ...MONO, marginLeft: 'auto' }}>{n(usage.calls)}</span></Row>
        <Row><span>tokens</span><span style={{ ...MONO, marginLeft: 'auto' }}>{n(usage.input_tokens)} in · {n(usage.output_tokens)} out</span></Row>
        <Row><span>estimated cost</span><span style={{ ...MONO, marginLeft: 'auto' }}>{usd(usage.cost_usd)}</span></Row>
        {usage.unpriced_calls > 0 && <p style={QUIET}>{counted(usage.unpriced_calls, 'call')} ran on a model without a known price; the cost does not cover them.</p>}
        {usage.unmeasured_calls > 0 && <p style={QUIET}>{counted(usage.unmeasured_calls, 'call')} ended before the provider said what they used.</p>}
        {usage.calls > 0 && spent.length > 1 && <Columns name="Tokens by day" bars={spent.map((row: any) => ({
          label: row.day, value: row.input_tokens + row.output_tokens, words: `${n(row.input_tokens + row.output_tokens)} tokens` }))} />}
        {shown.by_model.slice(0, 8).map((row: any) => <Bar key={`${row.route}|${row.model}|${row.locality}`} ident value={row.calls} most={shown.by_model[0].calls}
          label={row.model} words={`${counted(row.calls, 'call')} · ${row.locality} · ${usd(row.cost_usd)}`} />)}
        {shown.by_model.length > 8 && <p style={QUIET}>and {shown.by_model.length - 8} more models</p>}
      </section>}

      {chats && tools && <section aria-label="Chats and tools">
        <h3>Chats and tools</h3>
        <p>{least(chats.complete)}{counted(chats.chats, 'chat')} with {counted(chats.messages, 'message')}. {n(tools.replies_with_tools)} of {n(chats.replies)} replies used a tool, {least(tools.complete)}{counted(tools.calls, 'call')} in all.</p>
        {!chats.complete && <p style={QUIET}>{n(chats.unread + chats.skipped)} saved chats were not read, so the figures are a lower bound.</p>}
        {tools.top.map((row: any) => <Bar key={row.tool} ident label={row.tool} value={row.calls} most={tools.top[0].calls}
          words={`${counted(row.calls, 'call')} in ${counted(row.chats, 'chat')}`} />)}
        {tools.one_after_another.length > 0 && <>
          <p>Often one after the other:</p>
          <ul>{tools.one_after_another.map((row: any) => <li key={`${row.first}|${row.then}`}><span style={MONO}>{row.first}</span>, then <span style={MONO}>{row.then}</span>: {n(row.times)} times</li>)}</ul>
        </>}
        <p style={QUIET}>Deleted chats and messages imported from another assistant are not counted.</p>
      </section>}

      {activity && <section aria-label="Activity">
        <h3>When messages came in</h3>
        {messages === 0 ? <p>No messages in this period.</p> : <>
          <p>On {counted(activity.active_days, 'day')}. Times are {activity.timezone}; messages of scheduled work are among them.</p>
          <Columns name="Messages by hour" bars={activity.by_hour.map((value: number, hour: number) => ({
            label: `${String(hour).padStart(2, '0')}:00`, value, words: counted(value, 'message') }))} />
          <div aria-hidden="true" style={{ display: 'flex', justifyContent: 'space-between', ...QUIET }}><span>00:00</span><span>12:00</span><span>23:00</span></div>
          {activity.by_weekday.map((value: number, day: number) => <Bar key={WEEKDAYS[day]} label={say(WEEKDAYS[day])} value={value}
            most={Math.max(...activity.by_weekday)} words={n(value)} />)}
        </>}
      </section>}

      {shown.agents?.length > 0 && <section aria-label="Agents">
        <h3>Agents</h3>
        {shown.agents.map((row: any) => <Bar key={row.agent_id} ident label={row.agent_id} value={row.runs} most={shown.agents[0].runs}
          words={`${least(row.complete)}${counted(row.runs, 'run')} · ${Math.round(100 * row.ok_rate)}% without an error · ${(row.avg_latency_ms / 1000).toFixed(1)} s`} />)}
      </section>}

      {shown.skills?.length > 0 && <section aria-label="Skills used">
        <h3>Skills used</h3>
        {shown.skills.map((row: any) => <Row key={row.skill}><span>{row.skill}</span>
          <span style={{ ...MONO, marginLeft: 'auto' }}>{counted(row.uses, 'use')} · {counted(row.views, 'view')} · last used {showDateTime(row.last_used_at)}</span></Row>)}
        <p style={QUIET}>Uses and views are counted since the skill was installed. Being read is not being used.</p>
      </section>}

      {learned && <section aria-label="Learned">
        <h3>Learned</h3>
        <p>{counted(learned.memory + learned.user + learned.facts, 'fact')} and {counted(learned.skill, 'skill')} in this period.
          {learned.undated > 0 && ` ${n(learned.undated)} more have no known time.`}</p>
      </section>}
    </div>}
  </Card>;
}
