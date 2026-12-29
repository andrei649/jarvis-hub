/* CONTEXT METER (H412) — what fills the model's window for one conversation.

     · GET /sessions/{session_id}/context   (admin tier)  routers/sessions.py

   The route reads the SAME policy object the compaction loop uses (the window, the soft
   tier where images go first, the hard tier where older text is summarised), so the bar and
   the tier names here are the compressor's own, never a second estimate. Every figure is an
   estimate from the runtime's token estimator and the panel says so; when the provider
   measured the last request (H673) that number is shown beside it, and `comparison` (H048) says in
   the hub's words how far off the estimate was for that request and for the model's last ones. `capacity` says where the
   window itself comes from; a size the provider did not report carries the word "estimated".

   The categories (system, tools, skills, memory, history, attachments) add up to `used`;
   `free` is the rest of the window. `last_compaction` (H390) is the newest one the audit log has
   for this conversation, with the hub's own words and whether its row is still as written. Read-only: nothing here compacts or changes the
   conversation: /compress in the chat does, and /compress --preview says what the next turn does by itself. */
import React, { useState } from 'react';
import { useApi, arr, mono, note, asLive, Card, State, Row, Tag, inpS } from '../panel-kit';
import { LABEL } from '../theme/type';
import { showDateTime } from '../clock';

/* Categories are told apart by hue (with a legend). `system` takes the info role: Classic
   resolves it to --accent-light as before, while a Nerva theme maps --accent-light to its
   emphasis ink, which would be the same ink as `history`. */
export const CATEGORY_COLORS: Record<string, string> = {
  system: 'var(--n-info)',
  tools: 'var(--amber)',
  skills: 'var(--violet)',
  memory: 'var(--green)',
  history: 'var(--ink)',
  attachments: 'var(--red)',
  free: 'var(--panel-line)',
};

const TIER_TEXT: Record<string, string> = {
  none: 'below the soft tier — the next request sends this conversation unchanged',
  images: 'above the soft tier — older images are dropped first',
  summarize: 'above the hard tier — older text is summarised (first and latest turns kept)',
};

function tierText(meter: any): string {
  const engine = meter.engine;
  if (meter.compaction_tier === 'summarize' && engine && engine.name !== 'summary') {
    return `above the hard tier — older messages ${engine.does} (first and latest turns kept)`;
  }
  return TIER_TEXT[meter.compaction_tier] || '';
}

export function MeterBar({ meter }: { meter: any }) {
  const window = Number(meter?.window) || 0;
  const cats = arr(meter, 'categories');
  if (!window) return null;
  return (
    <div role="img" aria-label={`context ${meter.used} of ${window} tokens`}
      style={{ display: 'flex', height: 12, border: '1px solid var(--panel-line)', borderRadius: 3, overflow: 'hidden' }}>
      {cats.map((c: any) => (
        <div key={c.name} data-cat={c.name} title={`${c.name}: ${c.tokens} tokens`}
          style={{ width: `${Math.min(100, (100 * (Number(c.tokens) || 0)) / window)}%`, background: CATEGORY_COLORS[c.name] }} />
      ))}
    </div>
  );
}

export function ContextMeterPanel() {
  const sessions = useApi('/sessions');
  const first = arr(sessions.d, 'sessions')[0];
  const fallback = first?.session_id || first?.id || '';
  const [typed, setTyped] = useState('');
  const sid = (typed || fallback || '').trim();
  const { d, e, loading, reload } = useApi(sid ? `/sessions/${encodeURIComponent(sid)}/context` : '/sessions/-/context', !!sid, true);
  const meter = sid ? d : null;
  return (
    <Card title="Context meter" sub="what fills the model's window · estimates" live={asLive(meter)} onReload={reload}>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>session</span>
        <input aria-label="session id" style={{ ...inpS, flex: 1 }} placeholder={fallback || 'session id'}
          value={typed} onChange={(ev) => setTyped(ev.target.value)} />
      </Row>
      {!sid ? <div style={{ fontSize: 'var(--n-fs-label)', color: 'var(--ink-2)' }}>No conversation to measure yet.</div> : null}
      {sid ? <State e={e} loading={loading && !meter} n={meter ? 1 : 0} /> : null}
      {meter ? (
        <div>
          <div style={{ ...note, margin: '6px 0' }}>
            {Number(meter.used).toLocaleString()} of {Number(meter.window).toLocaleString()} tokens ({meter.percent}%) · model {meter.model || 'default'}
          </div>
          {meter.capacity ? (
            <div style={{ fontSize: 'var(--n-fs-label)', margin: '0 0 6px' }} data-testid="capacity">
              The model reads {Number(meter.capacity.tokens).toLocaleString()} tokens at once{' '}
              {meter.capacity.estimated ? <Tag>estimated</Tag> : null} {String(meter.capacity.words || '').replace(/^estimated: /, '')}
            </div>
          ) : null}
          <MeterBar meter={meter} />
          {arr(meter, 'categories').map((c: any) => (
            <Row key={c.name}>
              <span style={{ width: 10, height: 10, background: CATEGORY_COLORS[c.name], display: 'inline-block' }} />
              <span style={{ ...LABEL, fontSize: 'var(--n-fs-label)', width: 90 }}>{c.name}</span>
              <span style={{ ...mono, marginLeft: 'auto' }}>{Number(c.tokens).toLocaleString()}</span>
              <Tag>{(Number(c.share) * 100).toFixed(1)}%</Tag>
            </Row>
          ))}
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-label)', width: 100 }}>free</span>
            <span style={{ ...mono, marginLeft: 'auto' }}>{Number(meter.free).toLocaleString()}</span>
          </Row>
          <div style={{ fontSize: 'var(--n-fs-label)', marginTop: 6 }} data-testid="tier">
            Compaction tier <Tag>{meter.compaction_tier}</Tag> {tierText(meter)}
          </div>
          {meter.engine ? (
            <div style={{ fontSize: 'var(--n-fs-label)', marginTop: 4 }} data-testid="engine">
              Context engine <Tag>{meter.engine.name}</Tag> {meter.engine.on
                ? `older messages ${meter.engine.does}`
                : 'waits: Compress long context is off in Settings, Memory'}
            </div>
          ) : null}
          {meter.last_compaction ? (
            <div style={{ fontSize: 'var(--n-fs-label)', marginTop: 4 }} data-testid="last-compaction">
              Last compaction {showDateTime(Number(meter.last_compaction.at) * 1000)}: {meter.last_compaction.words}
              {meter.last_compaction.verified ? null : <Tag c="var(--red)">not verified</Tag>}
            </div>
          ) : null}
          {arr(meter.quality, 'lines').length ? (
            <div style={{ fontSize: 'var(--n-fs-label)', marginTop: 4 }} data-testid="quality">
              {arr(meter.quality, 'lines').map((line: string) => <div key={line}>{line}</div>)}
            </div>
          ) : null}
          {meter.measured ? (
            <div style={{ fontSize: 'var(--n-fs-label)', color: 'var(--ink-2)' }}>The provider measured the last request at {Number(meter.measured).toLocaleString()} tokens.</div>
          ) : null}
          {arr(meter.comparison, 'lines').length ? (
            <div style={{ fontSize: 'var(--n-fs-label)', marginTop: 4 }} data-testid="comparison">
              {arr(meter.comparison, 'lines').map((line: string) => <div key={line}>{line}</div>)}
            </div>
          ) : null}
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{meter.note}</div>
        </div>
      ) : null}
    </Card>
  );
}
