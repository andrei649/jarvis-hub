import React, { useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { Card } from '../panel-kit';
import { OrgMirror, SkillOffers, type OrgStatus } from './skill-offers';

type SyncPeer = {
  peer_id: string;
  url: string;
  label: string;
  has_token?: boolean;
};

/** H349: what the next push does with one installed skill, and the counts that decided it. */
type SkillDecision = { skill: string; send: boolean; why: string; use_count: number; view_count: number };

type SyncStatus = {
  inbound_mode?: 'stage_only';
  enabled: boolean;
  available: boolean;
  backend: string;
  device_id: string;
  device_label?: string;
  skill_policies?: Record<string, boolean>;
  share_used?: boolean;
  skill_decisions?: SkillDecision[];
  peers?: SyncPeer[];
  transports?: string[];
  org?: OrgStatus | null;
  last_push_at?: number | null;
  last_pull_at?: number | null;
};

/** H345: which skills went out and which stayed, with the hub's own reason. */
function sharedSkills(res: any): string {
  const kept = [...(res?.skills_left_out || []), ...(res?.org?.left_out || [])];
  const errors = [...(res?.deliveries || []), res?.org?.delivery].flatMap((d: any) => d?.errors || []);
  return (kept.length ? ` Not sent: ${kept.map((k: any) => `${k.skill} (${k.detail})`).join('; ')}.` : '')
    + (errors.length ? ` Not delivered: ${errors.join('; ')}.` : '');
}

function offersReceipt(res: any): string {
  const refused = [...(res?.skill_offers?.refused || []), ...(res?.org?.refused || [])];
  const unreached = [...(res?.unreached || []), ...(res?.org?.unreached || [])];
  return (res?.offers_waiting ? ` ${res.offers_waiting} offered skill${res.offers_waiting === 1 ? ' waits' : 's wait'} for you below.` : '')
    + (refused.length ? ` Refused on arrival: ${refused.map((k: any) => `${k.skill} (${k.detail})`).join('; ')}.` : '')
    + (unreached.length ? ` Not reached: ${unreached.join(', ')}.` : '');
}

function pullReceipt(res: any): string {
  const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  if (res?.enabled === false) return `Sync disabled (${res?.reason || 'off'}).`;
  if (res?.inbound_mode === 'stage_only') {
    const configs = Array.isArray(res.config_pending_import) ? res.config_pending_import.length : 0;
    const skills = Array.isArray(res.skills_pending_install) ? res.skills_pending_install.length : 0;
    const errors = Array.isArray(res.staging_errors) ? res.staging_errors.length : 0;
    const invalidConfig = Array.isArray(res.config_errors) ? res.config_errors.length : 0;
    const quarantined = Array.isArray(res.skills_quarantined) ? res.skills_quarantined.length : 0;
    return `${count(configs, 'configuration candidate')} and ${count(skills, 'skill candidate')} staged for review. `
      + (configs + skills ? 'Import and installation are pending.' : 'No candidates are pending from this pull.')
      + (errors ? ` ${count(errors, 'candidate')} could not be staged.` : '')
      + (invalidConfig ? ` ${count(invalidConfig, 'configuration validation issue')}.` : '')
      + (quarantined ? ` ${count(quarantined, 'skill')} quarantined.` : '');
  }
  if (!res?.ok) return `Pull did not finish (${res?.reason || 'no receipt'}).`;
  return `Server reported ${count(res.config_applied ?? 0, 'configuration change')} and `
    + `${count(Array.isArray(res.skills_applied) ? res.skills_applied.length : 0, 'skill transfer')}; `
    + 'installation status is unverified.';
}

export function DeviceSyncPanel() {
  const [status, setStatus] = useState<SyncStatus | null>(null);
  const [labelInput, setLabelInput] = useState('');
  const [skillSlug, setSkillSlug] = useState('');
  const [peerId, setPeerId] = useState('');
  const [peerUrl, setPeerUrl] = useState('');
  const [peerToken, setPeerToken] = useState('');
  const [note, setNote] = useState('');
  const [pulls, setPulls] = useState(0);

  const refresh = () => {
    apiGet('/api/sync')
      .then((res: any) => {
        setStatus(res);
        if (!labelInput && res?.device_label) {
          setLabelInput(res.device_label);
        }
      })
      .catch(() => setStatus(null));
  };

  useEffect(() => {
    refresh();
  }, []);

  const runPush = async () => {
    try {
      const res: any = await apiPost('/api/sync/push', {
        sync_device_state: true,
        include_config: true,
        include_skills: true,
      });
      setNote(res?.enabled === false ? `sync disabled (${res?.reason || 'off'})`
        : (res?.ok ? `pushed ${res.artefact_count ?? 0} artefacts` : 'Push incomplete.') + sharedSkills(res));
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'push failed'));
    }
  };

  const runPull = async () => {
    try {
      const res: any = await apiPost('/api/sync/pull', { apply_device_state: true });
      setNote(pullReceipt(res) + offersReceipt(res));
      setPulls((n) => n + 1);
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'pull failed'));
    }
  };

  const runSyncNow = async () => {
    try {
      const res: any = await apiPost('/api/sync/now', {}, { admin: true });
      setNote(res?.enabled === false ? `Sync disabled (${res?.reason || 'off'}).` : res?.pull
        ? `${res?.ok ? '' : 'Sync incomplete. '}${pullReceipt(res.pull)}${offersReceipt(res.pull)}${sharedSkills(res.push)}`
        : `Sync request returned no incoming-change receipt (${res?.reason || 'unavailable'}).`);
      setPulls((n) => n + 1);
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'sync now failed'));
    }
  };

  const saveLabel = async () => {
    if (!labelInput.trim()) return;
    try {
      await apiPut('/api/sync/device', { label: labelInput.trim() }, { admin: true });
      setNote(`device labelled '${labelInput.trim()}'`);
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'label update failed'));
    }
  };

  const toggleSkill = async (slug: string, enabled: boolean) => {
    const clean = slug.trim().toLowerCase();
    if (!clean) return;
    try {
      const res: any = await apiPut(`/api/sync/skills/${encodeURIComponent(clean)}`, { enabled }, { admin: true });
      setSkillSlug('');
      setNote(`${clean}: sync ${enabled ? 'enabled' : 'disabled'}${res?.warning ? `. ${res.warning}` : ''}`);
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'skill policy failed'));
    }
  };

  const shareUsed = async (enabled: boolean) => {
    try {
      const res: any = await apiPut('/api/sync/used-skills', { enabled }, { admin: true });
      setNote(enabled ? `skills used here go with the next push: ${(res?.sends || []).join(', ') || 'none yet'}`
        : 'only the skills you enable are sent');
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'not saved'));
    }
  };

  const addPeer = async () => {
    if (!peerId.trim() || !peerUrl.trim()) return;
    try {
      await apiPost(
        '/api/sync/peers',
        { peer_id: peerId.trim(), url: peerUrl.trim(), label: peerId.trim(), ...(peerToken ? { token: peerToken } : {}) },
        { admin: true },
      );
      setPeerId('');
      setPeerUrl('');
      setPeerToken('');
      setNote('peer hub added');
      refresh();
    } catch (err: any) {
      setNote(String(err?.body?.error || err?.message || 'peer add failed'));
    }
  };

  const removePeer = async (pid: string) => {
    try {
      await apiDelete(`/api/sync/peers/${encodeURIComponent(pid)}`, { admin: true });
      setNote(`removed peer ${pid}`);
      refresh();
    } catch (err: any) {
      setNote(String(err?.message || 'peer remove failed'));
    }
  };

  const decisions = status?.skill_decisions || [];
  const installed = new Set(decisions.map((row) => row.skill));
  /** One the owner switched on can stay for now (it waits for review): the button still switches it off. */
  const switchedOn = (row: SkillDecision) => status?.skill_policies?.[row.skill] ?? row.send;
  const policies = Object.entries(status?.skill_policies || {}).filter(([slug]) => !installed.has(slug));
  const peers = status?.peers || [];

  return (
    <Card title="DEVICE SYNC · E2E config & skills" sub={peers.length} onReload={refresh}>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 8 }}>
        status: <strong>{status?.enabled ? 'enabled' : 'disabled'}</strong> ({status?.backend || 'no-key'}) · device:{' '}
        <code>{status?.device_label || status?.device_id || 'local'}</code>
      </div>

      {status?.inbound_mode === 'stage_only' && (
        <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          Incoming changes are staged for review; automatic import is paused.
        </p>
      )}

      <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
        <button className="tool-btn" onClick={runSyncNow}>
          sync now
        </button>
        <button className="tool-btn" onClick={runPush}>
          push
        </button>
        <button className="tool-btn" onClick={runPull}>
          pull
        </button>
      </div>

      <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
        <input
          aria-label="Device label"
          value={labelInput}
          onChange={(ev) => setLabelInput(ev.target.value)}
          placeholder="MacBook Pro / Home Hub"
          style={{ flex: 1, padding: '4px 6px' }}
        />
        <button className="tool-btn" onClick={saveLabel}>
          save label
        </button>
      </div>

      <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
        <input
          aria-label="Skill slug"
          value={skillSlug}
          onChange={(ev) => setSkillSlug(ev.target.value)}
          placeholder="skill slug"
          style={{ flex: 1, padding: '4px 6px' }}
        />
        <button className="tool-btn" onClick={() => toggleSkill(skillSlug, true)}>
          enable skill
        </button>
        <button className="tool-btn" onClick={() => toggleSkill(skillSlug, false)}>
          disable skill
        </button>
      </div>

      {status?.skill_decisions && (
        <label style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 'var(--n-fs-meta)', marginBottom: 6 }}>
          <input type="checkbox" checked={!!status.share_used} onChange={(ev) => shareUsed(ev.target.checked)} />
          also send the skills I use on this hub, not only the ones I enable
        </label>
      )}

      {decisions.length > 0 && (
        <div style={{ marginBottom: 10 }} aria-label="installed skills">
          {decisions.map((row) => (
            <div key={row.skill} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--n-fs-meta)', marginBottom: 3 }}>
              <code>{row.skill}</code>
              <span>{row.send ? 'goes' : 'stays'}: {row.why}</span>
              <span style={{ color: 'var(--ink-2)' }}>used {row.use_count}× · read {row.view_count}×</span>
              <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => toggleSkill(row.skill, !switchedOn(row))}>
                {switchedOn(row) ? 'disable' : 'enable'}
              </button>
            </div>
          ))}
        </div>
      )}

      {policies.length > 0 && (
        <div style={{ marginBottom: 10 }}>
          {policies.map(([slug, on]) => (
            <div key={slug} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--n-fs-meta)', marginBottom: 3 }}>
              <code>{slug}</code>
              <span>{on ? 'synced' : 'excluded'}</span>
              <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => toggleSkill(slug, !on)}>
                {on ? 'disable' : 'enable'}
              </button>
            </div>
          ))}
        </div>
      )}

      <div style={{ display: 'flex', gap: 6, marginBottom: 8 }}>
        <input
          aria-label="Peer ID"
          value={peerId}
          onChange={(ev) => setPeerId(ev.target.value)}
          placeholder="peer-id"
          style={{ width: 110, padding: '4px 6px' }}
        />
        <input
          aria-label="Peer URL"
          value={peerUrl}
          onChange={(ev) => setPeerUrl(ev.target.value)}
          placeholder="https://peer-hub:8000"
          style={{ flex: 1, padding: '4px 6px' }}
        />
        <input
          aria-label="Peer user token"
          type="password"
          autoComplete="off"
          value={peerToken}
          onChange={(ev) => setPeerToken(ev.target.value)}
          placeholder="its user token (if it asks)"
          style={{ width: 150, padding: '4px 6px' }}
        />
        <button className="tool-btn" onClick={addPeer}>
          + peer
        </button>
      </div>

      {peers.map((p) => (
        <div key={p.peer_id} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--n-fs-meta)', marginBottom: 3 }}>
          <code>{p.peer_id}</code>
          <span style={{ color: 'var(--ink-2)' }}>{p.url}{p.has_token ? ' · token kept' : ''}</span>
          <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => removePeer(p.peer_id)}>
            remove
          </button>
        </div>
      ))}

      <SkillOffers reload={pulls} />
      <OrgMirror org={status?.org || null} onChange={refresh} />

      {note && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{note}</div>}
    </Card>
  );
}
