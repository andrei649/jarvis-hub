/* Local model servers and your own endpoints, on the Integrations page (H208).

   Where LM Studio and Ollama listen is saved here (`PUT …/integrations/local`) and used at
   once; the hub accepts this machine and the local network only. Any other
   OpenAI-compatible server is a named endpoint with its own key and consent, managed by the
   panel below it (the same one as Admin, Custom Endpoints). */
import React, { useEffect, useState } from 'react';
import { apiPut } from '../api/client';
import { Card, Tag, inpS, mono, note } from '../panel-kit';
import { CustomEndpointsPanel } from './custom-endpoints';
import { sentence } from './model-in-use';

export type LocalServer = { key: 'lm_studio_url' | 'ollama_url'; name: string; url: string; default: string; variable: string;
  source: 'env' | 'managed' | 'setting'; answers: boolean; pending?: boolean; asked?: string };

const small = { fontSize: 'var(--n-fs-meta)' } as const;

function ServerRow({ server, onChanged }: { server: LocalServer; onChanged: () => void }) {
  const [value, setValue] = useState(server.url);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  useEffect(() => { setValue(server.url); }, [server.url]);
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
        <Tag c={server.answers ? 'var(--green)' : server.pending ? 'var(--amber)' : 'var(--ink-2)'}>{server.answers ? 'answers' : server.pending ? 'saved, not in use yet' : 'not answering'}</Tag>
      </form>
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
