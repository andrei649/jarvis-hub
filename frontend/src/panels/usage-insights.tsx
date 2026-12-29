/* H417 — what the hub measured over a period (GET /api/analytics/insights, admin): tokens and
   estimated cost, the tools replies called, how tool calls ended and whether the measuring itself
   works (H047), when messages came in, how agents' runs went, the
   skills used and what was learned. Every figure is the hub's own record. A store that could not
   be read is named and its part left out: nothing is shown as zero that nobody counted. */
import React, { useState } from 'react';
import { counted as inWords, say } from '../romanian/words';
import { asLive, Card, Row, State, inpS, note, useApi } from '../panel-kit';
import { apiDownload } from '../api/client';
import { showDateTime } from '../clock';
import { MONO } from '../theme/type';
import { SortTable } from './sort-table';
import { RecentTurns } from './recent-turns';

export const INSIGHTS_PATH = '/api/analytics/insights';
const META: React.CSSProperties = { ...note, fontSize: 'var(--n-fs-meta)' };
const QUIET: React.CSSProperties = { color: 'var(--ink-2)' };
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const PARTS: Record<string, string> = {
  usage: 'the cost ledger', cloud_requests: 'the ledger of cloud requests', chats: 'the saved chats', tool_outcomes: 'how tool calls ended', agents: 'the run history', skills: 'the skill counters', learned: 'what was learned',
};

const RECORDS: Record<string, string> = {
  cost_ledger: 'Cost ledger', tool_outcomes: 'How tool calls ended', size_comparison: 'Token estimates against providers’ counts', run_history: 'Agents’ runs', network_ledger: 'Network connections',
  tool_trail: 'Tool events', traces: 'Traces of turns', trace_history: 'History of turns', trace_export: 'Traces sent to a collector', computer_watch: 'Watch on memory and disks', hub_parts: 'The hub’s parts',
};

const n = (value: number) => value.toLocaleString('en-US');
const counted = (value: number, one: string) => inWords(value, one, `${one}s`, n(value));
const usd = (value: number) => `$${value.toFixed(value > 0 && value < 0.01 ? 6 : 2)}`;
const least = (whole: boolean) => (whole ? '' : 'at least ');

/** A rate as people read it; one that is not zero never reads 0%. */
const share = (rate: number | null) => (rate === null ? say('none ended') : rate > 0 && rate < 0.001 ? say('under 0.1%') : `${(100 * rate).toFixed(rate > 0 && rate < 0.1 ? 1 : 0)}%`);

type Ended = { calls: number; failed: number; waiting: number; repeated: number; failure_rate: number | null };
type EndedTool = Ended & { tool: string; last_failed: string | null; reasons: { reason: string; count: number }[] };
type EndedDay = Ended & { day: string; recorded: boolean };
type Outcomes = Ended & { counted_since: string | null; by_tool: EndedTool[]; by_day: EndedDay[] };
type Kept = { name: string; status: 'ok' | 'degraded'; since: string | null; last: string | null; detail: string };

type Counted = { calls: number; input_tokens: number; output_tokens: number; cost_usd: number; unpriced_calls: number;
  provider_usage_calls: number; estimated_calls: number; usage_source_unknown_calls: number };
type Places = { local: number; cloud: number; unknown: number };
type UsageDay = Counted & { day: string; recorded: boolean; tokens_recorded: boolean; tokens_by_place: Places; unmeasured_calls: number; legacy_usd: number };
type UsageModel = Counted & { route: string; model: string; locality: keyof Places };
type Totals = Counted & { unmeasured_calls: number; legacy_usd: number; recorded_days: number; days_without_tokens: number };
type Cloud = { requests: number; cost_usd: number; unconfirmed_requests: number; unconfirmed_usd: number; unpriced_requests: number; charged_requests: number };

const PLACES: [keyof Places, string, string][] = [['local', 'on this computer or your network', 'var(--green)'], ['cloud', 'in the cloud', 'var(--amber)'], ['unknown', 'place not known', 'var(--ink-2)']];
const tokensOf = (row: Counted) => row.input_tokens + row.output_tokens;

/** Whose the token counts of some calls are (H143). */
function source(row: Counted): string {
  if (!row.calls) return '';
  if (row.provider_usage_calls === row.calls) return 'provider’s own count';
  if (row.estimated_calls === row.calls) return 'estimated here';
  return [[row.provider_usage_calls, say('provider’s own')], [row.estimated_calls, 'estimated here'], [row.usage_source_unknown_calls, 'source not known']]
    .filter(([count]) => count).map(([count, words]) => `${n(count as number)} ${words}`).join(' · ');
}

/** What the figures of the period rest on, and what they leave out. */
function Certainty({ usage, cloud, days }: { usage: Totals; cloud: Cloud | null; days: number }) {
  const gap = days - usage.recorded_days;
  return <section aria-label="How certain these figures are">
    {usage.calls > 0 && <p>{share(usage.provider_usage_calls / usage.calls)} of the calls carry the provider’s own token count
      ({n(usage.provider_usage_calls)} of {n(usage.calls)}). Counted here instead, as an estimate: {n(usage.estimated_calls)}. Source not kept: {n(usage.usage_source_unknown_calls)}.</p>}
    <p>The cost is worked out from these tokens and the published prices; it is not an invoice.
      {usage.unpriced_calls > 0 && ` ${counted(usage.unpriced_calls, 'call')} ran on a model without a known price; the cost does not cover them.`}
      {usage.unmeasured_calls > 0 && ` ${counted(usage.unmeasured_calls, 'call')} ended before the provider said what they used.`}
      {usage.legacy_usd > 0 && ` ${usd(usage.legacy_usd)} of it is from days that were kept as an amount only.`}</p>
    {gap > 0 && <p>{counted(gap, 'day')} of {n(days)} {gap === 1 ? 'has' : 'have'} no record: no model ran then, or this hub was not measuring yet.</p>}
    {cloud && cloud.requests > 0 && <p>By the cloud providers’ own counts, request by request: {usd(cloud.cost_usd)} for {counted(cloud.requests, 'request')}.
      {cloud.charged_requests > 0 && ` For ${n(cloud.charged_requests)} the provider said the charge itself.`}
      {cloud.unconfirmed_requests > 0 && ` ${counted(cloud.unconfirmed_requests, 'request')} ${cloud.unconfirmed_requests === 1 ? 'is' : 'are'} not confirmed and can add up to ${usd(cloud.unconfirmed_usd)}.`}
      {cloud.unpriced_requests > 0 && ` ${counted(cloud.unpriced_requests, 'request')} without a known price ${cloud.unpriced_requests === 1 ? 'is' : 'are'} not in it.`}</p>}
  </section>;
}

/** The tokens of each day, stacked by where the model ran. A day without tokens to show has a dash. */
function DayBars({ rows }: { rows: UsageDay[] }) {
  const most = Math.max(1, ...rows.map(tokensOf));
  const top = rows.reduce((best, row) => (tokensOf(row) > tokensOf(best) ? row : best), rows[0]);
  return <>
    <div role="img" aria-label={`Tokens by day. Most: ${top.day}, ${n(tokensOf(top))} tokens.`}
      style={{ display: 'flex', alignItems: 'flex-end', gap: 2, height: 72, borderBottom: '1px solid var(--panel-line)', margin: '4px 0 2px' }}>
      {rows.map((row) => <span key={row.day} style={{ flex: 1, minWidth: 1, height: '100%', display: 'flex', flexDirection: 'column', justifyContent: 'flex-end' }}
        title={`${row.day}: ${row.tokens_recorded ? PLACES.filter(([place]) => row.tokens_by_place[place]).map(([place, words]) => `${n(row.tokens_by_place[place])} ${words}`).join(', ') || counted(0, 'token')
          : row.recorded ? 'tokens not recorded' : 'nothing recorded'}`}>
        {row.tokens_recorded ? PLACES.map(([place, , color]) => <span key={place} style={{ background: color,
          height: row.tokens_by_place[place] ? `max(2px, ${100 * row.tokens_by_place[place] / most}%)` : 0 }} />)
          : row.recorded && <span style={{ borderTop: '2px dotted var(--ink-2)' }} />}
      </span>)}
    </div>
    <p style={QUIET}>{PLACES.filter(([place]) => rows.some((row) => row.tokens_by_place[place])).map(([place, words, color]) =>
      <span key={place} style={{ marginRight: 12 }}><span aria-hidden="true" style={{ display: 'inline-block', width: 8, height: 8, marginRight: 4, background: color }} />{words}</span>)}</p>
  </>;
}

/** Tokens and cost of the period: the certainty of them, each day and each model (H143). */
function Usage({ usage, cloud, byDay, byModel, days }: { usage: Totals; cloud: Cloud | null; byDay: UsageDay[]; byModel: UsageModel[]; days: number }) {
  const kept = byDay.filter((row) => row.recorded);
  const known = (row: UsageDay, value: number) => (row.tokens_recorded ? value : null);
  const unknown = 'not recorded';
  return <section aria-label="Models and cost">
    <h3>Models and cost</h3>
    <Row><span>calls</span><span style={{ ...MONO, marginLeft: 'auto' }}>{n(usage.calls)}</span></Row>
    <Row><span>tokens</span><span style={{ ...MONO, marginLeft: 'auto' }}>{n(usage.input_tokens)} in · {n(usage.output_tokens)} out</span></Row>
    <Row><span>estimated cost</span><span style={{ ...MONO, marginLeft: 'auto' }}>{usd(usage.cost_usd)}</span></Row>
    <Certainty usage={usage} cloud={cloud} days={days} />
    {usage.calls > 0 && byDay.length > 1 && <DayBars rows={byDay} />}
    {kept.length > 0 && <SortTable<UsageDay> label="Tokens and cost by day" rows={kept} rowKey={(row) => row.day} first="day" limit={10} columns={[
      { key: 'day', head: 'UTC day', value: (row) => row.day },
      { key: 'calls', head: 'Calls', value: (row) => known(row, row.calls), show: (row) => <>{row.tokens_recorded ? n(row.calls) : unknown}{row.unmeasured_calls > 0 && ` · ${n(row.unmeasured_calls)} not measured`}</> },
      { key: 'tokens', head: 'Tokens in / out', value: (row) => known(row, tokensOf(row)), show: (row) => (row.tokens_recorded ? `${n(row.input_tokens)} / ${n(row.output_tokens)}` : unknown) },
      { key: 'cost', head: 'Cost', value: (row) => row.cost_usd, show: (row) => <>{usd(row.cost_usd)}{row.unpriced_calls > 0 && ` · ${n(row.unpriced_calls)} unpriced`}</> },
      { key: 'source', head: 'Token source', value: (row) => (row.calls ? row.provider_usage_calls / row.calls : null), show: (row) => source(row) || unknown },
    ]} />}
    {byModel.length > 0 && <SortTable<UsageModel> label="Tokens and cost by model" rows={byModel} rowKey={(row) => `${row.route}|${row.model}|${row.locality}`} first="calls" limit={8} columns={[
      { key: 'model', head: 'Model', value: (row) => row.model, ident: true, show: (row) => (row.model === 'other' && row.route === 'other' ? 'other models, counted together' : row.model) },
      { key: 'place', head: 'Where', value: (row) => say(row.locality) },
      { key: 'calls', head: 'Calls', value: (row) => row.calls, show: (row) => n(row.calls) },
      { key: 'tokens', head: 'Tokens in / out', value: tokensOf, show: (row) => `${n(row.input_tokens)} / ${n(row.output_tokens)}` },
      { key: 'cost', head: 'Cost', value: (row) => row.cost_usd, show: (row) => <>{usd(row.cost_usd)}{row.unpriced_calls > 0 && ` · ${n(row.unpriced_calls)} unpriced`}</> },
      { key: 'source', head: 'Token source', value: (row) => (row.calls ? row.provider_usage_calls / row.calls : null), show: source },
    ]} />}
  </section>;
}

/** How the calls of each tool ended, from the hub's own count of every call. */
function ToolOutcomes({ found }: { found: Outcomes }) {
  if (!found.counted_since) return <section aria-label="Tool failures">
    <h3>Tool failures</h3><p>No tool call has ended since counting began.</p></section>;
  return <section aria-label="Tool failures">
    <h3>Tool failures</h3>
    <p>{n(found.failed)} of {counted(found.calls, 'tool call')} failed ({share(found.failure_rate)}).
      {found.waiting > 0 && ` ${n(found.waiting)} more waited for your approval and count as neither.`}</p>
    <p style={QUIET}>Counted since {found.counted_since.slice(0, 10)} for each tool a model asked for in a turn, scheduled work and deleted chats included.
      A refused call counts as failed.</p>
    {found.failed > 0 && found.by_day.length > 1 && <Columns name="Failed tool calls by day" bars={found.by_day.map((row) => ({
      label: row.day, value: row.failed, words: row.recorded ? `${n(row.failed)} of ${counted(row.calls, 'call')} failed` : 'nothing recorded' }))} />}
    {found.by_tool.length > 0 && <SortTable label="How the calls of each tool ended" rows={found.by_tool} rowKey={(row) => row.tool} first="calls" columns={[
      { key: 'tool', head: 'Tool', value: (row) => row.tool, ident: true },
      { key: 'calls', head: 'Calls', value: (row) => row.calls, show: (row) => <>{n(row.calls)}{row.waiting > 0 && ` · ${n(row.waiting)} waited`}</> },
      { key: 'failed', head: 'Failed', value: (row) => row.failed, show: (row) => n(row.failed) },
      { key: 'rate', head: 'Failure rate', value: (row) => row.failure_rate, show: (row) => share(row.failure_rate) },
      { key: 'why', head: 'Last failed, and why', value: (row) => row.last_failed, show: (row) => (row.last_failed
        ? `${row.last_failed}: ${row.reasons.slice(0, 3).map((item) => `${item.reason} (${n(item.count)})`).join(', ')}` : '') },
    ]} />}
  </section>;
}

/** Whether each record these figures are read from is being kept. */
function Monitoring({ found }: { found: { status: string; exported_to?: string; records: Kept[] } }) {
  const bad = found.records.filter((row) => row.status === 'degraded');
  return <section aria-label="Monitoring">
    <h3>Monitoring</h3>
    {bad.length ? <p role="alert" style={{ color: 'var(--amber)' }}>Needs a look: {bad.map((row) => RECORDS[row.name] || row.name).join(', ')}.</p>
      : <p>Every record is being kept.</p>}
    {found.records.map((row) => <Row key={row.name}><span>{RECORDS[row.name] || row.name}: {row.status === 'ok' ? 'working' : say(row.status)}
      {row.detail && <span style={QUIET}> · {row.detail}</span>}</span>
      <span style={{ marginLeft: 'auto' }}>{row.last ? `last ${showDateTime(row.last)}` : row.since ? `since ${showDateTime(row.since)}` : ''}</span></Row>)}
    {found.exported_to
      ? <p style={QUIET}>{`These records stay on this computer, except the traces of turns. They go to ${found.exported_to}, as set under observability in Settings.`}</p>
      : <p style={QUIET}>These records stay on this computer. Nerva sends its measurements to no collector.</p>}
    <TraceFile />
    <RecentTurns />
  </section>;
}

/** H282 — the turns of the last fourteen days as an OpenTelemetry file, without what was said. */
function TraceFile() {
  const [said, setSaid] = useState('');
  const failed = (error: any) => { if (error?.name !== 'AbortError') setSaid(`${say('Not downloaded:')} ${error?.body?.error || error?.message || error}`); };
  const download = () => {
    setSaid('');
    apiDownload('/api/admin/traces/export?days=14', 'nerva-traces.jsonl', { admin: true, onRefused: failed })
      .then(() => setSaid(say('The browser saves the file. Nothing was sent anywhere else.'))).catch(failed);
  };
  return <div>
    <button className="tool-btn" onClick={download}>download the traces of 14 days</button>
    <p style={QUIET}>What each turn did and cost, as OpenTelemetry JSON lines, without your words or the answers.</p>
    {said && <p role="status">{said}</p>}
  </div>;
}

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
  // useApi keeps the last answer while another period loads: figures of 30 days never stand under "7 days".
  const shown = found && Array.isArray(found.missing) && found.days === days ? found : null;
  const { usage, chats, tools, activity, learned } = shown || {};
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

      {usage && <Usage usage={usage} cloud={shown.cloud_requests} byDay={shown.by_day} byModel={shown.by_model} days={shown.days} />}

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

      {shown.tool_outcomes && <ToolOutcomes found={shown.tool_outcomes} />}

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

      {shown.monitoring && <Monitoring found={shown.monitoring} />}
    </div>}
  </Card>;
}
