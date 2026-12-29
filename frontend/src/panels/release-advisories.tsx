import React, { useState } from 'react';
import { apiPost } from '../api/client';
import { mono, Tag } from '../panel-kit';
import { LABEL } from '../theme/type';

const meta = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

const arr = (value) => (Array.isArray(value) ? value : []);
const rowKey = (row) => [row.id, row.package, row.version, row.surface, row.origin].join('|');

/* H500 — releases on Nerva's list of known supply-chain compromises that this machine has:
   installed in the hub's interpreter, or pinned by an MCP server or an extension. The hub
   logs each at every start until the owner acknowledges it here (or `nerva doctor --ack`);
   the row stays while the release does. A check that could not read something says unknown. */
export function ReleaseAdvisories({ value, reload }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState('');
  if (!value) return null;
  const hits = arr(value.hits);
  const checked = arr(value.checked).length;
  const errors = arr(value.errors).length;
  const clean = value.status === 'ok' && hits.length === 0;
  const acknowledge = async (row) => {
    setBusy(rowKey(row));
    setError('');
    try {
      const result = await apiPost<{ status: string }>('/api/security/advisories/ack', {
        id: row.id, package: row.package, version: row.version, surface: row.surface, origin: row.origin || '',
      }, { admin: true });
      if (result?.status !== 'acknowledged') throw new Error('The acknowledgement was not saved.');
      await reload();
    } catch (err) {
      setError(typeof err?.body?.error === 'string' ? err.body.error
        : err?.message || 'The acknowledgement could not be saved.');
    } finally {
      setBusy(null);
    }
  };
  return <section aria-label="Known-compromised releases" style={{ marginTop: 12 }}>
    <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
      <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>known-compromised releases</span>
      <span style={{ marginLeft: 'auto' }}>
        <Tag c={hits.length ? 'var(--red)' : clean ? 'var(--green)' : 'var(--amber)'}>
          {hits.length ? `${hits.length} found` : clean ? 'none found' : 'unknown'}
        </Tag>
      </span>
    </div>
    <p style={meta}>
      {checked > 0 && `Checked against the ${checked} incident${checked === 1 ? '' : 's'} this version of Nerva knows, without the network. `}
      An MCP command that names no exact version is not judged.{' '}
      Other known vulnerabilities: run <span style={mono}>nerva security audit</span>.
    </p>
    {!clean && (errors > 0 || !hits.length) && <div role="alert" style={{ ...meta, color: 'var(--amber)' }}>
      Part of this machine could not be checked, so a compromised release there would not show here.
      Run <span style={mono}>nerva doctor</span> for the reason.
    </div>}
    {hits.map((row) => <div key={rowKey(row)} data-testid="release-advisory"
      style={{ padding: '8px 0', borderBottom: '1px solid var(--panel-line)' }}>
      <span style={mono}>{row.package}=={row.version}</span>{' '}
      <Tag c="var(--red)">{row.severity || 'unknown'}</Tag>{' '}
      <span style={meta}>{row.surface === 'installed' ? `installed in ${row.where}` : `pinned by ${row.where}`}</span>
      <div style={{ ...meta, marginTop: 4 }}>{row.title} ({row.published})</div>
      <div style={{ ...meta, marginTop: 4 }}>{row.summary}</div>
      <ol style={{ fontSize: 'var(--n-fs-meta)', margin: '4px 0', paddingLeft: 18 }}>
        {arr(row.remediation).map((step, i) => <li key={i}>{step}</li>)}
      </ol>
      {typeof row.url === 'string' && row.url.startsWith('https://')
        && <a href={row.url} target="_blank" rel="noopener noreferrer" style={meta}>incident report ↗</a>}
      <div style={{ ...meta, marginTop: 4 }}>
        {row.acknowledged
          ? 'Acknowledged: no warning at start. It stays listed here until the release is gone.'
          : 'The hub warns about this in its log at every start.'}
      </div>
      {!row.acknowledged && <button className="tool-btn" style={{ marginTop: 4 }} disabled={busy !== null}
        aria-label={`Stop the start-up warning for ${row.package}==${row.version}, ${row.where}`}
        onClick={() => acknowledge(row)}>
        {busy === rowKey(row) ? 'saving…' : 'stop the start-up warning'}
      </button>}
    </div>)}
    {error && <div role="alert" style={{ color: 'var(--red)', marginTop: 6 }}>{error}</div>}
  </section>;
}
