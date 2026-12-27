/* H353 — what Nerva wrote for itself and wants to install: the owner reads it here and answers.

   The approval is only offered under the source and tests as they would be installed, and it
   quotes the package that was read: if it is another one by then, the hub refuses. The same
   request is in the Decision Inbox; whichever is answered first stands. The goal it was
   written for is not in any answer of the hub, so it is not here either. */
import React, { useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { showDateTime } from '../clock';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Row, Tag, arr, mono, note as noteS, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';
import { CODE_BOX } from './skill-files';

export const PROPOSALS_PATH = '/api/acquisition/proposals';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

const STATUS: Record<string, string> = {
  pending: 'waiting for you',
  approved: 'approved · installs when the hub next runs its tasks',
  installing: 'installing',
  interrupted: 'approved, but the install was interrupted · answer it again',
  installed: 'installed',
  rejected: 'rejected',
  failed: 'not installed',
};
const WHY: Record<string, string> = {
  managed_signing_key_required: 'this hub has no signing key yet: create it below, then approve again',
  signing_store_unavailable: 'this hub cannot use its signing key',
  proposal_changed: 'the package is not the one you read; open it again',
  installed_package_moved: 'another version was installed meanwhile; read this one again before you approve it',
  install_in_progress: 'it was already approved and is being installed',
  decision_conflict: 'it was answered somewhere else at the same moment',
  package_unavailable: 'its package is no longer in quarantine; drive its gap again',
  promotion_refused: 'the package failed a check before it was installed; drive its gap again',
  install_failed: 'the install failed and was taken back; drive its gap again',
  promotion_runtime_unavailable: 'set JARVIS_ACQUISITION_SANDBOX_IMAGE to a pinned image first',
};

/** Text written by a model, with every character a screen would hide or reorder spelled out. */
export const visibleText = (text: unknown): string =>
  String(text ?? '').replace(/[^\P{C}\n\t]|[\u2028\u2029]/gu, (ch) => `\\u{${ch.codePointAt(0)!.toString(16)}}`);

const refusal = (error: any): string => {
  const reason = error?.body?.reason || error?.message || 'the hub did not answer';
  if (reason === 'signing_store_unavailable' && error?.body?.needs?.[0]) return String(error.body.needs[0]);
  if (typeof error?.body?.detail === 'string' && error.body.detail) return error.body.detail;
  return WHY[reason] || String(reason);
};

function Proposal({ row, open, onOpen, onAnswer }: {
  row: any; open: any; onOpen: (id: string | null) => void;
  onAnswer: (row: any, approve: boolean) => Promise<boolean>;
}) {
  const shown = open?.proposal_id === row.proposal_id ? open : null;
  const why = row.card?.reason;
  return (
    <div data-testid="acquisition-proposal" style={{ marginBottom: 6 }}>
      <Row>
        <span style={{ ...mono, color: 'var(--accent-light)' }}>{row.name}</span>
        <span style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginLeft: 'auto', alignItems: 'center' }}>
          <Tag>{row.version}</Tag>
          {row.request && <Tag>asked by {row.request.agent_id}</Tag>}
          <Tag c={row.can_decide ? 'var(--amber)' : undefined}>{STATUS[row.status] || row.status}</Tag>
          <button className="tool-btn" type="button" aria-expanded={!!shown}
            aria-label={`${shown ? 'Close' : 'Read'} ${row.name}`}
            onClick={() => onOpen(shown ? null : row.proposal_id)}>{shown ? 'close' : 'read'}</button>
        </span>
      </Row>
      {row.can_decide && why && <div style={{ ...META, color: 'var(--amber)' }}>last answer: {WHY[why] || why}</div>}
      {shown && (
        <section aria-label={`source of ${row.name}`} style={{ padding: '4px 0 6px 10px', borderLeft: '2px solid var(--panel-line)' }}>
          <div style={META}>
            {showDateTime(Number(row.created_at) * 1000)} · written by the local model · passed its tests, its
            contract and a mutation of it in the sandbox
            {shown.scan ? ` · package scan: ${shown.scan.verdict}` : ''}
            {row.replaces ? ` · replaces the installed ${row.replaces}` : ''}
          </div>
          <pre tabIndex={0} aria-label={`main.py of ${row.name}`} style={CODE_BOX}>{visibleText(shown.source)}</pre>
          <details style={{ marginTop: 6 }}>
            <summary style={{ cursor: 'pointer', fontSize: 'var(--n-fs-meta)' }}>its tests</summary>
            <pre tabIndex={0} aria-label={`tests of ${row.name}`} style={CODE_BOX}>{visibleText(shown.tests)}</pre>
          </details>
          <div style={{ ...META, overflowWrap: 'anywhere' }}>package {shown.package_hash}</div>
          {row.can_decide && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 6 }}>
              <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label="approve and install" ariaLabel={`Approve ${row.name}`}
                phrase={row.name} armedLabel="install it signed" enterConfirms={false} repeatConfirms={false}
                onConfirm={() => onAnswer(shown, true)} />
              <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="reject" ariaLabel={`Reject ${row.name}`}
                repeatConfirms={false} onConfirm={() => onAnswer(shown, false)} />
            </div>
          )}
        </section>
      )}
    </div>
  );
}

export function AcquisitionProposals({ onChanged }: { onChanged?: () => void }) {
  const list = useApi(PROPOSALS_PATH, true, true);
  const [open, setOpen] = useState<any>(null);
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const data: any = list.d || {};
  const rows = arr(data, 'proposals');
  const waiting = rows.filter((row) => row.can_decide || row.status === 'approved' || row.status === 'installing');
  const past = rows.filter((row) => !waiting.includes(row)).slice(0, 10);

  const refresh = () => { list.reload(); onChanged?.(); };
  const read = (id: string | null) => {
    setSaid(null);
    if (!id) { setOpen(null); return; }
    apiGet(`/api/acquisition/proposals/${encodeURIComponent(id)}`, { admin: true })
      .then((view: any) => setOpen(view))
      .catch((error) => { setSaid({ ok: false, text: `could not be read · ${refusal(error)}` }); refresh(); });
  };
  const answer = (view: any, approve: boolean) =>
    apiPost(`/api/acquisition/proposals/${encodeURIComponent(view.proposal_id)}/decision`,
      { approve, package_hash: view.package_hash }, { admin: true })
      .then((result: any) => {
        setSaid({ ok: true, text: `${view.name} · ${STATUS[result.status] || result.status}` });
        setOpen(null);
        refresh();
        return true;
      })
      .catch((error) => { setSaid({ ok: false, text: `not done · ${refusal(error)}` }); refresh(); return false; });
  const createKey = () => apiPost('/api/acquisition/signing-key', {}, { admin: true })
    .then(() => { setSaid({ ok: true, text: 'signing key ready' }); refresh(); return true; })
    .catch((error) => { setSaid({ ok: false, text: `no key was created · ${refusal(error)}` }); return false; });

  const line = (row: any) => <Proposal key={row.proposal_id} row={row} open={open} onOpen={read} onAnswer={answer} />;
  return (
    <section aria-label="generated capabilities to approve" style={{ margin: '4px 0 10px' }}>
      <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '4px 0' }}>GENERATED · WAITING FOR YOUR APPROVAL</div>
      {list.e
        ? <div role="alert" style={{ ...META, color: 'var(--red)' }}>offline · {list.e}</div>
        : data.reason
          ? <div style={META}>{WHY[data.reason] || data.reason}</div>
          : list.d && waiting.length === 0 && <div style={META}>nothing is waiting</div>}
      {waiting.map(line)}
      {data.signing_key_lost && <div role="alert" style={{ ...META, color: 'var(--red)', overflowWrap: 'anywhere' }}>{String(data.signing_key_lost)}</div>}
      {data.signing_key === false && !data.signing_key_lost && (
        <div style={{ ...META, display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <span>Installed packages are signed with a key kept on this machine. This hub has none yet.</span>
          <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="create signing key" onConfirm={createKey} repeatConfirms={false} />
        </div>
      )}
      {past.length > 0 && (
        <details style={{ marginTop: 6 }}>
          <summary style={{ cursor: 'pointer', fontSize: 'var(--n-fs-meta)' }}>answered before · {past.length}</summary>
          {past.map(line)}
        </details>
      )}
      {said && <div role="status" style={{ ...noteS, color: said.ok ? 'var(--green)' : 'var(--red)', marginTop: 6 }}>{said.text}</div>}
    </section>
  );
}
