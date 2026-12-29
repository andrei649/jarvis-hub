import React, { useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
import { defineStrings, pick } from '../frame/strings';
import { Card } from '../panel-kit';
import { LABEL } from '../theme/type';
import { AttachedBrowsers, type AttachedBrowser } from './attached-browsers';

type BrokerSession = {
  session_id: string;
  principal_id: string;
  label: string;
  capabilities: string[];
  allow_private_urls: boolean;
  transport: string;
  live: boolean;
  expires_at: number;
  current_url?: string;
  takeover_active?: boolean;
  takeover_owner?: string | null;
  takeover_started_at?: number | null;
  takeover_expires_at?: number | null;
  handback_note?: string;
  detached?: boolean;
  runs_plans?: boolean;
  plan?: AttachedBrowser['plan'];
};

type BrokerArtifact = {
  artifact_id: string;
  session_id: string;
  filename: string;
  mime_type: string;
  uploaded: boolean;
  size_bytes: number;
  sha256: string;
};

type BrokerCommand = {
  command_id: string;
  session_id: string;
  action: string;
  status: string;
};

type BrokerSnapshot = {
  principal_id: string;
  sessions: BrokerSession[];
  artifacts: BrokerArtifact[];
  recent_commands: BrokerCommand[];
};

const BROKER_STRINGS = defineStrings({
  en: {
    cardTitle: 'BROWSER BROKER · remote sessions & one-shot artifacts',
    controllerLabel: 'Controller label',
    registerBtn: 'Register controller',
    detachBtn: 'detach',
    stepActionAria: 'Browser step action',
    targetUrlAria: 'Target URL',
    dispatchBtn: 'dispatch step',
    artifactNameAria: 'Artifact filename',
    artifactMimeAria: 'Artifact MIME type',
    mintUploadBtn: 'mint upload ticket',
    mintDownloadBtn: 'mint download ticket',
    takeoverBanner: 'Human takeover active — agent dispatches are fenced (HTTP 409).',
    takeoverRegion: 'Human takeover lease',
    takeoverBtn: 'Take over browser',
    handbackNoteLabel: 'Handback note (optional)',
    handbackNotePlaceholder: 'Completed 2FA challenge; ready for Nerva…',
    handbackBtn: 'Hand back to Nerva',
    vaultRegion: 'Password-blind vault fill',
    vaultKeyLabel: 'Vault secret key',
    vaultOriginLabel: 'Expected HTTPS origin',
    vaultSelectorLabel: 'CSS selector',
    vaultFillBtn: 'Fill from vault',
    vaultFilledMsg: 'Password-blind vault fill dispatched (0 secret bytes exposed).',
    recentCommands: 'RECENT COMMANDS',
    artifactsHeading: 'ARTIFACTS',
    inspectBtn: 'inspect',
  },
  ro: {
    cardTitle: 'BROKER BROWSER · sesiuni la distanță și artefacte cu o singură utilizare',
    controllerLabel: 'Etichetă controler',
    registerBtn: 'Înregistrează controler',
    detachBtn: 'detașează',
    stepActionAria: 'Acțiune pas browser',
    targetUrlAria: 'URL țintă',
    dispatchBtn: 'trimite pasul',
    artifactNameAria: 'Nume fișier artefact',
    artifactMimeAria: 'Tip MIME artefact',
    mintUploadBtn: 'emite tichet încărcare',
    mintDownloadBtn: 'emite tichet descărcare',
    takeoverBanner: 'Preluare umană activă — comenzile agentului sunt blocate (HTTP 409).',
    takeoverRegion: 'Leasing preluare umană',
    takeoverBtn: 'Preia browserul',
    handbackNoteLabel: 'Notă predare (opțional)',
    handbackNotePlaceholder: 'Autentificarea 2FA a fost finalizată; gata pentru Nerva…',
    handbackBtn: 'Redă controlul către Nerva',
    vaultRegion: 'Completare oarbă din seif',
    vaultKeyLabel: 'Cheie secret din seif',
    vaultOriginLabel: 'Origine HTTPS așteptată',
    vaultSelectorLabel: 'Selector CSS',
    vaultFillBtn: 'Completează din seif',
    vaultFilledMsg: 'Completarea oarbă din seif a fost trimisă (0 octeți secreți expuși).',
    recentCommands: 'COMENZI RECENTE',
    artifactsHeading: 'ARTEFACTE',
    inspectBtn: 'inspectează',
  },
});

function currentLang(): 'en' | 'ro' {
  if (typeof document !== 'undefined' && document.documentElement.lang?.toLowerCase().startsWith('ro')) {
    return 'ro';
  }
  return 'en';
}

export function BrowserBrokerPanel() {
  const s = pick(BROKER_STRINGS, currentLang());
  const [snap, setSnap] = useState<BrokerSnapshot | null>(null);
  const [label, setLabel] = useState('remote-chromium');
  const [selectedSession, setSelectedSession] = useState('');
  const [stepAction, setStepAction] = useState('navigate');
  const [stepUrl, setStepUrl] = useState('https://example.com');
  const [artifactName, setArtifactName] = useState('screenshot.png');
  const [artifactMime, setArtifactMime] = useState('image/png');
  const [handbackNote, setHandbackNote] = useState('');
  const [vaultKey, setVaultKey] = useState('');
  const [vaultOrigin, setVaultOrigin] = useState('https://example.com');
  const [vaultSelector, setVaultSelector] = useState('input[type="password"]');
  const [issuedSecret, setIssuedSecret] = useState('');
  const [commandDetail, setCommandDetail] = useState('');
  const [statusNote, setStatusNote] = useState('');

  const refresh = () => {
    apiGet('/api/browser/broker')
      .then((res: any) => {
        setSnap(res);
        const first = (res?.sessions || []).find((item: BrokerSession) => !item.runs_plans);
        if (!selectedSession && first) setSelectedSession(first.session_id);
      })
      .catch(() => setSnap(null));
  };

  useEffect(() => {
    refresh();
  }, []);

  const everything = snap?.sessions || [];
  const attached = everything.filter((item) => item.runs_plans && !item.detached);
  // An attached browser takes its steps from approved plans; the tools below are for the others.
  const sessions = everything.filter((item) => !item.runs_plans);
  const watching = attached.length > 0;
  useEffect(() => {
    if (!watching) return undefined;
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, [watching]);

  const artifacts = snap?.artifacts || [];
  const commands = snap?.recent_commands || [];
  const activeSession = sessions.find((item) => item.session_id === selectedSession) || null;

  const registerSession = async () => {
    try {
      const res: any = await apiPost(
        '/api/browser/broker/sessions',
        { label: label.trim() || 'remote-browser' },
        { admin: true },
      );
      setIssuedSecret(`controller_token=${res.controller_token}`);
      setSelectedSession(res.session?.session_id || '');
      setStatusNote(`registered ${res.session?.session_id}`);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'registration refused'));
    }
  };

  const detachSession = async (sid: string) => {
    try {
      await apiDelete(`/api/browser/broker/sessions/${encodeURIComponent(sid)}`, { admin: true });
      setStatusNote(`detached ${sid}`);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'detach failed'));
    }
  };

  const dispatchStep = async () => {
    if (!selectedSession) return;
    const step: Record<string, unknown> = { action: stepAction };
    if (stepUrl.trim()) step.url = stepUrl.trim();
    try {
      const res: any = await apiPost(
        `/api/browser/broker/sessions/${encodeURIComponent(selectedSession)}/steps`,
        { step },
        { admin: true },
      );
      setStatusNote(`dispatched ${res.command_id} (${res.status})`);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'step refused'));
    }
  };

  const takeOverBrowser = async () => {
    if (!selectedSession) return;
    try {
      await apiPost(
        `/api/browser/broker/sessions/${encodeURIComponent(selectedSession)}/takeover`,
        { ttl_s: 600 },
        { admin: true },
      );
      setStatusNote(s.takeoverBanner);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'takeover refused'));
    }
  };

  const handBackBrowser = async () => {
    if (!selectedSession) return;
    try {
      await apiPost(
        `/api/browser/broker/sessions/${encodeURIComponent(selectedSession)}/handback`,
        { note: handbackNote.trim() },
        { admin: true },
      );
      setHandbackNote('');
      setStatusNote('handback_completed');
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'handback refused'));
    }
  };

  const submitVaultFill = async () => {
    if (!selectedSession || !vaultKey.trim() || !vaultOrigin.trim() || !vaultSelector.trim()) return;
    try {
      await apiPost(
        `/api/browser/broker/sessions/${encodeURIComponent(selectedSession)}/vault-fill`,
        {
          vault_key: vaultKey.trim(),
          expected_origin: vaultOrigin.trim(),
          selector: vaultSelector.trim(),
        },
        { admin: true },
      );
      setStatusNote(s.vaultFilledMsg);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'vault fill refused'));
    }
  };

  const inspectCommand = async (cmdId: string) => {
    try {
      const res: any = await apiGet(`/api/browser/broker/commands/${encodeURIComponent(cmdId)}`);
      setCommandDetail(JSON.stringify(res, null, 2));
    } catch (err: any) {
      setStatusNote(String(err?.message || 'command read failed'));
    }
  };

  const mintUploadTicket = async () => {
    if (!selectedSession) return;
    try {
      const res: any = await apiPost(
        `/api/browser/broker/sessions/${encodeURIComponent(selectedSession)}/artifacts/upload-ticket`,
        { filename: artifactName.trim() || 'screenshot.png', mime_type: artifactMime },
        { admin: true },
      );
      setIssuedSecret(`upload_ticket=${res.upload_ticket} (${res.artifact_id})`);
      setStatusNote(`minted one-shot upload ticket for ${res.artifact_id}`);
      refresh();
    } catch (err: any) {
      setStatusNote(String(err?.message || 'upload ticket failed'));
    }
  };

  const mintDownloadTicket = async (artifactId: string) => {
    try {
      const res: any = await apiPost(
        `/api/browser/broker/artifacts/${encodeURIComponent(artifactId)}/download-ticket`,
        { ttl_s: 300 },
      );
      setIssuedSecret(`download_ticket=${res.download_ticket} (${res.artifact_id})`);
      setStatusNote(`minted one-shot download ticket for ${res.artifact_id}`);
    } catch (err: any) {
      setStatusNote(String(err?.message || 'download ticket failed'));
    }
  };

  return (
    <Card
      title={s.cardTitle}
      sub={everything.length}
      onReload={refresh}
    >
      <AttachedBrowsers browsers={attached} lang={currentLang()} reload={refresh} />
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 8 }}>
        principal: <code>{snap?.principal_id || 'owner'}</code> · sessions: {sessions.length} · artifacts: {artifacts.length}
      </div>

      <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
        <input
          aria-label={s.controllerLabel}
          value={label}
          onChange={(ev) => setLabel(ev.target.value)}
          placeholder="controller label"
          style={{ flex: 1, padding: '4px 6px' }}
        />
        <button type="button" className="tool-btn" onClick={registerSession}>
          <span aria-hidden="true">+ </span>
          {s.registerBtn}
        </button>
      </div>

      {sessions.map((sess) => (
        <div
          key={sess.session_id}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '4px 0',
            borderBottom: '1px solid var(--panel-line)',
            fontSize: 'var(--n-fs-meta)',
          }}
        >
          <button
            type="button"
            className="tool-btn"
            onClick={() => setSelectedSession(sess.session_id)}
            style={{ fontWeight: selectedSession === sess.session_id ? 700 : 400 }}
          >
            {sess.label} ({sess.session_id.slice(0, 10)})
          </button>
          <span>
            {sess.live ? 'live' : 'offline'} · {sess.transport}
            {sess.current_url ? ` · ${sess.current_url}` : ''}
          </span>
          <button
            type="button"
            className="tool-btn"
            style={{ marginLeft: 'auto' }}
            onClick={() => detachSession(sess.session_id)}
          >
            {s.detachBtn}
          </button>
        </div>
      ))}

      {activeSession?.takeover_active && (
        <div
          role="status"
          style={{
            marginTop: 8,
            padding: '6px 8px',
            border: '1px solid var(--accent-light)',
            borderRadius: 4,
            fontSize: 'var(--n-fs-meta)',
            fontWeight: 600,
          }}
        >
          {s.takeoverBanner}
        </div>
      )}

      {selectedSession && (
        <div style={{ marginTop: 10, display: 'grid', gap: 8 }}>
          <div
            role="region"
            aria-label={s.takeoverRegion}
            style={{
              display: 'flex',
              gap: 6,
              flexWrap: 'wrap',
              alignItems: 'center',
              padding: '6px 8px',
              border: '1px solid var(--panel-line)',
              borderRadius: 4,
            }}
          >
            {!activeSession?.takeover_active ? (
              <button type="button" className="tool-btn" onClick={() => void takeOverBrowser()}>
                {s.takeoverBtn}
              </button>
            ) : (
              <>
                <input
                  aria-label={s.handbackNoteLabel}
                  value={handbackNote}
                  onChange={(ev) => setHandbackNote(ev.target.value)}
                  placeholder={s.handbackNotePlaceholder}
                  style={{ flex: 1, padding: '4px 6px' }}
                />
                <button type="button" className="tool-btn" onClick={() => void handBackBrowser()}>
                  {s.handbackBtn}
                </button>
              </>
            )}
            {activeSession?.handback_note && !activeSession.takeover_active && (
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
                {activeSession.handback_note}
              </span>
            )}
          </div>

          <div
            role="region"
            aria-label={s.vaultRegion}
            style={{
              display: 'grid',
              gap: 6,
              padding: '6px 8px',
              border: '1px solid var(--panel-line)',
              borderRadius: 4,
            }}
          >
            <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
              {s.vaultRegion}
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <input
                aria-label={s.vaultKeyLabel}
                value={vaultKey}
                onChange={(ev) => setVaultKey(ev.target.value)}
                placeholder="portal_login_password"
                style={{ flex: '1 1 150px', padding: '4px 6px' }}
              />
              <input
                aria-label={s.vaultOriginLabel}
                value={vaultOrigin}
                onChange={(ev) => setVaultOrigin(ev.target.value)}
                placeholder="https://portal.example.com"
                style={{ flex: '1 1 180px', padding: '4px 6px' }}
              />
              <input
                aria-label={s.vaultSelectorLabel}
                value={vaultSelector}
                onChange={(ev) => setVaultSelector(ev.target.value)}
                placeholder='input[type="password"]'
                style={{ flex: '1 1 150px', padding: '4px 6px' }}
              />
              <button
                type="button"
                className="tool-btn"
                disabled={!vaultKey.trim() || !vaultOrigin.trim() || !vaultSelector.trim()}
                onClick={() => void submitVaultFill()}
              >
                {s.vaultFillBtn}
              </button>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <select
              aria-label={s.stepActionAria}
              value={stepAction}
              onChange={(ev) => setStepAction(ev.target.value)}
            >
              <option value="navigate">navigate</option>
              <option value="snapshot">snapshot</option>
              <option value="extract">extract</option>
              <option value="click">click</option>
            </select>
            <input
              aria-label={s.targetUrlAria}
              value={stepUrl}
              onChange={(ev) => setStepUrl(ev.target.value)}
              placeholder="https://..."
              style={{ flex: 1, padding: '4px 6px' }}
            />
            <button type="button" className="tool-btn" onClick={dispatchStep}>
              {s.dispatchBtn}
            </button>
          </div>

          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <input
              aria-label={s.artifactNameAria}
              value={artifactName}
              onChange={(ev) => setArtifactName(ev.target.value)}
              placeholder="screenshot.png"
              style={{ flex: 1, padding: '4px 6px' }}
            />
            <select
              aria-label={s.artifactMimeAria}
              value={artifactMime}
              onChange={(ev) => setArtifactMime(ev.target.value)}
            >
              <option value="image/png">image/png</option>
              <option value="application/json">application/json</option>
              <option value="application/pdf">application/pdf</option>
            </select>
            <button type="button" className="tool-btn" onClick={mintUploadTicket}>
              {s.mintUploadBtn}
            </button>
          </div>
        </div>
      )}

      {commands.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>
            {s.recentCommands}
          </div>
          {commands.map((c) => (
            <div key={c.command_id} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 'var(--n-fs-meta)', marginBottom: 3 }}>
              <code>{c.command_id}</code>
              <span>{c.action} · {c.status}</span>
              <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => inspectCommand(c.command_id)}>
                {s.inspectBtn}
              </button>
            </div>
          ))}
        </div>
      )}

      {artifacts.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>
            {s.artifactsHeading}
          </div>
          {artifacts.map((a) => (
            <div key={a.artifact_id} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 'var(--n-fs-meta)', marginBottom: 3 }}>
              <code>{a.filename}</code>
              <span>{a.uploaded ? `${a.size_bytes} B` : 'awaiting upload'}</span>
              {a.uploaded && (
                <button type="button" className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => mintDownloadTicket(a.artifact_id)}>
                  {s.mintDownloadBtn}
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {issuedSecret && (
        <pre style={{ fontSize: 'var(--n-fs-meta)', padding: 6, marginTop: 8, overflowX: 'auto' }}>{issuedSecret}</pre>
      )}
      {commandDetail && (
        <pre style={{ fontSize: 'var(--n-fs-meta)', padding: 6, marginTop: 6, overflowX: 'auto' }}>{commandDetail}</pre>
      )}
      {statusNote && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{statusNote}</div>
      )}
    </Card>
  );
}
