/* Local model servers and your own endpoints, on the Integrations page (H208).

   Where LM Studio and Ollama listen is saved here (`PUT …/integrations/local`) and used at
   once; the hub accepts this machine and the local network only. A server that asks for a key
   gets it here too (H382): the hub sends it to that address only and never shows it again. Any other
   OpenAI-compatible server is a named endpoint with its own key and consent, managed by the
   panel below it (the same one as Admin, Custom Endpoints). */
import React, { useEffect, useState } from 'react';
import { apiPut } from '../api/client';
import { Card, Tag, inpS, mono, note } from '../panel-kit';
import { CustomEndpointsPanel } from './custom-endpoints';
import { sentence } from './model-in-use';

export type LocalServer = { key: 'lm_studio_url' | 'ollama_url'; name: string; url: string; default: string; variable: string;
  source: 'env' | 'managed' | 'setting'; answers: boolean; pending?: boolean; asked?: string;
  access?: { name: string; set: boolean; source: 'env' | 'managed' | 'external' | 'hub' | null; hint: string | null; sent: boolean; why_not: string };
  asks_for_key?: boolean };

const small = { fontSize: 'var(--n-fs-meta)' } as const;

function ServerRow({ server, onChanged }: { server: LocalServer; onChanged: () => void }) {
  const [value, setValue] = useState(server.url);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const [secret, setSecret] = useState('');
  useEffect(() => { setValue(server.url); }, [server.url]);
  const access = server.access;
  const saveKey = (value: string) => {
    setBusy(true); setMsg('');
    const field = server.key === 'lm_studio_url' ? 'lm_studio_key' : 'ollama_key';
    apiPut<any>('/api/admin/integrations/local', { [field]: value }, { admin: true })
      .then((r) => {
        const now = (r?.local || []).find((s: LocalServer) => s.key === server.key);
        setSecret('');
        setMsg(!value ? 'key removed' : r?.applied !== 'now' ? 'key saved · used after the next start'
          : now?.asks_for_key ? `key saved · ${server.name} does not accept it`
            : now?.answers ? `key saved · ${server.name} answers with it` : `key saved · nothing answers there yet. Start ${server.name}, then save again.`);
        onChanged();
      })
      .catch((err: any) => setMsg(`key not saved · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  const save = (address: string) => {
    setBusy(true); setMsg('');
    apiPut<any>('/api/admin/integrations/local', { [server.key]: address }, { admin: true })
      .then((r) => {
        const now = (r?.local || []).find((s: LocalServer) => s.key === server.key);
        setMsg(r?.applied !== 'now' ? 'saved · used after the next start'
          : now?.answers ? `saved · ${server.name} answers there`
            : `saved · nothing answers there yet. Start ${server.name}, then save again.`);
        onChanged();
      })
      .catch((err: any) => setMsg(`not saved · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  const id = `local-${server.key}`;
  return (
    <li aria-label={server.name} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
      <form onSubmit={(ev) => { ev.preventDefault(); save(value); }} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', ...small }}>
        <label htmlFor={id}>{server.name} address</label>
        {server.source === 'setting'
          ? <>
              <input id={id} value={value} spellCheck={false} onChange={(ev) => setValue(ev.target.value)} style={{ ...inpS, minWidth: 200 }} />
              <button className="tool-btn" type="submit" disabled={busy}>save address</button>
              {server.url !== server.default && <button className="tool-btn" type="button" disabled={busy} onClick={() => save('')}>back to {server.default}</button>}
            </>
          : <><span id={id} style={mono}>{server.url}</span>
              <span>{server.source === 'env' ? <>set by <span style={mono}>{server.variable}</span> on the hub, edit it there</> : 'managed by your administrator'}</span></>}
        <Tag c={server.answers ? 'var(--green)' : server.pending ? 'var(--amber)' : 'var(--ink-2)'}>{server.answers ? 'answers' : server.pending ? 'saved, not in use yet' : server.asks_for_key ? (access?.sent ? 'does not accept the key' : 'asks for a key') : 'not answering'}</Tag>
      </form>
      {access && <form onSubmit={(ev) => { ev.preventDefault(); if (secret.trim()) saveKey(secret); }}
        style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 4, ...small }}>
        {access.set && access.source !== 'hub'
          ? <span>{server.name} key: {access.source === 'managed' ? 'managed by your administrator' : access.source === 'external' ? 'from your password manager'
              : <>set by <span style={mono}>{access.name}</span> on the hub, edit it there</>}</span>
          : <>
              <label htmlFor={`${id}-key`}>{server.name} key</label>
              <input id={`${id}-key`} type="password" autoComplete="off" value={secret} onChange={(ev) => setSecret(ev.target.value)}
                placeholder={access.set ? access.hint || 'saved' : 'only if it asks for one'} style={{ ...inpS, minWidth: 200 }} />
              <button className="tool-btn" type="submit" disabled={busy || !secret.trim()}>save key</button>
              {access.set && <button className="tool-btn" type="button" disabled={busy} onClick={() => saveKey('')}>remove key</button>}
            </>}
      </form>}
      {access?.set && !access.sent && <div style={{ ...small, marginTop: 4, color: 'var(--amber)' }}>The key is not sent: {access.why_not}.</div>}
      {server.pending && <div style={{ ...small, marginTop: 4 }}>
        The running hub still asks <span style={mono}>{server.asked}</span>. {server.source === 'env' ? 'It uses this one after a restart.' : `It uses this one within half a minute${server.source === 'setting' ? '; press save address to use it now' : ''}.`}
      </div>}
      {msg && <div role="status" style={{ ...small, marginTop: 4 }}>{msg}</div>}
    </li>
  );
}

export function LocalEndpoints({ servers, onChanged }: { servers: LocalServer[]; onChanged: () => void }) {
  const [own, setOwn] = useState(false);
  return <>
    <Card title="LOCAL AND YOUR OWN ENDPOINTS">
      <div style={{ ...note, color: 'var(--ink-2)', marginBottom: 6 }}>
        A server on this machine keeps chats here. An address on your network sends them to that machine.
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="local model servers">
        {servers.map((s) => <ServerRow key={s.key} server={s} onChanged={onChanged} />)}
      </ul>
      <div style={{ ...small, marginTop: 6 }}>
        Any other server that speaks the OpenAI protocol, with or without a key, is your own endpoint.{' '}
        <button className="tool-btn" aria-expanded={own} onClick={() => setOwn(!own)}>{own ? 'hide your own endpoints' : 'show your own endpoints'}</button>
      </div>
    </Card>
    {own && <CustomEndpointsPanel onChanged={onChanged} />}
  </>;
}
