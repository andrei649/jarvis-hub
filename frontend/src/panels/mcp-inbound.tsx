/* Other programs that ask Nerva over MCP (H651, docs/MCP_GUIDE.md).

   - The door (`GET /api/admin/mcp/inbound`): open or shut, whether each program needs a token
     of its own, and which agents are offered. The switches are settings (`PUT
     /api/admin/settings/mcp`); the hub reads them again at once.
   - A new program: name it, say what it may do (H558), and the hub makes a token (`POST
     /api/mcp/token`), shown once inside the settings to type into that program. The list below
     takes tokens back. */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';

export const INBOUND_PATH = '/api/admin/mcp/inbound';
const SETTINGS_PATH = '/api/admin/settings/mcp';
const DAYS = 30;
/** What a token may be for: the scope the hub is asked for, and the words for it. */
const MAY = [
  { scope: 'mcp', words: 'ask the agents' },
  { scope: 'mcp:read', words: 'only read: status, dashboard, memory search, code index' },
  { scope: 'mcp:events', words: 'only hear that a card waits or a conversation went on' },
];

type Bridge = { command: string; args: string[]; token_env: string };
type Inbound = {
  enabled: boolean; token_required: boolean; url: string; chosen: boolean; bridge: Bridge | null;
  agents: { id: string; offered: boolean; local_only: boolean }[]; tools?: string[]; route_tools?: boolean;
};

/** What the owner types into a program: its address with the token, and the command for one that only starts programs. */
export function clientSettings(url: string, bridge: Bridge | null, token: string) {
  const servers = (nerva: object) => JSON.stringify({ mcpServers: { nerva } }, null, 2);
  return {
    http: servers({ type: 'http', url, headers: { Authorization: `Bearer ${token}` } }),
    stdio: bridge && servers({ command: bridge.command, args: bridge.args, env: { [bridge.token_env]: token } }),
  };
}

const codeBlock = { ...mono, whiteSpace: 'pre-wrap' as const, overflowWrap: 'anywhere' as const, userSelect: 'all' as const, margin: '4px 0' };

export function McpInbound({ onToken }: { onToken?: () => void }) {
  const door = useApi(INBOUND_PATH, true, true);
  const now = (door.e ? null : door.d) as Inbound | null;   // a failed re-read shows no old state
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [may, setMay] = useState('mcp');
  const [made, setMade] = useState<{ name: string; token: string } | null>(null);
  const failed = (err: any) => setMsg(`not done · ${refusalReason(err, String(err?.status || 'error'))}`);

  const write = (values: object, done: string) => {
    setBusy(true); setMsg(null);
    apiPut(SETTINGS_PATH, { values }, { admin: true })
      .then((r: any) => setMsg(r?.skipped?.length ? `not done · the hub did not take ${r.skipped.join(', ')}` : done))
      .catch(failed)
      .finally(() => { setBusy(false); door.reload(); });
  };
  const offer = (id: string, on: boolean) => {
    const ids = (now?.agents ?? []).filter((a) => (a.id === id ? on : a.offered)).map((a) => a.id);
    write({ exposed_agents: ids }, on ? `${id} is offered` : `${id} is no longer offered`);
  };
  const makeToken = () => {
    const subject = name.trim();
    setBusy(true); setMsg(null); setMade(null);
    apiPost('/api/mcp/token', { subject, ttl: DAYS * 86400, ...(may === 'mcp' ? {} : { scopes: [may] }) }, { admin: true })
      .then((r: any) => { setMade({ name: subject, token: String(r.token) }); setName(''); onToken?.(); })
      .catch(failed)
      .finally(() => setBusy(false));
  };
  const settings = made && now ? clientSettings(now.url, now.bridge, made.token) : null;

  return (
    <section aria-labelledby="mcp-inbound" style={{ marginTop: 10, fontSize: 'var(--n-fs-meta)' }}>
      <h3 id="mcp-inbound" style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', margin: '0 0 4px' }}>Let other programs ask Nerva</h3>
      <p>An editor or a desktop assistant that speaks MCP can put questions to Nerva&apos;s agents. It cannot change Nerva&apos;s settings, servers or tokens. What an agent answers goes to that program, which may send it to a cloud model.</p>
      {door.e && <div role="status" style={{ color: 'var(--amber)' }}>not loaded · {String(door.e)}</div>}
      {msg && <div role="status" style={{ color: 'var(--ink-2)' }}>{msg}</div>}
      {now && (
        <>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <Tag c={now.enabled ? 'var(--green)' : undefined}>{now.enabled ? 'on' : 'off'}</Tag>
            <button className="tool-btn" disabled={busy}
              onClick={() => write({ server_enabled: !now.enabled }, now.enabled ? 'no other program can ask Nerva now' : 'other programs can ask Nerva now')}>
              {now.enabled ? 'shut other programs out' : 'let other programs in'}
            </button>
          </div>
          <label style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '4px 0' }}>
            <input type="checkbox" checked={now.token_required} disabled={busy}
              onChange={(ev) => write({ oauth_required: ev.target.checked }, ev.target.checked ? 'each program needs its own token' : 'programs need no token of their own')} />
            Each program needs a token of its own
          </label>
          {!now.token_required && <p style={{ color: 'var(--amber)' }}>Any program on this computer can ask while no user token is set for the hub, and one program cannot be shut out alone. On a hub without an owner token it speaks as you.</p>}
          <fieldset disabled={busy} style={{ border: 0, margin: 0, padding: 0 }}>
            <legend>Agents they may ask</legend>
            {now.agents.map((a) => (
              <label key={a.id} style={{ display: 'inline-flex', gap: 4, alignItems: 'center', marginRight: 10 }}>
                <input type="checkbox" checked={a.offered} onChange={(ev) => offer(a.id, ev.target.checked)} />
                {a.id}{a.local_only ? ' (works on this machine only)' : ''}
              </label>
            ))}
          </fieldset>
          {!!now.tools?.length && <details><summary>What they can call ({now.tools.length})</summary>
            <p style={{ ...mono, overflowWrap: 'anywhere' }}>{now.tools.join(', ')}</p></details>}
          <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', margin: '6px 0' }}
            onSubmit={(ev) => { ev.preventDefault(); if (name.trim()) makeToken(); }}>
            <label htmlFor="mcp-client-name">Program</label>
            <input id="mcp-client-name" value={name} maxLength={128} placeholder="my editor" onChange={(ev) => setName(ev.target.value)} style={{ ...inpS, minWidth: 140 }} />
            <label htmlFor="mcp-client-may">may</label>
            <select id="mcp-client-may" value={may} onChange={(ev) => setMay(ev.target.value)} style={{ ...inpS, maxWidth: '100%' }}>
              {MAY.map((m) => <option key={m.scope} value={m.scope}>{m.words}</option>)}
            </select>
            <button className="tool-btn" type="submit" disabled={busy || !name.trim()}>make its token</button>
          </form>
          {may !== 'mcp' && now.route_tools === false && <p style={{ color: 'var(--amber)' }}>Such a token opens nothing until the hub is started with JARVIS_MCP_ROUTE_TOOLS=1.</p>}
          {may !== 'mcp' && !now.token_required && <p style={{ color: 'var(--amber)' }}>The limit counts only while each program needs a token of its own.</p>}
          {made && settings && (
            <div role="group" aria-label={`settings for ${made.name}`} style={{ padding: 8, border: '1px solid var(--amber)', borderRadius: 4 }}>
              <p style={{ margin: 0 }}>The token of <bdi>{made.name}</bdi> is shown this once and lasts {DAYS} days. Type this into a program that takes an address:</p>
              <pre style={codeBlock}>{settings.http}</pre>
              {settings.stdio && <><p style={{ margin: 0 }}>Or this into one on the hub&apos;s own computer that starts a command, such as Claude Desktop:</p>
                <pre style={codeBlock}>{settings.stdio}</pre></>}
              {!now.enabled && <p>Nobody gets in until you let other programs in.</p>}
              <button className="tool-btn" type="button" onClick={() => setMade(null)}>I have copied it</button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
