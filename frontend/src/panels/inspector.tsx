/* H227 — "what can it do right now": the Inspector panel.

   One read of the admin-only GET /api/admin/inspector — the payload `nerva inspect`
   renders — for an agent as a chosen principal sees it: the owner or a guest on the HUD,
   the owner or a stranger on an external channel, the owner in a group, or no human (a job). The status line
   says what serves the agent; the sections below it fold open: the tools its profile
   offers (gated and untrusted-output marked, the withheld ones counted), the skills its
   prompt names, the MCP servers with their liveness, and a fixed empty-turn prompt
   preview, secrets masked by the hub and capped at 64 KB. With a conversation named, every part is
   what its next message would find. Read-only. */
import React, { useMemo, useState } from 'react';
import { Card, Row, State, Tag, inpS, mono, note, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';

export const INSPECTOR_VIEWS = ['owner', 'guest', 'inbound-owner', 'group-owner', 'inbound', 'internal'];
export const VIEW_LABELS: Record<string, string> = {
  owner: 'owner · HUD',
  guest: 'guest · HUD',
  'inbound-owner': 'owner · channel',
  'group-owner': 'owner · group',
  inbound: 'stranger · channel',
  internal: 'no human',
};

/** Without a view, the hub looks at the conversation through the door it belongs to. */
export function inspectorPath(agent: string, view: string, session = ''): string {
  const q = new URLSearchParams({ agent: agent.trim() || 'jarvis' });
  if (view) q.set('view', view);
  if (session.trim()) q.set('session', session.trim());
  return `/api/admin/inspector?${q.toString()}`;
}

/** The status line: what serves the agent right now. */
export function statusLine(s: any): string {
  if (!s) return '';
  const parts = [`backend ${s.backend || 'none'}`, `model ${s.model || '?'}`,
    `${s.model_state || 'unknown'}${s.loaded_model ? ` (${s.loaded_model}${s.loaded_on && s.loaded_on !== s.backend ? ` on ${s.loaded_on}` : ''})` : ''}`,
    `context budget ${s.context_tokens ? s.context_tokens : '75% of the model window'}`,
    `tool loop ${s.tool_loop ? 'on' : 'off'}`];
  // H076: what a choice in chat or for this channel makes the next message run with.
  if (s.runtime?.problem) parts.push('the chosen model cannot answer');
  else if (s.runtime?.chosen) parts.push(`chosen ${s.runtime.chosen} (${s.runtime.source}) via ${s.runtime.route}`);
  if (s.safe_mode) parts.push('SAFE MODE');
  return parts.join(' · ');
}

/** How full the conversation's context is, from the meter `/context` shows. */
export function contextLine(c: any): string {
  if (!c) return '';
  if (c.error) return `context could not be measured: ${c.error}`;
  return `context about ${c.used} of ${c.window} tokens (${c.percent}%) · ${c.turns || 0} messages kept, about ${c.history_tokens || 0} tokens of them`;
}

const REFUSED: Record<string, string> = {
  session_not_found: 'no saved conversation has that id or title',
  ambiguous_selector: 'more than one conversation matches; give more of its id',
  session_unavailable: 'no message can go on in it now; if an editor opened it, open it there first',
};

function Section({ title, sub, children }: { title: string; sub?: string; children?: any }) {
  return (
    <details style={{ marginTop: 6 }}>
      <summary style={{ cursor: 'pointer', ...LABEL, fontSize: 'var(--n-fs-meta)' }}>{title}{sub ? <span style={{ color: 'var(--ink-2)', textTransform: 'none' }}> · {sub}</span> : null}</summary>
      <div style={{ paddingLeft: 8 }}>{children}</div>
    </details>
  );
}

const pre = { ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap' as const, wordBreak: 'break-word' as const, margin: '4px 0', maxHeight: 360, overflow: 'auto' };

function promptResolution(prompt: any): string {
  if (prompt.resolved === true) {
    if (typeof prompt.model === 'string' && prompt.model && typeof prompt.route === 'string' && prompt.route) {
      return `resolved empty-turn preview · model ${prompt.model} · route ${prompt.route}`;
    }
    return 'unresolved · route details incomplete';
  }
  if (prompt.resolved === false) {
    return `unresolved · base system prompt only · ${prompt.route_error === 'unavailable' ? 'route unavailable' : 'route not resolved'}`;
  }
  return 'legacy preview · route resolution not reported';
}

export function InspectorPanel() {
  const [agent, setAgent] = useState('jarvis');
  const [draft, setDraft] = useState('jarvis');
  const [view, setView] = useState('owner');
  const [session, setSession] = useState('');
  const [sessionDraft, setSessionDraft] = useState('');
  const [picked, setPicked] = useState(false);        // a view was chosen by hand
  const path = useMemo(() => inspectorPath(agent, session && !picked ? '' : view, session), [agent, view, session, picked]);
  const { d, e, status, refusal, loading, reload } = useApi(path, true, true);
  const p = e ? null : d;
  const tools = p?.tools; const skills = p?.skills; const mcp = p?.mcp; const prompt = p?.system_prompt;
  const noSession = session && !p ? REFUSED[String((refusal as any)?.error || '')] || (status === 409 || status === 400 || status === 422 ? 'it cannot be looked at' : '') : '';
  const missing = status === 404 && !noSession;
  const shownView = p?.view || view;
  return (
    <Card title="INSPECTOR" sub={p ? `${p.agent} · ${p.posture}` : undefined} onReload={reload}>
      <form onSubmit={(ev) => { ev.preventDefault(); setAgent(draft); setSession(sessionDraft.trim()); }} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <input aria-label="Agent" value={draft} onChange={(ev) => setDraft(ev.target.value)} style={{ ...inpS, width: 110 }} />
        <input aria-label="Conversation" placeholder="title, id or latest" value={sessionDraft} onChange={(ev) => setSessionDraft(ev.target.value)} style={{ ...inpS, width: 190 }} />
        <button type="submit" className="tool-btn" style={{ padding: '2px 6px' }}>look</button>
        <div role="group" aria-label="As" style={{ display: 'flex', gap: 2 }}>
          {INSPECTOR_VIEWS.map((v) => (
            <button key={v} type="button" className={'tool-btn' + (v === shownView ? ' on' : '')} aria-pressed={v === shownView} onClick={() => { setView(v); setPicked(true); }}
              style={{ padding: '2px 6px' }}>{VIEW_LABELS[v]}</button>
          ))}
        </div>
      </form>
      {p?.session ? <div style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>what the next message of this conversation would find: {p.session.title || p.session.id}{shownView.includes('@') ? ` · ${shownView}` : ''}</div> : null}
      {noSession ? <div style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-label)' }}>{noSession}</div> : missing ? <div style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-label)' }}>no agent named {agent}</div>
        : <State e={e} loading={loading && !p} n={p ? 1 : undefined} />}
      {p?.status ? <div style={{ ...note, fontSize: 'var(--n-fs-meta)', margin: '6px 0' }}>{statusLine(p.status)}</div> : null}
      {p?.status?.context ? <div style={{ ...note, fontSize: 'var(--n-fs-meta)', margin: '6px 0' }}>{contextLine(p.status.context)}</div> : null}
      {tools ? (
        <Section title="Tools" sub={`${(tools.offered || []).length} offered of ${tools.registry || 0}${tools.offer_tokens ? `, about ${tools.offer_tokens} tokens` : ''}`}>
          {!tools.wired ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>the tool runtime is not wired</div>
            : tools.error ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>the offer could not be resolved, so nothing is offered</div>
            : !tools.loop_enabled ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>the tool loop is off: none of these reach the model until llm.tool_loop_enabled is on</div>
            : null}
          {tools.plan_mode ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>plan mode is on here: the marked tools are refused until it is left</div> : null}
          {(tools.offered || []).map((t: any) => (
            <Row key={t.name}>
              <span style={{ ...mono, minWidth: 130 }}>{t.name}</span>
              {t.gated ? <Tag c="var(--amber)">gated</Tag> : null}
              {t.untrusted_output ? <Tag c="var(--red)">untrusted output</Tag> : null}
              {t.refused ? <Tag c="var(--amber)">refused in plan mode</Tag> : null}
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{t.description}{t.tokens ? ` (${t.tokens} tokens)` : ''}</span>
            </Row>
          ))}
          {(tools.withheld || []).length ? (
            <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>withheld ({tools.withheld.length}): {tools.withheld.join(', ')}</div>
          ) : null}
        </Section>
      ) : null}
      {skills ? (
        <Section title="Skills" sub={skills.in_prompt ? `${skills.count} in the prompt` : 'none in the prompt (llm.skills_in_prompt is off)'}>
          {(skills.groups || []).map((g: any) => (
            <div key={g.category}>
              <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>{g.category}{g.names_only ? ' · names only' : ''}</div>
              {(g.skills || []).map((r: any) => (
                <Row key={r.skill}><span style={{ ...mono, minWidth: 130 }}>{r.skill}</span><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{r.text === r.skill ? '' : String(r.text || '').slice(String(r.skill || '').length).replace(/^:?\s*/, '')}</span></Row>
              ))}
            </div>
          ))}
          {(skills.groups || []).length ? null : (skills.rows || []).map((r: any) => (
            <Row key={`${r.skill}:${r.command}`}><span style={{ ...mono, minWidth: 130 }}>{r.command}</span><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{r.description}</span></Row>
          ))}
          {(skills.loaded || []).length ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>read in full by this conversation: {skills.loaded.join(', ')}</div> : null}
        </Section>
      ) : null}
      {mcp ? (
        <Section title="MCP servers" sub={`${(mcp.servers || []).length} · ${mcp.connected || 0} connected`}>
          {(mcp.servers || []).map((s: any) => (
            <Row key={s.name}>
              <span style={{ ...mono, minWidth: 100 }}>{s.name}</span>
              <Tag>{s.transport}</Tag><Tag>{s.trust}</Tag>
              <Tag c={s.connected ? 'var(--green)' : 'var(--amber)'}>{s.connected ? 'connected' : 'down'}</Tag>
              {s.one_conversation ? <Tag>only this conversation</Tag> : null}
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{s.tools} tools{typeof s.offered === 'number' ? `, ${s.offered} offered` : ''}{(s.tool_names || []).length ? `: ${s.tool_names.join(', ')}` : ''}</span>
            </Row>
          ))}
        </Section>
      ) : null}
      {prompt ? (
        <Section title="System prompt" sub={prompt.withheld ? 'withheld' : `about ${prompt.tokens} tokens before any history · ${prompt.bytes} bytes${prompt.truncated ? `, shown to ${prompt.cap}` : ''}`}>
          {prompt.withheld ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>withheld: the secret redactor could not be loaded</div> : (
            <>
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{promptResolution(prompt)}</div>
              {prompt.resolved == null ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>model-specific prompt additions unverified</div> : null}
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>Fixed empty-turn preview (an empty user message); active history, user input and tool schemas omitted; cached runtime facts may differ.</div>
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>system</div>
              <pre aria-label="System part" style={pre}>{prompt.system}</pre>
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>turn (an empty user message)</div>
              <pre aria-label="Turn part" style={pre}>{prompt.turn}</pre>
            </>
          )}
        </Section>
      ) : null}
    </Card>
  );
}
