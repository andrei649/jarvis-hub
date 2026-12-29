import { galleryItemKey, useMediaGallery } from './media-gallery';
import { ImageOriginDetails } from './panels/image-origin';
import { opensWith, say as inWords } from './romanian/words';
import { internalLink } from './base-path';
/* HUD v2 · P4c — the net-new gap surfaces from the §5b/§5c audit (mirrors v1 tools.js), each one
   a page of its area since Phase B (/v2/console/<id>, frame/PanelPage.tsx → ConsolePanel below).
   Each panel fetches its real endpoint and degrades to an offline/empty state — never blocks.
   Admin-guarded calls work on localhost; on a network they surface the 401 via the client's
   token prompt. */
import React, { useState, useEffect, useCallback, useRef } from 'react';
import { FIRST_RUN_DISMISS_KEY } from './onboarding-state';
import { CONSOLE_PANEL_MAP } from './console-routes';
import { navigatePage, pageHref, routeHref } from './hud-routing';
import { failureWords, surelyRefused } from './failure-words';
import { apiGet, apiPost, apiPut, apiPatch, apiDelete, actionFailures, onActionFailure, clearActionFailures } from './api/client';
import { isKillSwitchState } from './api/actions';
import { localModelStatus } from './api/live';
import { ownerSignedIn } from './api/owner-session';
import { LearningNote, reviewsToday } from './learning-review';
import { approvalModeNote } from './api/loaders';
import { setAgentAutonomyMode, setRoomApprovalMode, agentModeRefusalNote } from './api/actions';
import { OperatorPanel } from './operator-panel';
import { CoachPanel } from './panels/coach';
import { ChildFiles, SpawnTree, running as childRunning, statusColor } from './panels/subagents-tree';
import { DocsPanel, docHref, sectionIndex } from './panels/docs';
import { AppearancePanel } from './panels/appearance';
import { AuthProfilesPanel } from './panels/auth-profiles';
import { AccountConnect, signInWord } from './panels/account-connect';
import { ExecutionTargetsPanel } from './panels/execution-targets';
import { ProcessesPanel } from './panels/processes';
import { DeleteRoom } from './panels/room-delete';
import { TerminalPanel } from './panels/terminal';
import { RoomDiscussion } from './panels/room-discussion';
import { WebhooksPanel } from './panels/webhooks';
import { McpPanel } from './panels/mcp';
import { SavedFacts } from './panels/saved-facts';
import { SearchMemoryPlaces } from './panels/search-memory';
import { LongTermMemoryPanel } from './panels/long-term-memory';
import { MemoryApprovalScope, MemoryRemovalReview, memoryApprovalScope } from './panels/memory-removal';
import { SessionUsage } from './panels/session-usage';
import { SkillManagerPanel } from './panels/skill-manager';
import { SkillSwitchesPanel } from './panels/skill-switches';
import { SkillCuratorPanel } from './panels/skill-curator';
import { SkillLedger } from './panels/skill-ledger';
import { ProviderCheckPanel } from './panels/provider-check';
import { ProviderQuotaPanel } from './panels/provider-quota';
import { InspectorPanel } from './panels/inspector';
import { refusalText } from './soul-edit';
import { ConfirmAction, RISK_TIER } from './confirm';
import { LogsPanel } from './panels/logs';
import { backupMadeNote, backupNotMadeNote, BackupRowActions, BackupUpload, CheckpointList, StagedRestore } from './panels/backup-transfer';
import { ERASE_CHATS_KIND, ErasedChats } from './panels/erase-chats';
import { UNINSTALL_KIND, UninstallRequest } from './panels/uninstall';
import { SessionsPanel } from './panels/sessions';
import { OpsActionLog } from './panels/ops-action-log';
import { OwnerConfig } from './panels/owner-config';
import { ResetAll, ResetCategory, SettingsSearch, SettingsTransfer, UndoReset, linkedSetting, settingHref, settingMatches, shown as shownSetting, storedKeys, whenItCounts } from './panels/settings-tools';
import { useSelectionGuard, type GuardFlags } from './selection-guard';
import { PLANS_PATH, PlansInFlight } from './panels/plans';
import { SKILL_CHANGES_PATH, SkillChangesInbox } from './panels/skill-changes';
import { TOOL_CARDS_PATH, ToolCardsInbox, toolCards } from './panels/tool-cards';
import { GuardrailActivity, HaltedScopes, NamesInMessages } from './panels/old-page-readings';
import { inTwo, useRomanian } from './page-lang';
import { BatchReferences, SKILL_BATCHES_PATH, SkillBatchEditor, SkillBatchesInbox, SkillConsolidation, SkillConsolidations, SKILL_CONSOLIDATIONS_PATH } from './panels/skill-batches';
import { RETENTION_KIND, RetentionBanner, RetentionCard, refusedWhy, saveOrder, sentFor } from './panels/retention';
import { VOICE_COMMAND_KIND, VoiceCommandCard, VoiceCommands } from './panels/voice-commands';
import { CodeIntelPanel } from './panels/codeintel';
import { CreativePanel } from './panels/creative';
import { BinaryCard, downloadMediaBundle } from './panels/binary-artifacts';
import { MediaScreens, SCREEN_REASONS } from './panels/media-screens';
import { ImagesPanel } from './panels/images';
import { editValid } from './api/images';
import { ImageRegionProof } from './panels/image-region';
import { KanbanView } from './panels/kanban/KanbanView';
import { MarketplaceAdminPanel } from './panels/marketplace-admin';
import { ProfileBundlesPanel } from './panels/profile-bundles';
import { MarketplacePanel } from './panels/marketplace-versions';
import { knownZones, showDateTime, showHour, showStamp, showDate } from './clock';
export { MarketplacePanel } from './panels/marketplace-versions';
import { SecuritySkillsMapPanel } from './panels/security-skills-map';
import { PaymentsPanel } from './panels/payments';
import { AutonomyControlPanel } from './panels/autonomy-legacy';
import { DesktopAllowlistPanel } from './panels/desktop-allowlist';
import { LlmRoutingPanel } from './panels/llm-routing';
import { CustomEndpointsPanel } from './panels/custom-endpoints';
import { ProviderPackagesPanel } from './panels/provider-packages';
import { MoaPresetsPanel } from './panels/moa-presets';
import { ModelPanel } from './panels/model-panel';
import { IntegrationsPanel } from './panels/integrations';
import { FilesPanel } from './panels/files';
import { PeerSteps, PeerTasks, SentTasks } from './panels/a2a-tasks';
import { OutsideAgentsPanel } from './panels/outside-agents';
import { RoomPeersPanel } from './panels/room-peers';
import { HooksPanel } from './panels/hooks';
import { ChannelsConfigPanel } from './panels/channels-config';
import { PairLink, SenderRows } from './panels/channel-senders';
import { SystemUpdatePanel } from './panels/system-update';
import { WorkflowTracesPanel } from './panels/workflows-advanced';
import { PresenceInboxPanel } from './panels/presence-inbox';
import { ReviewQualityPanel } from './panels/review-quality';
import { TrustOpsPanel } from './panels/trust-ops';
import { WritebackDigestPanel } from './panels/writeback-digest';
import { FirstYes } from './panels/first-yes';
import { FirstTask, ModelChoice, OptionalIntegrations, PostureChoice } from './panels/first-run-steps';
import { SupportBundleCard, SupportVoicePanel } from './panels/support-voice';
import { CommandCenterSections, type Contents } from './panels/command-center';
import { AgentsArenaPanel } from './panels/agents-arena';
import { MissionCanvasPanel } from './panels/mission-canvas';
import { ContextMeterPanel } from './panels/context-meter';
import { SkillsImportPanel } from './panels/skills-import';
import { MigrationPanel } from './panels/migration-plan';
import { ProfilesPanel } from './panels/profiles';
import { TodayReceiptPanel } from './panels/today-receipt';
import { JobsPanel } from './panels/jobs';
import { ModelSetupPanel } from './panels/model-setup';
import { HostReadinessPanel } from './panels/host-readiness';
import { ExtensionsPage } from './panels/extension-packages';
import { UiPluginsPanel } from './panels/ui-plugins';
import { BrowserBrokerPanel } from './panels/browser-broker';
import { CodeReviewPanel } from './panels/code-review';
import { DeviceSyncPanel } from './panels/device-sync';
import { GatewaysPanel } from './panels/gateways';
import { PetsPanel } from './panels/pets';
import { CompanyRoomPanel } from './panels/company-room';
import { QuickbarPanel } from './panels/quickbar';
import { MemoryConsolidatePanel } from './panels/memory-consolidate';
import { PermissionsPanel } from './panels/permissions';
import { DataHandling } from './panels/data-handling';
import { CredentialShares } from './panels/credential-shares';
import { ReleaseAdvisories } from './panels/release-advisories';
import { UsagePanel } from './panels/usage';
import { TurnLimits } from './panels/turn-limits';
import { UsageInsights } from './panels/usage-insights';
import { PendingSkillEdit, editableWords } from './panels/pending-skill-edit';
import { PackageScan } from './panels/package-scan';
import { SkillAsks } from './panels/skill-asks';
import { ProjectSkills } from './panels/skill-projects';
import { AcquisitionProposals } from './panels/acquisition-proposals';
import { FitnessFacts, FitnessTag, MeasurementLine, readFitness, useMeasurement } from './panels/local-fitness';
import { FreeMemory, MakeRoom, readNoRoom, wentForIt } from './panels/local-memory';

/* Contract §5: `mono` is for identifiers only (ids, paths, code, JSON, model and skill names,
   figures in a column); messages, notes, errors and hints take the kit's `note` (the label
   step in the interface face). It is imported as `noteS` because fourteen panels below keep a
   local `note` of their own, which would shadow the style. */
import { useApi, arr, mono, note as noteS, asLive, PanelChip, Card, State, Row, Tag, Btn, act, actA, localModelRefusal, refusalReason, notDone, SaidLine, type Said, inpS, taS, codeS, Json } from './panel-kit';
/* IDENT: an identifier inside a label (a room id), mono in its own case and spacing whatever
   the label voice does to the words around it. */
import { IDENT, LABEL, MONO } from './theme/type';
/* DecisionInboxPanel (PHASE_B_PLAN.md §5.4): it decides through the one decision client and
   grades its friction as the docket does, so it cannot be used to go around the docket. */
import { decide as decideRequest, decideConsent as consentRequest, demoActive, preview as previewRequest, rejectGroup as rejectGroupRequest } from './api/decisions';
import { providerLimits } from './provider-limits';
import { isCatalogRefreshProposal, isCloudImageProposal, isImageProposal, isKreaEnhanceProposal, isKreaResumeProposal, kreaEnhanceDetails } from './docket/special';
import { DOCKET_FEED_PATH } from './docket/types';
import { isSvg, rasterizeSvg } from './picture';
import { canCaptureScreen, captureScreen, imageBase64, policyNotices, visionRefusal } from './screen-ask';
import { readBase64 } from './native-files';
import { chordOf, displayChord, loadOverrides } from './shortcuts';
import { phraseFor } from './docket/phrases';
import { isMoney } from './docket/kinds';
import { tierKey } from './frame/kit/marks';
import { defineCatalog, defineStrings, pick, type Lang } from './frame/strings';

function MediaOutcome({ value }) {
  if (!value) return null;
  if (value.output && value.output.ok === false) {
    return <div role="alert" style={{ ...noteS, color: 'var(--red)', marginTop: 8 }}>
      refused · {SCREEN_REASONS[value.output.reason] || value.output.reason || value.reason || 'media_action_failed'}
    </div>;
  }
  if (value.status === 'completed' && value.output?.ok === true && value.output?.verified === true) {
    return <div role="status" style={{ ...noteS, color: 'var(--green)', marginTop: 8 }}>
      verified success · {value.output.device || 'device'} · {value.output.verification || 'verified'}
    </div>;
  }
  if (value.status === 'completed' && value.output?.ok === true) {
    return <div role="alert" style={{ ...noteS, color: 'var(--amber)', marginTop: 8 }}>
      unverified · success not claimed
    </div>;
  }
  if (value.status === 'queued') {
    return <div role="status" style={{ ...noteS, color: 'var(--amber)', marginTop: 8 }}>
      queued for approval · {Number.isSafeInteger(value.task_id)
        ? <>it runs after you approve <a href={internalLink('/v2/console/decision-inbox?card=' + value.task_id)}>decision #{value.task_id}</a></>
        : value.reason || 'approval_required'}
    </div>;
  }
  if (value.status === 'refused' || value.status === 'disabled' || value.status === 'failed') {
    return <div role="alert" style={{ ...noteS, color: 'var(--red)', marginTop: 8 }}>
      {value.status} · {value.reason || 'request_failed'}
    </div>;
  }
  return <Json v={value} max={120} />;
}
function DiffView({ text }) {
  if (text == null) return null;
  if (text === '') return <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>identical · no changes</div>;
  const color = (l) => l.startsWith('@@') ? 'var(--accent-light)'
    : (l.startsWith('+') && !l.startsWith('+++')) ? 'var(--green)'
    : (l.startsWith('-') && !l.startsWith('---')) ? 'var(--red)' : 'var(--ink-2)';
  return <pre style={{ ...mono, fontSize: 'var(--n-fs-meta)', lineHeight: 1.45, whiteSpace: 'pre-wrap', maxHeight: 220, overflow: 'auto', margin: '6px 0 0', padding: 8, background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
    {text.split('\n').map((l, i) => <div key={i} style={{ color: color(l) }}>{l || ' '}</div>)}
  </pre>;
}

/* ── Memory / Knowledge ─────────────────────────────────── */
/* HUD-v3 C3 (KG edit/delete + memory forget). The Memory cluster had spaces/docs/notes
   but no knowledge-graph control: this lists/searches entities, deletes one, and reviews
   a memory item by id for owner-approved removal. */
/* HUD-v3 §4.3 — Ambient Capture, the privacy promise made visible. The opt-in passive
   capture backend (redacted previews, local) had no UI: this shows the captured stream
   with each item INDIVIDUALLY DELETABLE (DELETE /api/capture/{id}) + clear-all. All
   user-guarded; the redacted `preview` is shown, never raw content. */
export function CapturePanel() {
  const { d, e, loading, reload } = useApi('/api/capture');
  const status = useApi('/api/capture/status');
  const recs = arr(d, 'records');
  const enabled = status.d && status.d.enabled;
  const [transcript, setTranscript] = useState('');
  const [syncNote, setSyncNote] = useState(null);
  const del = (id) => apiDelete('/api/capture/' + encodeURIComponent(id)).then(reload).catch(() => {});
  const clearAll = () => act('/api/capture/clear', {}, reload);
  const exportJson = () => {
    apiGet('/api/capture/export')
      .then((snap) => {
        const blob = new Blob([JSON.stringify(snap, null, 2)], { type: 'application/json' });
        const u = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = u;
        a.download = 'nerva-capture-export.json';
        a.click();
        URL.revokeObjectURL(u);
      })
      .catch(() => {});
  };
  const syncTranscript = () => {
    const text = transcript.trim();
    if (!text) return;
    act('/api/transcripts/ingest', { transcript: text, source: 'hud.capture' }, (r) => {
      setTranscript('');
      const cap = r?.capture?.captured ? 'inbox synced' : 'inbox off';
      setSyncNote(`transcript processed (${transcriptOutcome(r)} · ${cap})`);
      reload();
      status.reload();
    }, (err) => setSyncNote(`sync refused · ${err?.message || 'error'}`));
  };
  return (
    <Card title="AMBIENT CAPTURE" live={asLive(status.d, enabled)} sub={status.d ? (enabled ? 'on' : 'off') + ' · ' + recs.length : null} onReload={() => { reload(); status.reload(); }}>
      <State e={e} loading={loading} n={recs.length} />
      {recs.slice(0, 10).map((r, i) => (
        <Row key={r.id ?? i}>
          <span style={{ ...noteS, color: 'var(--ink-2)' }}>{r.preview || r.surface}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {r.kind === 'transcript' && <Tag c="var(--accent-light)">transcript</Tag>}
            {r.surface && <Tag>{r.surface}</Tag>}
            <button className="tool-btn" title="delete" onClick={() => del(r.id)}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
        {recs.length > 0 && <button className="tool-btn" onClick={clearAll}>clear all</button>}
        <button className="tool-btn" type="button" onClick={exportJson}>export json</button>
      </div>
      <div style={{ marginTop: 8, paddingTop: 8, borderTop: '1px solid var(--panel-line)' }}>
        <textarea
          aria-label="transcript to sync"
          value={transcript}
          onChange={(ev) => setTranscript(ev.target.value)}
          placeholder="paste meeting or voice transcript to extract actions & sync redacted preview…"
          style={{ ...taS, minHeight: 44 }}
        />
        <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <button className="tool-btn" type="button" onClick={syncTranscript}>sync transcript</button>
          {syncNote && <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{syncNote}</span>}
        </div>
      </div>
      {recs.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>nothing captured · opt-in surfaces stream here, each deletable</div>}
    </Card>
  );
}
/* H488 — 202 from a memory write: nothing changed yet, the owner decides in Long-Term Memory. */
const heldWrite = (r: any): string => (r?.pending === true
  ? `waiting for your approval in Long-Term Memory · ${String(r.proposal_id || '')} · nothing written yet` : '');
export function KgPanel() {
  const ro = useRomanian();
  const { d, e, loading, reload } = useApi('/api/kg/entities');
  const ents = arr(d, 'entities');
  const [forgetId, setForgetId] = useState('');
  const [removalId, setRemovalId] = useState<string | null>(null);
  const [msg, setMsg] = useState(null);
  /* DRA-27 (write legs) — the graph was read-only from the HUD: nothing in any client ever
     posted `/api/kg/relations` or `/api/kg/ingest`. Both are contract- AND kernel-mediated
     and answer 403 "kernel denied: …", plus add-relation answers 400 for a relation type
     that is not a bare identifier (it is interpolated into Cypher). Both refusals are
     rendered — apiPost throws, so a control without onErr reads as a silent success. */
  const [relSrc, setRelSrc] = useState('');
  const [relRel, setRelRel] = useState('');
  const [relTgt, setRelTgt] = useState('');
  const [ingestText, setIngestText] = useState('');
  const [triples, setTriples] = useState([]);
  const writeErr = (err) => setMsg(err?.status === 400 ? 'invalid relation type'
    : err?.status === 503 ? 'refused · 503 · graph unavailable'
    : err?.status === 429 && err?.body?.outcome === 'full' ? 'not kept · too many changes already wait for the owner'
    : `refused · ${err?.status || 'error'}`);
  const addRelation = () => {
    const source = relSrc.trim(); const relation = relRel.trim(); const target = relTgt.trim();
    if (!source || !relation || !target) return;
    // As the owner when their token is stored (H447): another user's line, or delete, stops at what the owner said.
    actA('/api/kg/relations', { source, relation, target },
      (r) => { setRelSrc(''); setRelRel(''); setRelTgt('');
        // H447: 202 — it says what the owner retracted, so it was not drawn.
        setMsg(heldWrite(r) || (r?.outcome === 'declined' ? 'not added · the owner declined this before'
          : r?.outcome ? 'not added · waits for the owner in What Nerva holds true' : `relation added · ${source} ${relation} ${target}`)); reload(); },
      writeErr);
  };
  const ingest = () => {
    const text = ingestText.trim();
    if (!text) return;
    act('/api/kg/ingest', { text },
      (r) => { const held = arr(r, 'held'); setMsg(heldWrite(r) || `added ${r?.added ?? 0} triple(s)${held.length ? ` · ${held.length} not filed, see What Nerva holds true` : ''}`); setTriples(arr(r, 'triples')); setIngestText(''); reload(); },
      writeErr);
  };
  // H447: another user's delete leaves what the owner said or confirmed.
  const del = (name) => apiDelete('/api/kg/entities/' + encodeURIComponent(name), { admin: true }).then((r: any) => {
    setMsg(heldWrite(r) || (r?.facts_kept > 0 ? `deleted from the graph · ${r.facts_kept} fact(s) of the owner stay` : `deleted · ${name}`)); reload();
  }).catch((err) => setMsg(err?.body?.facts_kept > 0 ? 'not deleted · only the owner can delete what the owner said or confirmed'
    : `not deleted · ${err?.status || 'error'}`));
  /* PNL-059: the route answers 200 with {entities: [], error} when the store is
     down — reading only `entities` rendered a dead graph as a clean empty one
     under a green LIVE chip. */
  const kgError = (d as any)?.error;
  return (
    <Card title="KNOWLEDGE GRAPH" live={asLive(d, !kgError)} sub={d ? `${ents.length} entities` : null} onReload={reload}>
      <State e={e} loading={loading} n={ents.length} />
      {kgError && <Row><span style={{ ...noteS, color: 'var(--amber)' }}>{String(kgError)} — graph unavailable, not empty</span></Row>}
      {ents.slice(0, 12).map((en, i) => (
        <Row key={en.name ?? i}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{en.name}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {en.type && <Tag>{en.type}</Tag>}
            {typeof en.mentions === 'number' && <Tag>{en.mentions}×</Tag>}
            <button className="tool-btn" title="delete entity" onClick={() => del(en.name)}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={forgetId} onChange={(ev) => setForgetId(ev.target.value)} disabled={removalId !== null} placeholder="memory item id to forget" style={{ ...inpS, ...MONO, flex: 1 }} />
        <button className="tool-btn" disabled={removalId !== null} onClick={() => { if (forgetId.trim()) setRemovalId(forgetId.trim()); }}>{ro ? 'verifică ștergerea' : 'review removal'}</button>
      </div>
      {removalId && <MemoryRemovalReview id={removalId} onClose={() => setRemovalId(null)}
        onRefresh={() => { reload(); }} />}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={relSrc} onChange={(ev) => setRelSrc(ev.target.value)} placeholder="source" style={{ ...inpS, flex: 1, minWidth: 0 }} />
        <input value={relRel} onChange={(ev) => setRelRel(ev.target.value)} placeholder="relation" style={{ ...inpS, flex: 1, minWidth: 0 }} />
        <input value={relTgt} onChange={(ev) => setRelTgt(ev.target.value)} placeholder="target" style={{ ...inpS, flex: 1, minWidth: 0 }} />
        <button className="tool-btn" onClick={addRelation}>add relation</button>
      </div>
      <div style={{ marginTop: 8 }}>
        <textarea value={ingestText} onChange={(ev) => setIngestText(ev.target.value)} placeholder="text to extract triples from…" style={{ ...taS, minHeight: 48 }} />
        <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          <button className="tool-btn" onClick={ingest}>ingest</button>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>extraction is heuristic — the written triples are listed below, not just counted</span>
        </div>
      </div>
      {triples.slice(0, 10).map((t, i) => (
        <Row key={i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>
            {Array.isArray(t) ? t.join(' · ') : [t?.source ?? t?.subject, t?.relation ?? t?.predicate, t?.target ?? t?.object].filter(Boolean).join(' · ')}
          </span>
        </Row>
      ))}
      {msg && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{msg}</div>}
      <NamesInMessages />
    </Card>
  );
}
export function MemoryWritePanel() {
  const ro = useRomanian();
  const { d, e, loading, reload } = useApi('/api/memory');
  const dest = d?.vector_destination;
  const ready = !loading && !e && !!dest?.store && !!dest?.embedding && /^[a-f0-9]{64}$/.test(dest?.revision);
  const storeLabel = (store: string) => {
    if (ro && store === 'temporary memory (cleared when the hub stops)') return 'memorie temporară, se pierde când oprești Nerva';
    if (ro && store === 'SQLite in this profile (kept after restart)') return 'SQLite în acest profil, se păstrează după repornire';
    return store;
  };
  const [showFacts, setShowFacts] = useState(false);
  const [text, setText] = useState('');
  const [source, setSource] = useState('');
  const [msg, setMsg] = useState('');
  const [pending, setPending] = useState(false);
  const [busy, setBusy] = useState(false);
  const remember = async () => {
    if (!ready || busy || !text.trim()) return;
    setBusy(true);
    setMsg('');
    setPending(false);
    try {
      const r = await apiPost<any>('/api/memory/remember', {
        text: text.trim(), metadata: { source: source.trim() || 'hud' }, destination_revision: dest.revision,
      });
      if (r?.pending === true && r.proposal_id && r.applied === false) {
        setPending(true);
        setMsg((ro ? 'așteaptă aprobarea' : 'pending approval') + ' · ' + r.proposal_id);
        setText('');
      } else if (r?.ok === true && r.verified === true && r.id && r.applied !== false && !r.pending) {
        setMsg((ro ? 'salvat și verificat' : 'stored') + ' · ' + r.id + ' · ' + storeLabel(r.store));
        setText('');
      } else {
        setMsg((ro ? 'Salvare neconfirmată. Verifică înainte să încerci din nou.' : 'No write confirmed. Check before retrying.')
          + (r?.id ? ' · ' + r.id : ''));
      }
    } catch (err) {
      if (err?.status === 409) {
        setMsg(ro ? 'Destinația s-a schimbat. Verifică din nou înainte de trimitere.' : 'Destination changed. Review it before sending again.');
        reload();
      } else {
        setMsg((ro ? 'Salvare neconfirmată. Verifică înainte să încerci din nou.' : 'Could not confirm the write. Check before retrying.') + ' · ' + (err?.status || 'offline'));
      }
    } finally { setBusy(false); }
  };
  return <>
    <details onToggle={ev => { if (ev.currentTarget.open) setShowFacts(true); }}>
      <summary style={{ cursor: 'pointer', padding: '12px 0' }}>{ro ? 'Păstrează o informație editabilă pentru conversații noi, inclusiv după repornire' : 'Keep an editable fact for new chats, even after restart'}</summary>
      <p>{ro ? 'Completează separat formularul de mai jos. Salvezi direct în profil, fără o aprobare ulterioară.' : 'Enter the fact separately below. Saving here writes directly to this profile without a later approval step.'}</p>
      {showFacts && <SavedFacts />}
    </details>
    <Card title={ro ? 'MEMORIE PENTRU CĂUTARE' : 'REMEMBER FOR SEARCH'} live={asLive(d)} onReload={reload}>
      <p style={{ overflowWrap: 'anywhere' }}>{ready
        ? <>{ro ? 'Stocare' : 'Storage'} · {storeLabel(dest.store)}<br />{ro ? 'Serviciu configurat pentru căutare' : 'Configured embedding provider'} · {dest.embedding}</>
        : loading ? (ro ? 'Verific destinația…' : 'Checking destination…')
          : !e && d?.vector_backend === 'off' ? (ro ? 'Căutarea vectorială este oprită.' : 'Vector search is off.')
            : (ro ? 'Destinație indisponibilă. Reîncarcă înainte de trimitere.' : 'Destination unavailable. Reload before sending.')}</p>
      <p><a href={routeHref('/v2/console/settings')}>{ro ? 'Setări pentru memoria de căutare' : 'Search memory settings'}</a>
        {ro ? ' · memory.vector_backend pe off oprește căutarea după repornire și nu șterge nimic. Ca să schimbi locul și să iei textele cu tine, folosește lista de mai jos.'
          : ' · memory.vector_backend set to off stops the search after a restart and erases nothing. To change the place and take the texts along, use the list below.'}</p>
      <SearchMemoryPlaces onMoved={reload} />
      {d?.vector_backend_saved && d.vector_backend_saved !== d.vector_backend && <p role="status">{ro
        ? `După repornire se folosește ${d.vector_backend_saved}.` : `${d.vector_backend_saved} is used after a restart.`}</p>}
      {typeof d?.vector_problem === 'string' && <p role="alert" style={{ color: 'var(--red)', overflowWrap: 'anywhere' }}>{d.vector_problem}</p>}
      {ready && (d.vector_backend === 'sqlite' || d.vector_backend === 'qdrant') && <p>
        <a href={routeHref('/v2/console/memory-consolidate')}>{ro ? 'Caută, corectează sau șterge textul indexat' : 'Find, correct or remove indexed text'}</a>
        {ro ? ' · Pentru folosirea în conversații, verifică separat memory.recall_enabled.' : ' · To use results in chat, check memory.recall_enabled separately.'}
      </p>}
      <p>{ro ? 'Dacă aprobarea este activă, verifică propunerea în Long-Term Memory.' : 'If approval is on, review the proposal in Long-Term Memory.'}</p>
      <textarea disabled={busy} aria-label={ro ? 'Text pentru căutare' : 'Fact to remember'} value={text}
        onChange={ev => setText(ev.target.value)} placeholder={ro ? 'Ce vrei să găsești mai târziu?' : 'fact to remember, in plain language…'} style={taS} />
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
        <input disabled={busy} aria-label={ro ? 'Sursă' : 'Source'} value={source} onChange={ev => setSource(ev.target.value)}
          placeholder={ro ? 'sursă (opțional)' : 'source (optional)'} style={{ ...inpS, flex: 1, minWidth: 0 }} />
        <button className="tool-btn" disabled={!ready || busy || !text.trim()} onClick={remember}>{ro ? 'memorează' : 'remember'}</button>
      </div>
      {msg && <p role="status" style={{ overflowWrap: 'anywhere' }}>{msg}</p>}
      {pending && <a className="tool-btn" href={routeHref('/v2/console/long-term-memory')}>{ro ? 'Verifică propunerile' : 'Review held memory writes'}</a>}
    </Card>
  </>;
}
const RANKED = 100;
/* DRA-27 (hygiene cut) — `GET /api/memory/decay/candidates` had no client caller, which left
   removal loop half-built: KgPanel could request removal by ID, but nothing told the
   operator which ids had decayed far enough to review. This lists them at an
   adjustable threshold and opens the same reviewed approval flow from each row. */
export function MemoryHygienePanel() {
  const ro = useRomanian();
  const reviewLabel = ro ? 'verifică ștergerea acestei înregistrări' : 'review removal of this item';
  const [threshold, setThreshold] = useState(0.3);
  // Every item with its activation, the most used first, or only what fell under the threshold.
  const [all, setAll] = useState(false);
  const { d, e, loading, reload } = useApi(all ? `/api/memory/decay/ranking?limit=${RANKED}` : `/api/memory/decay/candidates?threshold=${threshold}`);
  const cands = arr(d, all ? 'ranking' : 'candidates');
  const shownItems = cands.slice(0, all ? RANKED : 12);
  const [removalId, setRemovalId] = useState<string | null>(null);
  return (
    <Card title="MEMORY HYGIENE" live={asLive(d)} sub={!d ? null : all ? `${cands.length} items` : `${cands.length} below ${threshold}`} onReload={reload}>
      <State e={e} loading={loading} n={cands.length} />
      {shownItems.map((c, i) => (
        <Row key={c.id ?? i}>
          <span style={{ ...noteS, color: 'var(--ink-2)' }}>{c.label || c.id}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--amber)">{c.activation}</Tag>
            <button className="tool-btn" title={reviewLabel} aria-label={reviewLabel}
              disabled={removalId !== null} onClick={() => setRemovalId(c.id)}>✕</button>
          </span>
        </Row>
      ))}
      {removalId && <MemoryRemovalReview id={removalId} onClose={() => setRemovalId(null)} onRefresh={reload} />}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, alignItems: 'center' }}>
        <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>threshold</span>
        <input
          type="number" step="0.1" min="0" value={threshold} disabled={all}
          onChange={(ev) => setThreshold(Number(ev.target.value) || 0)}
          style={{ ...inpS, width: 70 }}
        />
        <button className="tool-btn" aria-pressed={all} onClick={() => setAll(!all)}>
          {ro ? 'toate, cele mai folosite întâi' : 'every item, most used first'}</button>
      </div>
      {!loading && (cands.length > shownItems.length || (all && cands.length === RANKED)) && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        {all ? (ro ? `Doar primele ${RANKED} se arată.` : `Only the first ${RANKED} are shown.`)
          : (ro ? `Se arată ${shownItems.length} din ${cands.length}.` : `${shownItems.length} of ${cands.length} shown.`)}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        {ro ? 'Activare ACT-R sub prag — ✕ deschide verificarea înregistrării și a celor dependente.' : 'ACT-R activation below the threshold — ✕ opens a review of the item and its dependents.'}
      </div>
    </Card>
  );
}
/* DRA-27 (eval legs) — the memory harness (`/api/memory/eval/corpus` + `/run`) existed with
   no way to run it outside pytest. Named MemoryEvalPanel, not EvalPanel: that name is already
   taken by the Observe dataset panel.

   The two modes are NOT interchangeable and the card says so: `keyword` scores a pure string
   answerer over the corpus facts (no store touched), while `recall` really calls
   `MemoryManager.remember()` for every case fact — it WRITES the corpus into the vector store
   under deterministic ids. A run button with a side effect that big has to name it. */
export function MemoryEvalPanel() {
  const { d, e, loading, reload } = useApi('/api/memory/eval/corpus');
  const cases = arr(d, 'cases');
  const abilities = arr(d, 'abilities');
  const [run, setRun] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const go = (mode) => {
    setBusy(true); setMsg(null);
    const done = () => setBusy(false);
    if (mode === 'keyword') {
      act('/api/memory/eval/run?mode=keyword', {},
        (r) => { setRun(r); done(); },
        (err) => { setMsg(`refused · ${err?.status || 'error'}`); done(); });
    } else {
      act('/api/memory/eval/run?mode=recall', {},
        (r) => { setRun(r); done(); },
        (err) => { setMsg(`refused · ${err?.status || 'error'}`); done(); });
    }
  };
  const overall = run?.overall;
  const byAbility = (run && (run.by_ability || run.per_ability)) || {};
  return (
    <Card title="MEMORY EVAL" live={asLive(d)} sub={d ? `${cases.length} cases` : null} onReload={reload}>
      <State e={e} loading={loading} n={cases.length} />
      {abilities.length > 0 && <Row><span style={{ ...mono, color: 'var(--ink-2)' }}>{abilities.join(' · ')}</span></Row>}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
        <button className="tool-btn" disabled={busy} onClick={() => go('keyword')}>run keyword</button>
        <button className="tool-btn" disabled={busy} onClick={() => go('recall')}>run recall</button>
      </div>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>
        recall writes the corpus into the vector store (one remembered record per case fact) — keyword does not.
      </div>
      {overall && <Row>
        <span style={{ ...noteS, color: 'var(--ink-2)' }}>{`${overall.passed}/${overall.n} passed`}</span>
        <span style={{ marginLeft: 'auto' }}><Tag c={overall.score >= 0.8 ? 'var(--green)' : 'var(--amber)'}>{run?.mode || 'keyword'}</Tag></span>
      </Row>}
      {Object.entries(byAbility).map(([name, b]: any) => (
        <Row key={name}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{name}</span>
          <span style={{ marginLeft: 'auto' }}><Tag c={b?.score === 1 ? 'var(--green)' : 'var(--amber)'}>{`${b?.passed ?? 0}/${b?.n ?? 0} · ${b?.score}`}</Tag></span>
        </Row>
      ))}
      {msg && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 6 }}>{msg}</div>}
    </Card>
  );
}
export function DataSpacesPanel() {
  const { d, e, loading, reload } = useApi('/api/memory/spaces', true, true);
  const spaces = arr(d, 'spaces');
  const assignments = d?.assignments || {};
  const assignmentRows = Object.entries(assignments).flatMap(([agent, names]: any) =>
    (Array.isArray(names) ? names : []).map((space) => ({ agent, space })),
  );
  const spaceName = (s) => s?.name || s?.space || s;
  const [name, setName] = useState(''); const [src, setSrc] = useState('');
  const [agent, setAgent] = useState(''); const [assignSpace, setAssignSpace] = useState('');
  const [said, setSaid] = useState<Said>(null);
  const refused = (what) => (err) => setSaid({ bad: true, text: notDone(what, err) });
  const inp = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 5, ...mono, fontSize: 'var(--n-fs-meta)', flex: 1 };
  const create = () => {
    const sp = name.trim();
    if (!sp) { setSaid({ bad: true, text: 'not created · a space name is needed' }); return; }
    apiPost('/api/memory/spaces', { name: sp, sources: src.split(',').map((s) => s.trim()).filter(Boolean) }, { admin: true })
      // Emptied only if untouched since: what was typed while the hub answered stays.
      .then(() => { setSaid({ text: `space ${sp} saved` }); setName((v) => v === name ? '' : v); setSrc((v) => v === src ? '' : v); reload(); })
      .catch(refused(`space ${sp} not created`));
  };
  const remove = (sp) => apiDelete('/api/memory/spaces/' + encodeURIComponent(sp), { admin: true })
    .then(() => { setSaid({ text: `space ${sp} deleted` }); reload(); })
    .catch(refused(`space ${sp} not deleted`));
  const assign = () => {
    const a = agent.trim(); const sp = assignSpace.trim();
    if (!a || !sp) return;
    apiPost('/api/memory/spaces/assign', { agent: a, space: sp }, { admin: true })
      .then(() => { setSaid({ text: `${a} -> ${sp}` }); reload(); })
      .catch(refused(`${a} not assigned`));
  };
  const unassign = (a, sp) => apiPost('/api/memory/spaces/unassign', { agent: a, space: sp }, { admin: true })
    .then(() => { setSaid({ text: `${a} unrestricted from ${sp}` }); reload(); })
    .catch(refused(`${a} not unassigned`));
  const optionSpaces = spaces.map(spaceName).filter(Boolean);
  return <Card title="DATA SPACES" live={asLive(d)} sub={spaces.length} onReload={reload}>
    <State e={e} loading={loading} n={spaces.length} />
    {spaces.slice(0, 12).map((s, i) => <Row key={i}><span style={{ ...mono, color: 'var(--accent-light)' }}>{spaceName(s)}</span><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{(s.sources || s.categories || []).join?.(', ')}</span><Btn onClick={() => remove(spaceName(s))}>✕</Btn></Row>)}
    {assignmentRows.length > 0 && <div style={{ marginTop: 8 }}>
      <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>ASSIGNMENTS</div>
      {assignmentRows.slice(0, 16).map((r, i) => <Row key={`${r.agent}:${r.space}:${i}`}>
        <span style={{ ...mono, color: 'var(--ink-2)' }}>{r.agent}</span>
        <Tag c="var(--accent-light)">{r.space}</Tag>
        <button className="tool-btn" title={`unassign ${r.agent} from ${r.space}`} onClick={() => unassign(r.agent, r.space)}>unassign</button>
      </Row>)}
    </div>}
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="space name" style={inp} />
      <input value={src} onChange={(ev) => setSrc(ev.target.value)} placeholder="sources, csv" style={inp} />
      <button className="tool-btn" onClick={create}>+ add</button>
    </div>
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={agent} onChange={(ev) => setAgent(ev.target.value)} placeholder="agent id" style={inp} />
      <select aria-label="space to assign" value={assignSpace} onChange={(ev) => setAssignSpace(ev.target.value)} style={{ ...inp, minWidth: 120 }}>
        <option value="">choose space</option>
        {optionSpaces.map((sp) => <option key={sp} value={sp}>{sp}</option>)}
      </select>
      <button className="tool-btn" onClick={assign}>assign</button>
    </div>
    <SaidLine said={said} />
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>per-agent read scope (H10.26) · default-open</div>
  </Card>;
}
/* Memory → Local documents: the folders the owner named (`local_docs.folders`), each read into the
   search when its button is pressed. Adding and taking out a folder is a settings write of the owner;
   a page without the owner's key sees the names and no form. */
export function LocalDocsPanel() {
  const { d, e, loading, reload } = useApi('/api/local-docs');
  const settings = useApi('/api/admin/settings');
  const stored = arr(settings.d, 'local_docs').find((row: any) => row.key === 'folders');
  const folders: Record<string, string> = stored && stored.value && typeof stored.value === 'object' ? stored.value : {};
  const [said, setSaid] = useState<Said>(null);
  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const keys = arr(d, 'available', 'folders', 'keys'); const docs = d?.indexed || d?.docs;
  const save = (next: Record<string, string>, done: string) =>
    apiPut('/api/admin/settings/local_docs', { values: { folders: next } }, { admin: true })
      .then(() => { setSaid({ text: done, bad: false }); setName(''); setPath(''); settings.reload(); window.setTimeout(reload, 300); })
      .catch((err) => setSaid({ text: notDone('not saved', err), bad: true }));
  const take = name.trim() && path.trim();
  return <Card title="LOCAL DOCS" live={asLive(d)} sub={docs != null ? docs : keys.length} onReload={() => { reload(); settings.reload(); }}>
    <State e={e} loading={loading} n={1} />
    {d && !keys.length && <p style={noteS}>No folder yet. Name one with your documents, then press index: Nerva reads its texts, PDF and Office files into the search on this computer.</p>}
    {keys.map((k: any) => { const key = k.key || k; return <Row key={key}>
      <span style={mono} title={folders[key] || key}>{key}</span>
      {folders[key] && <span style={{ ...noteS, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis' }}>{folders[key]}</span>}
      <Btn onClick={() => act('/api/local-docs/index', { key },
        (r) => { setSaid({ text: heldWrite(r) || `indexed ${r?.files_indexed ?? 0} file(s)`, bad: false }); reload(); },
        (err) => setSaid({ text: notDone('not indexed', err), bad: true }))}>index</Btn>
      {stored && folders[key] && <Btn onClick={() => { const { [key]: _gone, ...rest } = folders; void save(rest, `${key} taken off the list; what was read stays in memory`); }}>take off the list</Btn>}
    </Row>; })}
    {stored && <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}
      onSubmit={(event) => { event.preventDefault(); if (take) void save({ ...folders, [name.trim()]: path.trim() }, `${name.trim()} is on the list; press index to read it`); }}>
      <input value={name} onChange={(event) => setName(event.target.value)} aria-label="name of the folder" placeholder="name, such as papers" style={{ ...inpS, flex: '1 1 120px' }} />
      <input value={path} onChange={(event) => setPath(event.target.value)} aria-label="full path of the folder" placeholder="full path on the hub's computer" style={{ ...inpS, flex: '3 1 220px' }} />
      <button type="submit" className="tool-btn" disabled={!take}>add folder</button>
    </form>}
    <SaidLine said={said} />
  </Card>;
}
export function NotesPanel() {
  const { d, reload } = useApi('/api/notes');
  const [v, setV] = useState(null);
  const [said, setSaid] = useState<Said>(null);
  const rewrite = () => {
    setSaid(null);
    act('/api/notes/rewrite', { save: true }, reload, (err) => setSaid({ text: notDone('not rewritten', err), bad: true }));
  };
  const cur = v != null ? v : (d?.content || d?.notes || '');
  return <Card title="NOTES" live={asLive(d)} onReload={reload}>
    <textarea value={cur} onChange={(ev) => setV(ev.target.value)} placeholder="session notes injected into every turn…" style={{ width: '100%', minHeight: 70, background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 6, ...noteS, fontFamily: 'var(--n-font-ui)' }} />
    <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
      <button className="tool-btn" onClick={() => apiPut('/api/notes', { content: cur }).catch(() => {})}>save</button>
      <button className="tool-btn" onClick={rewrite}>rewrite with AI</button>
    </div>
    <SaidLine said={said} />
  </Card>;
}

/* DRA-53 — NOTE DOCS: the block-tree document store (agents/core/notes_store.py, H22.10)
   adopted behind real routes. It shipped fully tested and reachable by NOTHING — no route,
   no caller — which is why the roadmap framed it as "adopt it behind a route or delete it".

   Sibling of NOTES above, not a replacement: `/api/notes` is the free-text session note
   injected into every turn; this is the structured tree whose blocks carry STABLE ids, so a
   memory reference survives edits and reordering. That stability is also why the listing
   exists — without `GET /api/notes/docs` the panel could create a doc and immediately lose
   its id, which would be a write-only surface pretending to be a store. */
const NoteBlockRows = ({ nodes, depth = 0, onEdit, onDelete }: any) => (
  <>
    {(nodes || []).map((n) => (
      <React.Fragment key={n.id}>
        <Row>
          <span style={{ width: depth * 12 }} />
          <Tag>{n.type}</Tag>
          <span style={{ ...noteS, color: 'var(--ink-2)' }}>{n.text}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
            <button className="tool-btn" title="edit this block" onClick={() => onEdit(n)}>edit</button>
            <button className="tool-btn" title="delete this block and its children" onClick={() => onDelete(n)}>✕</button>
          </span>
        </Row>
        <NoteBlockRows nodes={n.children} depth={depth + 1} onEdit={onEdit} onDelete={onDelete} />
      </React.Fragment>
    ))}
  </>
);
export function NoteDocsPanel() {
  const { d, e, loading, reload } = useApi('/api/notes/docs');
  const docs = arr(d, 'docs');
  const [title, setTitle] = useState('');
  const [openId, setOpenId] = useState(null);
  const [tree, setTree] = useState(null);
  const [newBlock, setNewBlock] = useState('');
  const [editing, setEditing] = useState(null);
  const [blockText, setBlockText] = useState('');
  const [msg, setMsg] = useState(null);
  /* Every mutation here can legitimately refuse: the store answers 400 for a missing doc or
     block, a cross-doc parent, or a move that would make a cycle, and apiPost/apiPatch/
     apiDelete THROW on 4xx. A control without this reads as a silent success. */
  const refused = (err) => setMsg(`refused · ${err?.status || 'error'}`);
  /* `keepMsg` matters: every mutation re-reads the tree afterwards, and a refresh that
     cleared the message would erase the outcome it was just told to report ("deleted 2
     block(s)") a frame after painting it. */
  const openDoc = (id, keepMsg = false) => {
    setOpenId(id); setEditing(null);
    apiGet(`/api/notes/docs/${id}`).then((t) => { setTree(t); if (!keepMsg) setMsg(null); })
      .catch((err) => { setTree(null); setMsg(`could not open · ${err?.status || 'offline'}`); });
  };
  const create = () => act('/api/notes/docs', { title: title.trim() },
    (r) => { setTitle(''); setMsg(`created · ${r?.id || ''}`); reload(); }, refused);
  const delDoc = (id) => apiDelete(`/api/notes/docs/${id}`)
    .then((r: any) => { if (id === openId) { setOpenId(null); setTree(null); } setMsg(`deleted doc · ${r?.deleted ?? 0} block(s)`); reload(); })
    .catch(refused);
  const addBlock = () => {
    const text = newBlock.trim();
    if (!openId || !text) return;
    act(`/api/notes/docs/${openId}/blocks`, { type: 'paragraph', text },
      () => { setNewBlock(''); setMsg('block added'); openDoc(openId, true); }, refused);
  };
  const saveBlock = () => {
    if (!editing) return;
    apiPatch(`/api/notes/blocks/${editing}`, { text: blockText })
      .then(() => { setEditing(null); setMsg('block saved'); openDoc(openId, true); })
      .catch(refused);
  };
  const delBlock = (n) => apiDelete(`/api/notes/blocks/${n.id}`)
    .then((r: any) => { setMsg(`deleted ${r?.deleted ?? 1} block(s)`); openDoc(openId, true); })
    .catch(refused);
  return (
    <Card title="NOTE DOCS" live={asLive(d)} sub={d ? `${docs.length} docs` : null} onReload={reload}>
      <State e={e} loading={loading} n={docs.length} />
      {docs.slice(0, 12).map((doc) => (
        <Row key={doc.id}>
          <button
            className="tool-btn"
            title="open this doc"
            style={{ ...noteS, color: doc.id === openId ? 'var(--accent-light)' : 'var(--ink-2)' }}
            onClick={() => openDoc(doc.id)}
          >{doc.title || doc.id}</button>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag>{showStamp(doc.updated_at)}</Tag>
            <button className="tool-btn" title="delete this doc and every block in it" onClick={() => delDoc(doc.id)}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={title} onChange={(ev) => setTitle(ev.target.value)} placeholder="doc title" style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={create}>new doc</button>
      </div>
      {tree && <div style={{ marginTop: 8 }}>
        <NoteBlockRows nodes={tree.children} onEdit={(n) => { setEditing(n.id); setBlockText(n.text || ''); }} onDelete={delBlock} />
        {editing && <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          <input value={blockText} onChange={(ev) => setBlockText(ev.target.value)} placeholder="block text" style={{ ...inpS, flex: 1 }} />
          <button className="tool-btn" onClick={saveBlock}>save block</button>
          <button className="tool-btn" onClick={() => setEditing(null)}>cancel</button>
        </div>}
        <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          <input value={newBlock} onChange={(ev) => setNewBlock(ev.target.value)} placeholder="new block…" style={{ ...inpS, flex: 1 }} />
          <button className="tool-btn" onClick={addBlock}>add block</button>
        </div>
      </div>}
      {msg && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{msg}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        Stable block ids · ✕ on a block removes its whole subtree · inserting never renumbers siblings.
      </div>
    </Card>
  );
}

/* T-0.20 — the encrypted personal blob vault (GET/POST/DELETE /api/vault[/{id}],
   user-guarded). Text is stored via the textarea; binary via the file picker.
   Content is fetched only on an explicit "get" (never in the listing) and
   downloaded client-side as a Blob — the list/put responses never carry
   plaintext, mirroring the router's own no-leak contract. */
export function VaultPanel() {
  const { d, e, loading, reload } = useApi('/api/vault');
  const index = useApi('/api/os/status');
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) index.reload(); }, 4000);
    return () => window.clearInterval(timer);
  }, [index.reload]);
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState('');
  async function reindex() {
    setSyncing(true); setSyncError('');
    try {
      await apiPost('/api/os/brain/reindex', {});
      index.reload();
    } catch {
      setSyncError('Could not update the index.');
    } finally { setSyncing(false); }
  }
  const items = arr(d, 'items');
  const stats = (d && d.stats) || {};
  const [name, setName] = useState('');
  const [text, setText] = useState('');
  const [file, setFile] = useState(null);
  const [note, setNote] = useState('');
  const [vaultQuery, setVaultQuery] = useState('');
  const [vaultHits, setVaultHits] = useState<any[]>([]);
  const [searchingVault, setSearchingVault] = useState(false);
  const [vaultSearchErr, setVaultSearchErr] = useState('');
  const [openedNote, setOpenedNote] = useState<any>(null);
  const [capTitle, setCapTitle] = useState('');
  const [capBody, setCapBody] = useState('');
  const [capLinks, setCapLinks] = useState('');
  const [capSaving, setCapSaving] = useState(false);
  const [capStatus, setCapStatus] = useState('');
  const [capturedRelPath, setCapturedRelPath] = useState('');

  async function searchObsidian() {
    const q = vaultQuery.trim();
    if (!q) return;
    setSearchingVault(true); setVaultSearchErr(''); setOpenedNote(null);
    try {
      const res: any = await apiGet('/api/os/brain/retrieve?q=' + encodeURIComponent(q));
      setVaultHits(Array.isArray(res?.attachments) ? res.attachments : []);
    } catch {
      setVaultHits([]);
      setVaultSearchErr('Could not search the Obsidian vault.');
    } finally { setSearchingVault(false); }
  }

  async function inspectNote(relPath: string) {
    setVaultSearchErr('');
    try {
      const q = vaultQuery.trim();
      const params = 'relPath=' + encodeURIComponent(relPath) + (q ? '&q=' + encodeURIComponent(q) : '');
      const res: any = await apiGet('/api/os/brain/note?' + params);
      if (res && res.ok !== false) setOpenedNote({ relPath, ...res });
      else setVaultSearchErr(res?.error || 'Could not open note.');
    } catch {
      setVaultSearchErr('Could not open note.');
    }
  }

  async function captureInbox() {
    if (!capTitle.trim() && !capBody.trim()) return;
    setCapSaving(true); setCapStatus('');
    try {
      const links = capLinks.split(',').map((s) => s.trim()).filter(Boolean);
      const res: any = await apiPost('/api/os/brain/capture', {
        title: capTitle.trim(),
        content: capBody,
        links,
      });
      if (res?.pending === true) {
        setCapturedRelPath('');
        setCapStatus('Not saved yet: it waits for your approval in Memory → Long-Term Memory.');
        setCapTitle(''); setCapBody(''); setCapLinks('');
      } else if (res && res.ok !== false) {
        setCapStatus(`Saved ${res.relPath || 'note'}`);
        setCapturedRelPath(res.relPath || '');
        setCapTitle(''); setCapBody(''); setCapLinks('');
        index.reload();
      } else {
        setCapturedRelPath('');
        setCapStatus(res?.error || 'Could not capture note.');
      }
    } catch (err: any) {
      setCapStatus(typeof err?.body?.error === 'string' ? err.body.error : 'Could not capture note.');
    } finally { setCapSaving(false); }
  }

  const putB64 = (dataB64, itemName, kind) => act('/api/vault', { name: itemName, kind, data_base64: dataB64 }, () => { setNote('stored'); reload(); });
  const storeText = () => {
    if (!text.trim()) return;
    putB64(btoa(unescape(encodeURIComponent(text))), name || 'note', 'note');
    setText(''); setName('');
  };
  const storeFile = () => {
    if (!file) return;
    readBase64(file).then((data) => { putB64(data, file.name, 'file'); setFile(null); },
      (err) => setNote(`not stored · ${err.message}`));
  };
  const download = (id, itemName) => {
    apiGet('/api/vault/' + encodeURIComponent(id)).then((r: any) => {
      if (!r || !r.data_base64) { setNote('fetch failed'); return; }
      const bin = atob(r.data_base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const url = URL.createObjectURL(new Blob([bytes]));
      const a = document.createElement('a');
      a.href = url; a.download = itemName || id;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
    }).catch(() => setNote('fetch failed'));
  };
  const del = (id) => apiDelete('/api/vault/' + encodeURIComponent(id)).then(reload).catch(() => {});

  return (
    <><Card title="OBSIDIAN" live={asLive(index.d, index.d?.vaultAvailable)} onReload={index.reload}>
      <State e={index.e} loading={index.loading} n={index.d ? 1 : 0}/>
      {index.d && <div>
        <p>{index.d.vaultAvailable ? `${index.d.vaultPath} · ${index.d.indexReady === false ? 'index unavailable' : index.d.indexedNotes + ' indexed notes'}` : 'Vault disconnected'}</p>
        <p>{Array.isArray(index.d.excludedZones) ? index.d.excludedZones.length : index.d.excludedZones || 0} excluded zones · {index.d.skippedHardlinks || 0} hard links skipped</p>
        <p>{index.d.lastIndexedAt ? `Last indexed ${index.d.lastIndexedAt}` : 'Awaiting first index'} · Memory Copilot {index.d.copilotConnected ? 'connected' : 'offline'}</p>
        {index.d.secondBrain && <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          Local MCP {index.d.secondBrain.mcpConfigured ? 'ready' : 'unset'} · AI KB FTS {index.d.secondBrain.aiKbConfigured ? 'ready' : 'unset'}
        </p>}
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
          {index.d.vaultAvailable && <button className="tool-btn" disabled={syncing} onClick={reindex}>{syncing ? 'Indexing…' : 'Reindex vault'}</button>}
          <a className="tool-btn" href={internalLink('/os/')}>Open /os/</a>
        </div>
        {syncError && <p role="alert">{syncError}</p>}
      </div>}
    </Card><Card title="SECOND BRAIN · NOTES & INBOX" live={asLive(index.d, index.d?.vaultAvailable)} onReload={index.reload}>
      {!index.d?.vaultAvailable ? (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>Connect an Obsidian vault (`NERVA_OS_VAULT_PATH`) to search notes or capture into your inbox.</div>
      ) : (
        <>
          <div style={{ display: 'flex', gap: 6 }}>
            <input value={vaultQuery} onChange={(ev) => setVaultQuery(ev.target.value)} placeholder="Search vault notes…" style={{ ...inpS, flex: 1 }} />
            <button className="tool-btn" disabled={searchingVault || !vaultQuery.trim()} onClick={searchObsidian}>{searchingVault ? 'Searching…' : 'Search vault'}</button>
          </div>
          {vaultSearchErr && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 6 }}>{vaultSearchErr}</div>}
          {vaultHits.map((hit, idx) => (
            <Row key={`${hit.name || 'hit'}-${idx}`}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ color: 'var(--accent-light)', fontSize: 'var(--n-fs-meta)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{hit.name}</div>
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{hit.text}</div>
              </div>
              <button className="tool-btn" onClick={() => inspectNote(hit.name)}>Inspect note</button>
              {hit.name && <a className="tool-btn" href={internalLink('/os/?note=' + encodeURIComponent(hit.name))}>Open in 3D</a>}
            </Row>
          ))}
          {openedNote && (
            <div style={{ marginTop: 8, padding: 8, border: '1px solid var(--line)', borderRadius: 4 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                <div style={{ fontWeight: 600 }}>{openedNote.title || openedNote.relPath}</div>
                {openedNote.relPath && (
                  <a className="tool-btn" href={internalLink('/os/?note=' + encodeURIComponent(openedNote.relPath))}>Focus in 3D</a>
                )}
              </div>
              {Array.isArray(openedNote.tags) && openedNote.tags.length > 0 && (
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 2 }}>Tags: {openedNote.tags.join(', ')}</div>
              )}
              {Array.isArray(openedNote.wikilinks) && openedNote.wikilinks.length > 0 && (
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 2 }}>Links: {openedNote.wikilinks.join(', ')}</div>
              )}
              <pre style={{ whiteSpace: 'pre-wrap', fontSize: 'var(--n-fs-meta)', marginTop: 6, maxHeight: 180, overflow: 'auto' }}>{openedNote.body}</pre>
            </div>
          )}
          <div style={{ marginTop: 10 }}>
            <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>
              {index.d.captureTarget ? `Inbox target: ${index.d.inboxFolder || 'configured'}` : (index.d.captureUnavailableReason || 'Configure an existing allowed vault inbox, then refresh.')}
            </div>
            <input value={capTitle} onChange={(ev) => setCapTitle(ev.target.value)} placeholder="Note title" disabled={!index.d.captureTarget} style={{ ...inpS, width: '100%', marginBottom: 6 }} />
            <textarea value={capBody} onChange={(ev) => setCapBody(ev.target.value)} placeholder="Markdown note for vault inbox…" disabled={!index.d.captureTarget} style={{ ...taS, minHeight: 50 }} />
            <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
              <input value={capLinks} onChange={(ev) => setCapLinks(ev.target.value)} placeholder="Wikilinks (comma-separated)" disabled={!index.d.captureTarget} style={{ ...inpS, flex: 1 }} />
              <button className="tool-btn" disabled={!index.d.captureTarget || capSaving || (!capTitle.trim() && !capBody.trim())} onClick={captureInbox}>
                {capSaving ? 'Capturing…' : 'Capture to inbox'}
              </button>
            </div>
            {capStatus && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
                <span>{capStatus}</span>
                {capturedRelPath && (
                  <a className="tool-btn" href={internalLink('/os/?note=' + encodeURIComponent(capturedRelPath))}>View in 3D</a>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </Card><Card title="VAULT" live={asLive(d)} sub={d ? `${stats.items || 0} items · ${Math.round((stats.bytes || 0) / 1024)} KB` : null} onReload={reload}>
      <State e={e} loading={loading} n={items.length} />
      {items.slice(0, 10).map((it) => (
        <Row key={it.id}>
          <span style={{ color: 'var(--accent-light)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{it.name || it.id}</span>
          <Tag>{it.kind}</Tag>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{it.bytes}B</span>
          <button className="tool-btn" onClick={() => download(it.id, it.name)}>get</button>
          <button className="tool-btn" onClick={() => del(it.id)}>del</button>
        </Row>
      ))}
      <textarea value={text} onChange={(ev) => setText(ev.target.value)} placeholder="text to encrypt and store…" style={{ ...taS, marginTop: 6, minHeight: 50 }} />
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="name" style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" disabled={!text.trim()} onClick={storeText}>store text</button>
      </div>
      <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center' }}>
        <input type="file" onChange={(ev) => setFile(ev.target.files && ev.target.files[0])} style={{ fontSize: 'var(--n-fs-meta)', flex: 1 }} />
        <button className="tool-btn" disabled={!file} onClick={storeFile}>store file</button>
      </div>
      {note && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{note}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>encrypted at rest · included in your own data export, erased on forget</div>
    </Card></>
  );
}

function ReflectionPanel() {
  const { d, e, loading, reload } = useApi('/api/reflection/status');
  const [out, setOut] = useState(null);
  const run = () => { setOut('running…'); act('/api/reflection/run', {}, (r) => { setOut(r?.ok ? (r.result || 'done') : (r?.error || 'failed')); reload(); }); };
  return <Card title="NIGHTLY REFLECTION" live={asLive(d, d?.enabled)} onReload={reload}>
    <State e={e} loading={loading} n={d ? 1 : 0} />
    {d && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }}>
      <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-label)' }}>enabled</span><span style={{ ...MONO, marginLeft: 'auto', color: d.enabled ? 'var(--green)' : 'var(--ink-2)' }}>{String(!!d.enabled)}</span></Row>
      <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-label)' }}>last run</span><span style={{ ...(d.last_run ? MONO : {}), marginLeft: 'auto', color: 'var(--ink-2)' }}>{d.last_run || 'never'}</span></Row>
    </div>}
    <button className="tool-btn" style={{ marginTop: 6 }} onClick={run}>run now</button>
    {out != null && <Json v={out} max={120} />}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>last 60 turns → entities/relations/lessons → KG (H5.15)</div>
  </Card>;
}

/* ── Trust / Security ───────────────────────────────────── */
export function PairingPanel() {
  const { d, e, loading, reload } = useApi('/api/channels/pairing', true, true);
  const senders = arr(d, 'senders');
  const [code, setCode] = useState('');
  const [bot, setBot] = useState('');
  const [link, setLink] = useState(null);
  const decide = (s, action) => actA('/api/channels/pairing/decide', { channel: s.channel, sender_id: s.sender_id || s.id, action }, reload);
  /* The 60-second path: mint a one-use link and open it on the phone. The token is
     a live credential until it is spent, so it is shown once, never re-fetched,
     and cleared from the screen as soon as the owner revokes or mints again. */
  const mintLink = () => actA('/api/channels/pairing/link',
    { channel: 'telegram', bot_username: bot.trim() || null },
    (r) => { setLink(r); reload(); });
  const revokeLinks = () => actA('/api/channels/pairing/link/revoke', {},
    () => { setLink(null); reload(); });
  /* H154: a flooded inbox in one move — a bulk reject (nobody is blocked, they may
     ask again), admin-guarded and audited server-side, behind a two-step ConfirmAction. */
  const [cleared, setCleared] = useState(null);
  const pendingCount = d?.summary?.pending ?? senders.filter((s) => (s.status || 'pending') === 'pending').length;
  const clearPending = () => {
    // `audited: false` means the server had no audit log to write to (or the write
    // failed) — said on screen, so a cleared inbox never implies a row that is not there.
    actA('/api/channels/pairing/clear-pending', {}, (r) => {
      setCleared(`${r?.cleared ?? 0} pending${r?.audited === false ? ' · not audited' : ''}`); reload(); });
  };
  return <Card title="SENDER PAIRING" live={asLive(d)} sub={d?.summary ? (d.summary.pending ?? senders.length) + ' pending' : senders.length} onReload={reload}>
    <State e={e} loading={loading} n={senders.length} />
    <SenderRows senders={senders} decide={decide} showChannel />
    {pendingCount > 0 && <div style={{ display: 'flex', marginTop: 6 }}>
      <span style={{ marginLeft: 'auto' }}>
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="clear pending" title="drop every pending request at once"
          prompt="nobody is blocked; they can ask again" armedLabel={`drop ${pendingCount} pending`} onConfirm={clearPending} />
      </span>
    </div>}
    {cleared != null && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>cleared {cleared}</div>}
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={code} onChange={(ev) => setCode(ev.target.value)} placeholder="pairing code (empty = clear)" style={{ ...inpS, flex: 1 }} />
      <button className="tool-btn" onClick={() => actA('/api/channels/pairing/code', { code: code || null }, () => { setCode(''); reload(); })}>set code</button>
    </div>
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={bot} onChange={(ev) => setBot(ev.target.value)} placeholder="bot @username (empty: the connected bot)" style={{ ...inpS, flex: 1 }} />
      <button className="tool-btn" title="mint a one-use pairing link" onClick={mintLink}>pair a phone</button>
      {(d?.summary?.deeplinks_outstanding ?? 0) > 0
        && <button className="tool-btn" title="invalidate every outstanding link" onClick={revokeLinks}>revoke links</button>}
    </div>
    {link && <PairLink link={link} />}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>unknown senders are held until you decide (H12.19)</div>
  </Card>;
}
function InjectionScanPanel() {
  const [text, setText] = useState('');
  const [out, setOut] = useState(null);
  const scan = () => act('/api/security/scan-injection', { text }, setOut);
  return <Card title="INJECTION SCAN" live={'live'}>
    <textarea value={text} onChange={(ev) => setText(ev.target.value)} placeholder="paste suspect text — emails, skill output, web content…" style={taS} />
    <button className="tool-btn" style={{ marginTop: 6 }} onClick={scan}>scan</button>
    {out && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 6, color: out.suspicious ? 'var(--red)' : 'var(--green)' }}>
      {out.suspicious ? '⚠ ' + (out.flags || []).length + ' pattern(s): ' + (out.flags || []).join(', ') : '✓ clean — no injection patterns'}
    </div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>prompt-injection detector (H17.1) — same engine as the quarantine gate</div>
  </Card>;
}
function SecretsPanel() {
  const { d, e, loading, reload } = useApi('/api/secrets/broker', true, true);
  const names = arr(d, 'names', 'secrets');
  const [nm, setNm] = useState(''); const [vl, setVl] = useState('');
  const inp = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 5, ...mono, fontSize: 'var(--n-fs-meta)' };
  const [said, setSaid] = useState<Said>(null);
  const store = () => {
    const name = nm.trim();
    if (!name || !vl) { setSaid({ bad: true, text: `not stored · a ${name ? 'value' : 'name'} is needed` }); return; }
    apiPost('/api/secrets/broker', { name, value: vl }, { admin: true })
      .then(() => { setSaid({ text: 'stored ' + name }); setNm((v) => v === nm ? '' : v); setVl((v) => v === vl ? '' : v); reload(); })
      .catch((err) => setSaid({ bad: true, text: notDone('not stored', err, { hide: vl }) }));
  };
  const remove = (name) => apiDelete('/api/secrets/broker/' + encodeURIComponent(name), { admin: true })
    .then(() => { setSaid({ text: name + ' deleted' }); reload(); })
    .catch((err) => setSaid({ bad: true, text: notDone(name + ' not deleted', err) }));
  return <Card title="SECRET BROKER" live={asLive(d)} sub={names.length} onReload={reload}>
    <State e={e} loading={loading} n={names.length} />
    {names.slice(0, 12).map((n, i) => <Row key={i}><span style={mono}>{n.name || n}</span><Btn onClick={() => remove(n.name || n)}>✕</Btn></Row>)}
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={nm} onChange={(ev) => setNm(ev.target.value)} placeholder="NAME" style={{ ...inp, flex: '0 0 38%' }} />
      <input value={vl} onChange={(ev) => setVl(ev.target.value)} placeholder="value" type="password" autoComplete="new-password" style={{ ...inp, flex: 1 }} />
      <button className="tool-btn" onClick={store}>store</button>
    </div>
    <SaidLine said={said} />
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>just-in-time {'{{secret:NAME}}'} injection at approval time. A key in .env and a credential setting may be written as {'{{secret:NAME}}'} too: it is read here each time it is used.</div>
  </Card>;
}
export function KillSwitchPanel() {
  const { d, e, loading, reload } = useApi('/api/security/kill-switch');
  // The other stop, which this switch does not lift: what the hub starts by itself (`nerva estop`).
  const estop = useApi('/api/ops/estop').d;
  const known = !e && isKillSwitchState(d);
  const globalHalted = known && d.global;
  const halted = known && (d.global || d.any_halted);
  // Whether we actually READ the state. Without this, `halted` is false while the
  // status is still in flight or the read failed outright, and the row below
  // rendered a green "ARMED · operational" — telling the operator the safety
  // system is fine on the strength of a request that never came back. For a
  // kill-switch that is the worst possible default.
  // A halt that silently fails is worse than no button: the operator believes the system
  // is stopped. Always re-read state after the attempt, and say so loudly if it was refused.
  const [actErr, setActErr] = useState('');
  const toggle = () => {
    setActErr('');
    actA('/api/security/kill-switch', { engage: !globalHalted, scope: 'global', reason: 'hud' },
      reload,
      (err) => { setActErr(String(err?.message || err || 'request failed')); reload(); });
  };
  return <Card title="KILL-SWITCH" live={asLive(known ? d : null)} onReload={reload}>
    <State e={e} loading={loading} n={known ? 1 : 0} />
    <Row><span style={{ color: !known ? 'var(--amber)' : halted ? 'var(--red)' : 'var(--green)' }}>
      {!known ? 'UNKNOWN · could not read kill-switch state'
        : globalHalted ? 'ENGAGED · all agents halted'
        : halted ? `ENGAGED · ${d.halted_count} scoped halt${d.halted_count === 1 ? '' : 's'} active`
        : 'ARMED · operational'}</span>
      {/* Unknown state still offers global engage=true, the safe direction. H168:
          halting is one click; global disengage keeps its typed confirmation.
          Scoped halts remain independently active after global disengage. */}
      <span style={{ marginLeft: 'auto' }}>
        {globalHalted
          ? <ConfirmAction tier={RISK_TIER.EXTERNAL} label="disengage" phrase="DISENGAGE"
              prompt="type DISENGAGE to release the global halt; scoped halts may remain:" onConfirm={toggle} />
          : <ConfirmAction tier={RISK_TIER.READ_ONLY} label="HALT ALL" onConfirm={toggle} />}
      </span></Row>
    {halted && <HaltedScopes key={`${d.global}${d.halted_count}`} />}
    {estop?.engaged === true && <Row><span role="note" style={{ ...noteS, color: 'var(--red)' }}>
      The emergency stop is on too: no new work starts by itself. This switch does not lift it. Lift it with /resume in a chat or `nerva estop resume`.
    </span></Row>}
    {actErr && <Row><span role="alert" style={{ ...noteS, color: 'var(--red)' }}>
      {globalHalted ? 'DISENGAGE' : 'HALT'} REFUSED · {actErr} · the switch did NOT change state
    </span></Row>}
  </Card>;
}
/* HUD-v3 (0.42 Security Skills pack) — browse the curated, offline ATT&CK knowledge.
   The pack (frameworks/tactics/techniques, all read-only + clearly curated) had no UI;
   this is a Trust-surface knowledge browser: ATT&CK tactics, each expandable to its
   curated techniques. Read-only, user-guarded; nothing is fabricated (the pack carries
   its own DISCLAIMER + SOURCES). */
export function SecuritySkillsPanel() {
  const { d, e, loading, reload } = useApi('/api/security-skills/tactics');
  const tactics = arr(d, 'tactics');
  const [open, setOpen] = useState(null);   // expanded tactic id
  const [techs, setTechs] = useState([]);
  const toggle = (tid) => {
    if (open === tid) { setOpen(null); return; }
    setOpen(tid); setTechs([]);
    apiGet('/api/security-skills/techniques?tactic=' + encodeURIComponent(tid))
      .then((r) => setTechs(arr(r, 'techniques'))).catch(() => setTechs([]));
  };
  return (
    <Card title="SECURITY SKILLS" live={asLive(d)} sub={d ? `${tactics.length} ATT&CK tactics` : null} onReload={reload}>
      <State e={e} loading={loading} n={tactics.length} />
      {tactics.slice(0, 14).map((t, i) => (
        <div key={t.id ?? i}>
          <Row>
            <span style={{ ...noteS, color: 'var(--ink-2)', cursor: 'pointer' }} onClick={() => toggle(t.id)}>{t.id} · {t.name}</span>
            <span style={{ marginLeft: 'auto' }}><Tag>{open === t.id ? '▾' : '▸'}</Tag></span>
          </Row>
          {open === t.id && techs.slice(0, 10).map((tech, j) => (
            <div key={tech.id ?? j} style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', padding: '2px 0 2px 14px' }}>{tech.id} · {tech.name}</div>
          ))}
          {open === t.id && techs.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', padding: '2px 0 2px 14px' }}>no curated techniques for this tactic</div>}
        </div>
      ))}
    </Card>
  );
}
export function CapabilitiesPanel() {
  const [caps, setCaps] = useState('fs.read,memory.write'); const [out, setOut] = useState(null);
  const [issued, setIssued] = useState([]);
  const [checkToken, setCheckToken] = useState(''); const [checkCap, setCheckCap] = useState('memory.write');
  const [checkOut, setCheckOut] = useState(null);
  const issue = () => {
    const parsed = caps.split(',').map((s) => s.trim()).filter(Boolean);
    if (!parsed.length) return;
    actA('/api/security/capabilities/issue', { capabilities: parsed }, (r) => {
      setOut(JSON.stringify(r));
      if (r?.token) {
        setIssued((prev) => [r.token, ...prev.filter((t) => t.id !== r.token.id)].slice(0, 5));
        setCheckToken(r.token.id || '');
        setCheckCap((r.token.capabilities || [checkCap])[0] || checkCap);
      }
    });
  };
  const check = () => {
    const token = checkToken.trim(); const cap = checkCap.trim();
    if (!token || !cap) return;
    apiGet('/api/security/capabilities/check?token=' + encodeURIComponent(token) + '&capability=' + encodeURIComponent(cap))
      .then(setCheckOut)
      .catch((err) => setCheckOut({ allowed: false, reason: err?.message || 'check failed' }));
  };
  return <Card title="CAPABILITY TOKENS" live={'live'}>
    <input value={caps} onChange={(e) => setCaps(e.target.value)} placeholder="capabilities csv" style={{ width: '100%', background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 6, ...mono }} />
    <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
      <button className="tool-btn" onClick={issue}>issue</button>
    </div>
    {issued.length > 0 && <div style={{ marginTop: 8 }}>
      <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>RECENT GRANTS</div>
      {issued.map((t, i) => <Row key={t.id || i}>
        <span style={{ ...mono, color: 'var(--ink-2)' }}>{t.id}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          {(t.capabilities || []).map((c) => <Tag key={c} c="var(--accent-light)">{c}</Tag>)}
        </span>
      </Row>)}
    </div>}
    <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
      <input value={checkToken} onChange={(e) => setCheckToken(e.target.value)} placeholder="token id" style={{ ...inpS, ...MONO, flex: 1, minWidth: 120 }} />
      <input value={checkCap} onChange={(e) => setCheckCap(e.target.value)} placeholder="capability to check" style={{ ...inpS, flex: 1, minWidth: 120 }} />
      <button className="tool-btn" onClick={check}>check</button>
    </div>
    {checkOut && <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6 }}>
      <Tag c={checkOut.allowed ? 'var(--green)' : 'var(--red)'}>{checkOut.allowed ? 'allowed' : 'blocked'}</Tag>
      <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{checkOut.reason || 'token grants capability'}</span>
    </div>}
    {out && <pre style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', whiteSpace: 'pre-wrap', marginTop: 6 }}>{out.slice(0, 200)}</pre>}
  </Card>;
}

export function KernelMetricsPanel() {
  const { d, e, loading, reload } = useApi('/api/metrics/kernel');
  const v = (d && d.by_verdict) || {};
  const denials = (d && d.recent_denials) || [];
  const around = d?.ungoverned_actions || 0;
  const evidence = d?.evidence;
  const onOff = (label, on) => <Tag c={on ? 'var(--green)' : 'var(--amber)'}>{`${label} ${on ? 'on' : 'off'}`}</Tag>;
  return (
    <Card title="ACTION KERNEL" live={asLive(d, d?.enabled ?? d?.total > 0)} sub={d ? `${d.total} decisions` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? d.total : 0} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>verdicts</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--green)">{v.grant || 0} grant</Tag>
            <Tag c="var(--amber)">{v.queue || 0} queue</Tag>
            <Tag c={(v.deny || 0) > 0 ? 'var(--red)' : 'var(--ink-2)'}>{v.deny || 0} deny</Tag>
          </span>
        </Row>
      )}
      {d && d.enabled !== undefined && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>switches</span>
          <span style={{ marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', gap: 5, alignItems: 'center' }}>
            {onOff('kernel', d.enabled)}
            {onOff('unified API', d.unified_action_api)}
            <Tag c={around > 0 ? 'var(--red)' : 'var(--ink-2)'}>{`${around} around the kernel`}</Tag>
          </span>
        </Row>
      )}
      {Object.entries(d?.ungoverned_by_kind || {}).map(([kind, count]) => (
        <Row key={kind}>
          <span style={{ ...mono, color: 'var(--red)' }}>{kind}</span>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{`ran without a kernel decision: ${count}`}</span>
        </Row>
      ))}
      {evidence && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>evidence</span>
          <span style={{ marginLeft: 'auto' }}>
            <Tag c={evidence.ready ? 'var(--green)' : 'var(--ink-2)'}>{`${evidence.run} of ${evidence.needed} days in a row`}</Tag>
          </span>
        </Row>
      )}
      {evidence?.unreviewed > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
          {`${evidence.unreviewed} denials not reviewed: nerva kernel evidence`}
        </div>
      )}
      {denials.map((dn, i) => (
        <Row key={i}>
          <span style={{ ...mono, color: 'var(--red)' }}>{dn.kind}</span>
          <span style={{ minWidth: 0, overflowWrap: 'anywhere', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{dn.reason}</span>
        </Row>
      ))}
      {d && d.total === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>empty until JARVIS_ACTION_KERNEL is on</div>}
    </Card>
  );
}
/* HUD-v3 B3 / H27.8 — Capability Registry board. Reads the canonical user-facing registry
   (GET /api/capabilities): the SEAM→WIRED→VERIFIED→GA ladder. Honesty contract —
   nothing is VERIFIED until a green reality-harness promotes it, so `harness_pending`
   renders "wired, not yet proven" rather than implying verification we can't back. */
export function ReadinessPanel() {
  const { d, e, loading, reload } = useApi('/api/capabilities');
  const bs = (d && d.by_state) || {};
  const caps = (d && d.capabilities) || [];
  const pending = d && d.harness_pending;
  const stateColor = (s) => (s === 'verified' || s === 'ga') ? 'var(--green)' : s === 'wired' ? 'var(--accent-light)' : 'var(--ink-2)';
  return (
    <Card title="VERIFICATION FABRIC" live={asLive(d)} sub={d ? `${d.total} capabilities` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? d.total : 0} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>readiness</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--ink-2)">{bs.seam || 0} seam</Tag>
            <Tag c="var(--accent-light)">{bs.wired || 0} wired</Tag>
            <Tag c={(bs.verified || 0) > 0 ? 'var(--green)' : 'var(--ink-2)'}>{bs.verified || 0} verified</Tag>
            <Tag c={(bs.ga || 0) > 0 ? 'var(--green)' : 'var(--ink-2)'}>{bs.ga || 0} ga</Tag>
          </span>
        </Row>
      )}
      {pending && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>harness pending · wired, not yet proven — nothing is VERIFIED until a green reality-harness promotes it</div>}
      {caps.slice(0, 8).map((c, i) => {
        const confidence = typeof c.confidence === 'number'
          ? Math.round(Math.max(0, Math.min(1, c.confidence)) * 100) + '%' : '—';
        const supports = Array.isArray(c.supports) && c.supports.length
          ? c.supports.slice(0, 3).join(' · ') : '—';
        return <div key={i} style={{ padding: '5px 0', borderBottom: '1px solid var(--panel-line)' }}>
          <div style={{ display: 'flex', gap: 5, alignItems: 'center' }}>
            <span style={{ ...mono, color: 'var(--ink-2)' }}>{c.id}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
              <Tag c={c.risk === 'irreversible_or_money' ? 'var(--red)' : c.risk === 'sensitive' ? 'var(--amber)' : 'var(--ink-2)'}>{c.risk || 'read_only'}</Tag>
              <Tag c={stateColor(c.state)}>{c.state}</Tag>
              <Tag c={Number(c.confidence) > 0 ? 'var(--green)' : 'var(--ink-2)'}>{confidence}</Tag>
            </span>
          </div>
          <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 3 }}>{supports}</div>
        </div>;
      })}
    </Card>
  );
}
export function LoopBreakerPanel() {
  const { d, e, loading, reload } = useApi('/api/security/loop-breaker');
  const tripped = d?.tripped;
  return (
    <Card title="LOOP BREAKER" live={asLive(d)} sub={d ? (tripped ? 'TRIPPED' : 'closed') : null} onReload={reload}>
      <State e={e} loading={loading} n={1} />
      {d && (
        <Row>
          <span style={{ color: tripped ? 'var(--red)' : 'var(--green)' }}>{tripped ? 'OPEN · runaway halted' : 'closed · normal'}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag>{d.max_repeats}/{d.window_seconds}s</Tag>
            {tripped && <button className="tool-btn" onClick={() => actA('/api/security/loop-breaker/reset', {}, reload)}>reset</button>}
          </span>
        </Row>
      )}
    </Card>
  );
}

/* HUD-v3 C6 (governance + posture half; loop-breaker already shipped). Two read-only
   Trust panels surfacing the security scorecard + packaged posture — neither had a
   control surface. Honesty: every number is the real suite/registry result. */
export function GovernancePanel() {
  const { d, e, loading, reload } = useApi('/api/security/governance');  // open (public scorecard)
  const suites = d ? [['injection', d.injection], ['harm', d.harm], ['owasp', d.owasp]].filter((x) => x[1]) : [];
  const pct = (s) => s && typeof s.score === 'number' ? Math.round(s.score * 100) + '%' : '—';
  return (
    <Card title="GOVERNANCE SCORECARD" live={asLive(d)} sub={d ? (d.pass ? 'gate: pass' : 'gate: FAIL') : null} onReload={reload}>
      <State e={e} loading={loading} n={suites.length} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>overall</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={d.pass ? 'var(--green)' : 'var(--red)'}>{typeof d.overall_score === 'number' ? Math.round(d.overall_score * 100) + '%' : '—'}</Tag>
            <Tag>≥ {typeof d.threshold === 'number' ? Math.round(d.threshold * 100) + '%' : '—'}</Tag>
          </span>
        </Row>
      )}
      {suites.map((x) => (
        <Row key={x[0]}>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-label)', color: 'var(--ink-2)' }}>{x[0]}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={(x[1].passed === x[1].n) ? 'var(--green)' : 'var(--amber)'}>{x[1].passed}/{x[1].n}</Tag>
            <Tag>{pct(x[1])}</Tag>
          </span>
        </Row>
      ))}
    </Card>
  );
}
export function PosturePanel() {
  const { d, e, loading, reload } = useApi('/api/security/posture', true, true);  // admin-guarded
  const sec = (d && d.secrets) || {};
  const sk = (d && d.skills) || {};
  const sb = (d && d.sandbox) || {};
  return (
    <Card title="SECURITY POSTURE" live={asLive(d)} sub={d && d.guardrails ? `guardrails: ${d.guardrails.mode}` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>secrets at rest</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              {/* Three states. `encrypted_at_rest` is null when the secret store
                  could not be opened — rendering that as "plain" would be its own
                  false claim (we do not know the secrets are in plaintext, we know
                  we could not look). It used to be neither: the endpoint returned a
                  hardcoded `true`, so this tag was always green. */}
              <Tag c={sec.encrypted_at_rest == null ? 'var(--amber)'
                      : sec.encrypted_at_rest ? 'var(--green)' : 'var(--red)'}>
                {sec.encrypted_at_rest == null ? 'unknown'
                  : sec.encrypted_at_rest ? 'encrypted' : 'plain'}
              </Tag>
              <Tag>{sec.backend || '—'}</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>skill signing</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={sk.require_signed ? 'var(--green)' : 'var(--ink-2)'}>{sk.require_signed ? 'required' : 'optional'}</Tag>
              <Tag c={(sk.untrusted ?? 0) > 0 ? 'var(--amber)' : 'var(--green)'}>{sk.trusted ?? 0}/{sk.total ?? 0} trusted</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>sandbox</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={sb.isolated ? 'var(--green)' : 'var(--amber)'}>{sb.isolated ? 'isolated' : 'host'}</Tag>
              {sb.docker_available && <Tag>docker</Tag>}
            </span>
          </Row>
          <GuardrailActivity />
          <ReleaseAdvisories value={d.advisories} reload={reload} />
          <DataHandling value={d.data_handling} reload={reload} />
          <CredentialShares value={d.credential_shares} reload={reload} />
        </>
      )}
      {/* H165 — each switch above has a price; the flags doc names it. */}
      <Row><a href={docHref('flags')} style={noteS}>what flipping a flag costs ↗</a></Row>
    </Card>
  );
}

/* DRA-36 (H17.4) — the transparency-anchor half of the tamper-evidence story. The Trust
   Center already renders the sibling `/api/security/audit/verify` badge, but
   `GET /api/security/audit/anchors` and `POST /api/security/audit/anchor` had no caller in
   any client: the receipts that let the audit chain be checked from OUTSIDE the process
   existed only as a file on disk.

   Honesty contract: `TransparencyAnchor.verify()` returns ok:true over an EMPTY log (zero
   rows chain trivially), so an empty anchor log renders "nothing anchored yet" and the amber
   SEED chip — never a green verified chain. "Nothing to check" is not "checked". */
export function AuditAnchorsPanel() {
  const { d, e, loading, reload } = useApi('/api/security/audit/anchors');  // user-guarded read
  const anchors = arr(d, 'anchors');
  const v = (d && d.verify) || {};
  const n = v.n ?? anchors.length;
  const [note, setNote] = useState(null);
  const short = (h) => (h ? String(h).slice(0, 12) : '—');
  const when = (ts) => {
    const t = Number(ts);
    if (!Number.isFinite(t) || t <= 0) return '—';
    return showDateTime(t * 1000) || '—';
  };
  return (
    <Card title="AUDIT ANCHORS" live={asLive(d, n > 0)} sub={d ? `${n} receipt(s)` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>chain</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              {n === 0
                ? <Tag c="var(--ink-2)">nothing anchored yet</Tag>
                : v.ok === false
                  ? <Tag c="var(--red)">chain broken @ #{v.bad_seq ?? '?'}</Tag>
                  : <Tag c="var(--green)">anchor chain intact · {n} receipt(s)</Tag>}
            </span>
          </Row>
          {anchors.slice(0, 10).map((a, i) => (
            <Row key={a.anchor_hash || i}>
              <span style={{ ...mono, color: 'var(--accent-light)' }}>#{a.seq}</span>
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{when(a.ts)}</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                <Tag>{a.source || '—'}</Tag>
                <Tag>root {short(a.root)}</Tag>
                <Tag>anchor {short(a.anchor_hash)}</Tag>
              </span>
            </Row>
          ))}
          <Row>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>anchor the current chain head into the transparency log</span>
            <button
              className="tool-btn" style={{ marginLeft: 'auto' }} title="anchor now (admin)"
              onClick={() => actA('/api/security/audit/anchor', {},
                (r) => { setNote(`anchored · receipt #${(r && r.receipt && r.receipt.seq) ?? '?'}`); reload(); },
                (err) => setNote(`refused · ${err?.message || 'anchor failed'}`))}
            >anchor now</button>
          </Row>
          {note && <div role="alert" style={{ ...noteS, marginTop: 6, color: opensWith(note, 'refused') ? 'var(--red)' : 'var(--green)' }}>{note}</div>}
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
            Receipts are hash-linked, so a rewritten anchor log is detectable — but the log is
            local: anchoring pins ordering, it does not publish to a third party (H17.4).
          </div>
        </>
      )}
    </Card>
  );
}

/* Self-Improvement dashboard — read-only aggregation of subsystems that already
   exist (error diagnostics, the resource/service Observer, the per-turn learning loop,
   H32 Capability Acquisition, H33 Ambient Intelligence, the Proactive Technology Scout), plus a
   one-button convenience toggle for the documented enable-bundle (each flag it
   flips already exists and is individually admin-settable; see
   docs/OWNER_TASKS.md). Admin-guarded like PosturePanel — the aggregation can
   surface internal diagnostic detail. */
export function SelfImprovementPanel() {
  const { d, e, loading, reload } = useApi('/api/self-improvement/status', true, true);  // admin-guarded
  const errors = (d && d.errors) || {};
  const observer = (d && d.observer) || {};
  const acquisition = (d && d.acquisition) || {};
  const ambient = (d && d.ambient) || {};
  const techScout = (d && d.tech_scout) || {};
  const cognition = (d && d.cognition) || {};
  const allOn = observer.enabled && cognition.enabled && cognition.review_enabled
    && acquisition.enabled && ambient.enabled && techScout.enabled;
  return (
    <Card title="SELF-IMPROVEMENT" live={asLive(d)} sub={d ? `${errors.active_groups ?? 0} active error group(s)` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>errors (48h)</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={(errors.active_groups ?? 0) > 0 ? 'var(--amber)' : 'var(--green)'}>{errors.active_groups ?? 0} groups</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>observer</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={observer.enabled ? 'var(--green)' : 'var(--ink-2)'}>{observer.enabled ? 'on' : 'off'}</Tag>
              <Tag>{(observer.unhealthy || []).length} unhealthy</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>learning loop</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={cognition.review_enabled ? 'var(--green)' : 'var(--ink-2)'}>{cognition.review_enabled ? 'on' : 'off'}</Tag>
              {cognition.available ? <Tag>{reviewsToday(cognition.reviews_today, cognition.daily_budget)}</Tag>
                : <Tag c="var(--amber)">unavailable</Tag>}
            </span>
          </Row>
          {cognition.available && <LearningNote enabled={cognition.enabled} reviewEnabled={cognition.review_enabled}
            outcome={cognition.last_review} lastReviewAt={cognition.last_review_at} />}
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>capability acquisition</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={acquisition.enabled ? 'var(--green)' : 'var(--ink-2)'}>{acquisition.enabled ? 'on' : 'off'}</Tag>
              <Tag>{acquisition.status || '—'}</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>ambient monitors</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={ambient.enabled ? 'var(--green)' : 'var(--ink-2)'}>{ambient.enabled ? 'on' : 'off'}</Tag>
              <Tag>{ambient.monitors ?? 0} monitor(s)</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>tech scout</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={techScout.enabled ? 'var(--green)' : 'var(--ink-2)'}>{techScout.enabled ? 'on' : 'off'}</Tag>
              <Tag>{techScout.last_run ? 'ran' : 'never run'}</Tag>
            </span>
          </Row>
          {!allOn && (
            <Row><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>flip the documented owner opt-ins</span>
              <Btn onClick={() => actA('/api/self-improvement/enable', {}, reload)}>enable bundle</Btn></Row>
          )}
        </>
      )}
    </Card>
  );
}

/* DRA-17 — CDX-8: the owner-approval gate for LLM-authored skill code was backend-only.
   `GET /api/skills/pending` + `POST /api/skills/{name}/approve` (both admin) shipped with no
   client caller at all, so the tail of the self-improvement loop terminated in a directory
   nobody could see. A quarantined skill IS registered — visible and reviewable — but
   `loader.py` never exec's its module in-process while `PENDING_REVIEW` exists, so nothing
   here is running code; approving is what promotes it.

   H331 completes the gate. "review" opens the skill's whole content before any decision
   (`GET /api/skills/pending/{name}`: SKILL.md, the code, every other file, the quarantine
   note and the code-guidance findings), ✕ discards it (`POST /api/skills/{name}/discard`:
   the folder leaves the skills tree for an archive, never loaded again), and the checkboxes
   decide several pending skills, skill-change proposals and skill batches in one move
   (`POST /api/skills/review/bulk`), each item reporting its own outcome. Sits beside
   SELF-IMPROVEMENT rather than the marketplace panels — the marketplace has its own
   `review_status` path for third-party skills, and merging the two surfaces would imply
   they share a mechanism they do not. */
const reviewKey = (kind, id) => `${kind}:${id}`;
const linkedPendingSkill = () => new URLSearchParams(window.location.hash.slice(1)).get('skill');
const linkedSkillProposal = () => new URLSearchParams(window.location.hash.slice(1)).get('proposal');

function PendingSkillDetail({ name, onReviewed, onChanged }) {
  const { d, e, loading, reload } = useApi(`/api/skills/pending/${encodeURIComponent(name)}`, true, true);
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState<string[] | null>(null);
  React.useEffect(() => {
    // H417: while the owner's words are not saved, the text they replace cannot be approved.
    if (!e && !loading && typeof d?.fingerprint === 'string') onReviewed(name, editing ? '' : d.fingerprint);
    else if (loading) onReviewed(name, '');
  }, [d, e, loading, name, onReviewed, editing]);
  const files = arr(d, 'files');
  const warnings = arr(d, 'warnings');
  return (
    <div data-testid={`pending-detail-${name}`} style={{ padding: '4px 0 8px 18px', borderBottom: '1px solid var(--panel-line)' }}>
      <State e={e} loading={loading} n={d ? files.length : undefined} />
      {d && editableWords(d.words) && (editing
        ? <PendingSkillEdit name={name} words={d.words} fingerprint={d.fingerprint} onStale={reload} onClose={() => setEditing(false)}
          onSaved={(advice) => { setSaved(advice); setEditing(false); reload(); onChanged(); }} />
        : <button className="tool-btn" title="change its description and steps before you approve it" aria-label={`edit ${name}`}
          disabled={loading} onClick={() => { setSaved(null); setEditing(true); }}>edit</button>)}
      {saved && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        saved. Read it below; it still waits for your approval.
        {saved.length > 0 && <ul style={{ margin: '2px 0 0' }}>{saved.map((line) => <li key={line}>{line}</li>)}</ul>}
      </div>}
      {d && d.review_note && <Json v={d.review_note} max={80} />}
      {warnings.length > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>
          {warnings.length} code warning(s): {[...new Set(warnings.map((w) => w.rule))].join(', ')}
        </div>
      )}
      {d && <PackageScan scan={d.scan || {}} />}
      {d && <SkillAsks asks={d.privileges} />}
      {files.map((f) => (
        <div key={f.path} style={{ marginTop: 6 }}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{f.path}</span>
          {f.size != null && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginLeft: 6 }}>{f.size} B</span>}
          {f.truncated && <Tag c="var(--amber)">cut short</Tag>}
          {f.binary && <Tag c="var(--amber)">binary · not shown</Tag>}
          {f.symlink && <Tag c="var(--red)">link · not followed</Tag>}
          {f.unreadable && <Tag c="var(--red)">unreadable</Tag>}
          {typeof f.text === 'string' && <Json v={f.text} max={260} />}
        </div>
      ))}
      {d && d.more_files > 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>{d.more_files} more file(s) not shown</div>}
    </div>
  );
}

export function PendingSkillsPanel() {
  const [reviewHash, setReviewHash] = useState(window.location.hash);
  useEffect(() => {
    const onHash = () => setReviewHash(window.location.hash);
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  return <PendingSkillsPanelBody key={reviewHash} />;
}

function PendingSkillsPanelBody() {
  const linkedProposal = linkedSkillProposal();
  const { d, e, loading, reload } = useApi('/api/skills/pending', true, true);  // admin-guarded
  const props = useApi('/api/skills/proposals' + (linkedProposal ? '?focus=' + encodeURIComponent(linkedProposal) : ''), true, true);
  const bats = useApi('/api/skills/batches', true, true);
  const pending = arr(d, 'pending');
  const proposals = arr(props.d, 'proposals');
  const batches = arr(bats.d, 'batches');
  const ready = d && props.d && bats.d && !e && !props.e && !bats.e
    && !loading && !props.loading && !bats.loading;
  const total = pending.length + proposals.length + batches.length + Math.max(0, Number(props.d?.more) || 0);
  const linkedName = linkedPendingSkill();
  const linked = linkedName && pending.find(skill => skill.name === linkedName);
  const visible = linked ? [linked, ...pending.filter(skill => skill !== linked)] : pending;
  const [open, setOpen] = useState(linkedProposal ? reviewKey('proposal', linkedProposal)
    : linkedName ? reviewKey('skill', linkedName) : '');
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [reviewed, setReviewed] = useState<Record<string, string>>({});
  const [note, setNote] = useState(null);
  const reloadAll = () => { setReviewed({}); reload(); props.reload(); bats.reload(); };
  const recordReview = React.useCallback((name: string, fingerprint: string) =>
    setReviewed((prev) => prev[name] === fingerprint ? prev : { ...prev, [name]: fingerprint }), []);
  const toggle = (key) => setPicked((prev) => {
    const next = new Set<string>(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const failed = (err) => setNote({ bad: true, text: `refused · ${refusalReason(err)}` });
  const discard = (name) => apiPost(`/api/skills/${encodeURIComponent(name)}/discard`, {}, { admin: true })
    .then(() => { setNote({ bad: false, text: `discarded ${name}` }); if (open === reviewKey('skill', name)) setOpen(''); reloadAll(); })
    .catch((err) => { failed(err); return false; });
  const bulk = (approved) => {
    const of = (kind) => [...picked].filter((k) => k.startsWith(kind + ':')).map((k) => k.slice(kind.length + 1));
    const skills = of('skill');
    if (approved && skills.some((name) => !reviewed[name])) {
      setNote({ bad: true, text: 'review every selected skill before approving it' });
      return Promise.resolve(false);
    }
    return apiPost<any>('/api/skills/review/bulk', { approved, skills,
      skill_fingerprints: approved ? Object.fromEntries(skills.map((name) => [name, reviewed[name]])) : {},
      proposals: of('proposal'), batches: of('batch') },
      { admin: true })
      .then((r) => {
        const bad = arr(r, 'results').filter((x) => !x.ok);
        setNote({ bad: bad.length > 0,
          text: `${approved ? 'approved' : 'rejected'} ${r?.decided ?? 0}`
            + (bad.length ? ` · ${bad.length} not decided: ${bad.map((x) => `${x.id} (${x.error})`).join(', ')}` : '') });
        setPicked(new Set());
        reloadAll();
      })
      .catch((err) => { failed(err); return false; });
  };
  const Pick = ({ k, label }) => (
    <input type="checkbox" aria-label={`select ${label}`} checked={picked.has(k)} onChange={() => toggle(k)} />
  );
  return (
    <Card title="SKILLS AND PROCEDURES — PENDING REVIEW" live={ready ? 'live' : undefined}
      sub={ready ? total : null} onReload={reloadAll}>
      {e && <p role="alert">Pending skills could not be read · {e}</p>}
      {props.e && <p role="alert">Skill changes could not be read · {props.e}</p>}
      {bats.e && <p role="alert">Skill batches could not be read · {bats.e}</p>}
      {!ready && !e && !props.e && !bats.e && <p role="status">loading…</p>}
      {ready && total === 0 && <p role="status">nothing yet</p>}
      {linkedProposal && !props.loading && !props.e && props.d && !proposals.some(p => p.id === linkedProposal) &&
        <p role="status">This proposal is no longer awaiting review.</p>}
      {linkedName && Array.isArray(d?.pending) && !linked && !loading && !e && !note &&
        <p role="status">This skill is no longer in the pending list.</p>}
      {visible.slice(0, 10).map(s => (
        <React.Fragment key={s.name}>
          <div className="pending-skill-row">
            <input type="checkbox" aria-label={`select ${s.name}`}
              checked={picked.has(reviewKey('skill', s.name))}
              onChange={() => toggle(reviewKey('skill', s.name))} />
            <div className="pending-skill-summary">
              <strong>{s.name}</strong>
              {s.description && <span>{s.description}</span>}
              <span className="pending-skill-scope">
                <Tag c="var(--amber)">{s.changed_since_approval ? 'changed since you approved it' : s.held ? 'held' : 'quarantined'}</Tag>
                {/* H343 — an installed skill whose files changed, or hold a dangerous line. */}
                {s.held && <span>{s.reason}</span>}
                {arr(s, 'agents').length > 0 && <span>For {arr(s, 'agents').join(', ')}</span>}
              </span>
            </div>
            <div className="pending-skill-actions">
              <button className="tool-btn" title="review — read its full content (SKILL.md and code)"
                aria-expanded={open === reviewKey('skill', s.name)} onClick={() => setOpen(open === reviewKey('skill', s.name) ? '' : reviewKey('skill', s.name))}>{open === reviewKey('skill', s.name) ? 'Hide details' : 'Review'}</button>
              <button
                className="tool-btn"
                title="approve — sign and activate this generated skill"
                disabled={!reviewed[s.name]}
                onClick={() => actA(`/api/skills/${encodeURIComponent(s.name)}/approve`,
                  { expected_fingerprint: reviewed[s.name] },
                  () => { setNote({ bad: false, text: `Approved ${s.name}` }); reloadAll(); }, failed)}
              >Approve</button>
              <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="Discard" title="discard — reject this generated skill"
                ariaLabel={`discard ${s.name}`} armedLabel="discard" prompt="moves it out of the skills tree"
                onConfirm={() => discard(s.name)} />
            </div>
          </div>
          {open === reviewKey('skill', s.name) && <PendingSkillDetail name={s.name} onReviewed={recordReview} onChanged={reload} />}
        </React.Fragment>
      ))}
      {(linkedProposal ? [...proposals].sort((a, b) => Number(b.id === linkedProposal) - Number(a.id === linkedProposal)) : proposals)
        .slice(0, 10).map((p) => (
        <React.Fragment key={`p-${p.id}`}>
          <Row>
            <Pick k={reviewKey('proposal', p.id)} label={`change to ${p.skill}`} />
            <Tag>change</Tag>
            <span style={{ ...mono, color: 'var(--accent-light)' }}>{p.skill}</span>
            {p.drifted && <Tag c="var(--amber)">drifted</Tag>}
            <button className="tool-btn" style={{ marginLeft: 'auto' }} title="diff — the whole proposed change"
              aria-expanded={open === reviewKey('proposal', p.id)}
              onClick={() => setOpen(open === reviewKey('proposal', p.id) ? '' : reviewKey('proposal', p.id))}>diff</button>
          </Row>
          {open === reviewKey('proposal', p.id) && <>
            <Json v={p.diff || ''} max={260} />
            {linkedProposal === p.id && <p>To decide, select the checkbox beside the change. Review all selected items, then approve or reject them below.</p>}
          </>}
        </React.Fragment>
      ))}
      {batches.slice(0, 10).map((b) => (
        <React.Fragment key={`b-${b.id}`}>
          <Row>
            <Pick k={reviewKey('batch', b.id)} label={`batch ${arr(b, 'skills').join(', ')}`} />
            <Tag>batch</Tag>
            <span style={{ ...mono, color: 'var(--accent-light)' }}>{arr(b, 'skills').join(', ')}</span>
            <button className="tool-btn" style={{ marginLeft: 'auto' }} title="diff — every file the batch changes"
              aria-expanded={open === reviewKey('batch', b.id)}
              onClick={() => setOpen(open === reviewKey('batch', b.id) ? '' : reviewKey('batch', b.id))}>diff</button>
          </Row>
          {open === reviewKey('batch', b.id) && <Json v={b.preview ?? []} max={260} />}
        </React.Fragment>
      ))}
      {picked.size > 0 && (
        <div role="group" aria-label="bulk review" style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6 }}>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{picked.size} selected</span>
          <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={`approve ${picked.size}`} title="approve every selected item"
            armedLabel={`approve ${picked.size} selected`} onConfirm={() => bulk(true)} />
          <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={`reject ${picked.size}`} title="reject every selected item"
            armedLabel={`reject ${picked.size} selected`} prompt="discards the skills, closes the changes"
            onConfirm={() => bulk(false)} />
        </div>
      )}
      {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6, color: note.bad ? 'var(--amber)' : 'var(--green)' }}>{note.text}</div>}
      {pending.length > 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        LLM-authored code is never exec&apos;d in-process until approved. Review the files before deciding.
        Leaving a skill here is a safe outcome.
      </div>}
      <ProjectSkills />
    </Card>
  );
}

/* Per-module row for COGNITION. A module answering `available: false` is rendered as
   "unavailable" and never as a zero — "the module is not there" and "the module reports
   nothing yet" are different facts, and collapsing them is how a dead subsystem comes to
   look merely idle. */
const CogModule = ({ label, s, children }: { label: any; s: any; children?: any }) => (
  <Row>
    <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>{label}</span>
    <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
      {s == null ? <Tag>loading…</Tag>
        : s.available === false ? <Tag c="var(--amber)">unavailable</Tag>
        : children}
    </span>
  </Row>
);

/* DRA-15 (H21 cognition cut) — the six user-tier cognition reads
   (/api/cognition/status | honesty | personality | memory | learning | ensemble) shipped
   with no client caller anywhere, so the whole H21 subsystem was a backend with no window.
   This is the window; it is read-only.

   Two deliberate honesty properties. (1) The flags gate cognition BEHAVIOUR, not these
   reads — every registered module reports even while the master flag is off, so the panel
   wears the amber SEED chip when cognition is off rather than pretending the reads are
   meaningless or hiding them. (2) There is no enable button: the cognition flags are admin
   *settings* (`cognition.*`), not a route, so unlike /api/self-improvement/enable there is
   nothing honest to POST here. Sits beside SELF-IMPROVEMENT (the other "what is the
   self-improving half actually doing" read), not beside the /learning bench-promotion
   panel, which is an unrelated mechanism. */
export function CognitionPanel() {
  const st = useApi('/api/cognition/status');
  const hon = useApi('/api/cognition/honesty');
  const per = useApi('/api/cognition/personality');
  const mem = useApi('/api/cognition/memory');
  const lrn = useApi('/api/cognition/learning');
  const ens = useApi('/api/cognition/ensemble');
  const flags = (st.d && st.d.flags) || {};
  const flagKeys = Object.keys(flags);
  const onCount = flagKeys.filter((k) => flags[k]).length;
  const reloadAll = () => { st.reload(); hon.reload(); per.reload(); mem.reload(); lrn.reload(); ens.reload(); };
  const num = (x) => (x == null ? '—' : Number(x).toFixed(2));
  const review = lrn.d && lrn.d.review;
  return (
    <Card
      title="COGNITION (H21)"
      live={asLive(st.d, st.d && st.d.enabled)}
      sub={st.d ? `${onCount}/${flagKeys.length || 6} on` : null}
      onReload={reloadAll}
    >
      <State e={st.e} loading={st.loading} n={st.d ? 1 : 0} />
      {st.d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>master</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={st.d.enabled ? 'var(--green)' : 'var(--ink-2)'}>{st.d.enabled ? 'on' : 'off'}</Tag>
              <Tag>{arr(st.d, 'modules').length} module(s) registered</Tag>
            </span>
          </Row>
          {flagKeys.map((k) => (
            <Row key={k}>
              <span style={{ ...LABEL, fontSize: 'var(--n-fs-label)' }}>{k.replace(/_enabled$/, '')}</span>
              <span style={{ marginLeft: 'auto' }}>
                <Tag c={flags[k] ? 'var(--green)' : 'var(--ink-2)'}>{flags[k] ? 'on' : 'off'}</Tag>
              </span>
            </Row>
          ))}
          <CogModule label="honesty index" s={hon.d}>
            <Tag c={hon.d && hon.d.alerting ? 'var(--amber)' : 'var(--ink-2)'}>sycophancy {num(hon.d && hon.d.sycophancy_index)}</Tag>
            {hon.d && hon.d.alerting ? <Tag c="var(--red)">alerting</Tag> : null}
            <Tag>{(hon.d && hon.d.n) ?? 0} sample(s)</Tag>
          </CogModule>
          <CogModule label="personality" s={per.d}>
            <Tag>{arr(per.d, 'agents').length} persona(s)</Tag>
          </CogModule>
          <CogModule label="living memory" s={mem.d}>
            <Tag>core {(mem.d && mem.d.core) ?? 0} · user {(mem.d && mem.d.user_core) ?? 0}</Tag>
            <Tag>embed {(mem.d && mem.d.embed_version) || '—'}</Tag>
          </CogModule>
          <CogModule label="governed learning" s={lrn.d}>
            <Tag>{(lrn.d && lrn.d.kc_count) ?? 0} kc</Tag>
            <Tag>{(lrn.d && lrn.d.corrections) ?? 0} correction(s)</Tag>
            {review ? <Tag>{reviewsToday(review.reviews_today, review.daily_budget)}</Tag> : null}
            {lrn.d && lrn.d.curator ? <Tag>curator</Tag> : null}
            {lrn.d && lrn.d.skill_proposals ? <Tag>skill proposals</Tag> : null}
          </CogModule>
          {review ? <LearningNote enabled={st.d.enabled} reviewEnabled={flags.review_enabled}
            outcome={review.last_outcome || review.last_result} lastReviewAt={review.last_review_at} /> : null}
          <CogModule label="ensemble" s={ens.d}>
            <Tag>{arr(ens.d, 'agents').length} agent(s)</Tag>
            <Tag>diversity {num(ens.d && ens.d.diversity)}</Tag>
          </CogModule>
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
            The modules are registered and reporting even while the flags are off — the flags
            gate cognition behaviour, not these reads. No toggle here: the cognition flags are
            admin settings (cognition.*), not an endpoint.
          </div>
        </>
      )}
    </Card>
  );
}

/* H34.4 — SwarmPanel: a compact read-only Console/Observe view over the H34.1
   swarm feed (`GET /api/swarm/summary`, open/user-tier), so the cabinet, the
   autonomy funnel and the *dev* swarm (Claude/Codex/opencode/Antigravity via
   `lock.py`) are one keystroke from chat. Pure read — no new route, no
   mutating control; the full HITL cockpit stays the standalone
   `/mission-control` page this panel links out to. */
export function SwarmPanel() {
  const { d, e, loading, reload } = useApi('/api/swarm/summary');  // open
  const agents = arr(d, 'agents');
  const activeAgents = agents.filter((a) => (a.events || 0) > 0).length;
  const autonomy = (d && d.autonomy) || {};
  const missions = arr(d, 'missions');
  const runs = arr((d && d.workflows) || {}, 'runs');
  const subagents = (d && d.subagents) || {};
  const a2a = (d && d.a2a) || {};
  const locks = (d && d.dev_locks) || {};
  const lockedAgents = arr(locks, 'agents');
  const knownDev = arr(locks, 'known');
  return (
    <Card
      title="MISSION CONTROL"
      live={asLive(d, d && d.initialized)}
      sub={d ? `${autonomy.pending_count ?? 0} pending decision${(autonomy.pending_count ?? 0) === 1 ? '' : 's'}` : null}
      onReload={reload}
    >
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>kernel</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={d.halted === true ? 'var(--red)' : d.halted === false ? 'var(--green)' : undefined}>
                {d.halted === true ? 'HALTED' : d.halted === false ? 'armed' : '—'}
              </Tag>
              <Tag>{activeAgents}/{agents.length} agents active</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>autonomy</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag>{autonomy.mode || '—'}</Tag>
              <Tag c={(autonomy.pending_count ?? 0) > 0 ? 'var(--amber)' : 'var(--green)'}>{autonomy.pending_count ?? 0} pending</Tag>
            </span>
          </Row>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>workspaces</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag>{missions.length} missions</Tag>
              <Tag>{runs.length} workflow runs</Tag>
              <Tag>{subagents.spawns ?? 0} sub-agents</Tag>
            </span>
          </Row>
          {a2a.enabled && (
            <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>a2a inbox</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                <Tag c={(a2a.pending ?? 0) > 0 ? 'var(--amber)' : 'var(--green)'}>{a2a.pending ?? 0} pending</Tag>
              </span>
            </Row>
          )}
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>dev swarm</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
              {locks.available ? knownDev.map((name) => {
                const on = lockedAgents.some((l) => l.agent === name && !l.stale);
                return <Tag key={name} c={on ? 'var(--green)' : 'var(--ink-2)'}>{name}</Tag>;
              }) : <Tag>no lock data</Tag>}
            </span>
          </Row>
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
            <a className="tool-btn" href={internalLink("/mission-control")} target="_blank" rel="noopener noreferrer">open full cockpit →</a>
          </div>
        </>
      )}
    </Card>
  );
}

/* DRA-36 (H20.6) — the sub-agent spawn register. `GET /api/subagents` and
   `POST /api/subagents/spawn` had no caller: MISSION CONTROL rendered `subagents.spawns` as
   a bare integer, so a register with concurrency, recursion-depth and budget caps could be
   neither listed nor used.

   The spawn control is deliberately NOT presented as instant. `SubAgentManager.spawn`
   awaits the sub-agent's ENTIRE turn inside the POST, so the request stays open for as long
   as that turn runs (minutes, for a long task); the button locks while it is in flight and
   the panel says why. Every cap refusal answers 429 and `apiPost` throws on 4xx, so the call
   passes an `onErr` — without it a refused spawn would silently read as a success, which is
   the swallowed-mutation bug the note at the top of this file warns about.

   1.1.0 — steer and stop per running spawn (`POST /api/subagents/{id}/steer`, `/stop`).
   Both are only offered while a row is `running`; the backend answers 409 `not_running`
   otherwise and the row's controls are hidden rather than shown-and-refused. Steer is
   guidance, never an approval — the panel says so, and a `delivered: false` reply (the
   runner never opted into the steer kwarg) is rendered as "recorded, not delivered"
   rather than as a success, because the message did reach the spawn record but not the
   running turn. Stop reports the status the backend read back after yielding, so a child
   that unwinds immediately shows `stopped` and one that does not shows `stopping`.

   H681 — a child may name its own model; a row shows the model a child ran on (and what
   chose it: the spawn or autonomy.subagent_model), and a child whose model call failed is
   `failed` with the reason, never `done` with an empty answer. A model the selection
   guards ask about is refused (409) with the price or data policy named. */
export function SubAgentsPanel() {
  const { d, e, loading, reload } = useApi('/api/subagents');  // user-guarded
  const spawns = arr(d, 'spawns');
  const stats = (d && d.stats) || {};
  const [task, setTask] = useState('');
  const [agent, setAgent] = useState('');
  const [model, setModel] = useState('');
  const [batch, setBatch] = useState('');
  const [limits, setLimits] = useState({ timeout_seconds: '', max_turns: '', max_cost_usd: '' });   // H608, all optional
  const [batchOut, setBatchOut] = useState(null);
  const [guard, setGuard] = useState(null);   // a 409 selection_guard: {url, body, needs}
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState(null);
  const [steerFor, setSteerFor] = useState(null);
  const [steerText, setSteerText] = useState('');
  const [transcriptFor, setTranscriptFor] = useState(null);
  const [transcript, setTranscript] = useState(null);
  const [resultFor, setResultFor] = useState(null);
  const [fullResult, setFullResult] = useState(null);
  const [claimedOut, setClaimedOut] = useState(null);
  const [history, setHistory] = useState(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(null);
  const historyRequest = useRef(0);
  const transcriptRequest = useRef(0);
  const resultRequest = useRef(0);
  // Spawn and batch POSTs hold the connection until every child settles. Refresh the
  // register while one is pending or running, so each child is visible and stoppable
  // during that wait. A settled, idle panel makes no background requests.
  const liveWork = pending || Number(stats.active) > 0
    || spawns.some((s) => s.status === 'running' || s.status === 'stopping');
  const registerLoading = useRef(loading);
  useEffect(() => { registerLoading.current = loading; }, [loading]);
  useEffect(() => {
    if (!liveWork) return;
    const timer = window.setInterval(() => {
      if (!registerLoading.current) reload();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [liveWork, reload]);
  const atCap = stats.cap != null && (stats.active ?? 0) >= stats.cap;
  // H491: a sub-agent that stopped for an approval, by the numbers of its requests in Decisions.
  const waitsFor = (asked) => (Array.isArray(asked) ? asked : []).map((a) => `#${a?.task_id ?? '?'}`).join(', ') || 'its request';
  // H400 — whether a NEW sub-agent would start now: the emergency stop, the kill switch and
  // the owner's pause all refuse new spawns (the model's delegate_task included) and leave
  // running ones alone. The pause routes answer the state read back; that is what is shown.
  const gate = (d && d.gate) || null;
  const HALTS = { estop_engaged: 'emergency stop', kill_switch_halted: 'kill switch', halt_state_unknown: 'stop state unreadable' };
  const togglePause = () => {
    if (!gate) return;
    const pausing = !gate.paused;
    setNote(null);
    act(pausing ? '/api/subagents/pause' : '/api/subagents/resume', {},
      (r) => {
        const paused = !!(r && r.paused);
        if (paused !== pausing) setNote(pausing ? 'refused · spawning was not paused' : 'refused · spawning is still paused');
        else if (pausing) setNote('new sub-agents paused · running ones continue');
        else if (r && r.accepting) setNote('new sub-agents resumed');
        else setNote(`pause lifted · still stopped by the ${HALTS[r && r.halted] || 'emergency stop'}`);
        reload();
      },
      (err) => { setNote(`refused · ${refusalReason(err, pausing ? 'pause failed' : 'resume failed')}`); reload(); });
  };
  // The hub checks them and says which one it cannot use; an empty field is no limit of its own.
  const named = Object.entries(limits).filter(([, v]) => v.trim() !== '').map(([k, v]) => [k, Number(v)]);
  const ownLimits = named.length ? { limits: Object.fromEntries(named) } : {};
  const spawn = () => {
    const t = task.trim();
    if (!t || pending) return;
    setPending(true);
    setNote(null);
    const pin = model.trim();
    sendSpawn({ task: t, agent: agent.trim(), ...(pin ? { model: pin } : {}), ...ownLimits });
  };
  const sendSpawn = (body) => {
    setPending(true);
    setNote(null);
    setGuard(null);
    act('/api/subagents/spawn', body,
      (r) => {
        setPending(false);
        setNote(r && r.status === 'waiting'
          ? `${r.id} waits for your answer to ${waitsFor(r.result?.pending_approvals)}`
          : r && r.ok === false
          ? `refused · ${r.reason || 'spawn_failed'}`
          : `spawned ${(r && r.id) || ''} · ${(r && r.status) || 'done'}`);
        setTask('');
        reload();
      },
      (err) => { setPending(false); refused('/api/subagents/spawn', body, err); });
  };
  // A guarded model is asked once: the confirmation resends the same request with
  // exactly the flags the hub named, and the hub audits it.
  const refused = (url, body, err) => {
    const b = err && err.body;
    setGuard(b && b.error === 'selection_guard' ? { url, body, needs: b.needs || [] } : null);
    setNote(spawnRefusal(err));
    reload();
  };
  const confirmGuard = () => {
    if (!guard || pending) return;
    const body = { ...guard.body, ...Object.fromEntries(guard.needs.map((n) => [n, true])) };
    if (guard.url === '/api/subagents/spawn') { sendSpawn(body); return; }
    setPending(true); setNote(null); setGuard(null);
    act(guard.url, body,
      (r) => { setPending(false); setBatchOut(r || {}); setBatch(''); reload(); },
      (err) => { setPending(false); refused(guard.url, body, err); });
  };
  // H681 — up to 16 children at once, one task per line, sharing the agent and model fields.
  // The answer names every child's outcome and, when all of them failed because the provider
  // does not know autonomy.subagent_model, one notice that says so and what to do.
  const batchTasks = batch.split('\n').map((l) => l.trim()).filter(Boolean);
  const runBatch = () => {
    if (!batchTasks.length || batchTasks.length > 16 || pending) return;
    const pin = model.trim();
    setPending(true);
    setNote(null);
    setBatchOut(null);
    setGuard(null);
    const body = { tasks: batchTasks.map((t) => ({ task: t, agent: agent.trim(), ...(pin ? { model: pin } : {}), ...ownLimits })) };
    act('/api/subagents/batch', body,
      (r) => { setPending(false); setBatchOut(r || {}); setBatch(''); reload(); },
      (err) => { setPending(false); refused('/api/subagents/batch', body, err); });
  };
  // A child that ran and whose model call failed answers 422 with its result; a model the
  // selection guards ask about answers 409 naming the price or the data policy.
  const spawnRefusal = (err) => {
    const b = err && err.body;
    if (b && b.result && b.result.error === 'provider_failed') {
      return `failed · ${b.result.detail || 'the model call failed'}`;
    }
    if (b && b.error === 'selection_guard') {
      return `refused · ${b.detail || 'the model needs a confirmation'} (needs ${(b.needs || []).join(', ')})`;
    }
    if (b && b.status === 'failed' && b.result && b.result.detail) return `failed · ${b.result.detail}`;
    if (b && b.reason === 'invalid_limits') return `refused · ${b.detail}`;
    if (b && b.reason === 'invalid_selection') return `refused · ${b.detail || 'invalid selection'}`;
    return `refused · ${refusalReason(err, 'spawn failed')}`;
  };
  const sendSteer = (id) => {
    const msg = steerText.trim();
    if (!msg) return;
    setNote(null);
    act(`/api/subagents/${id}/steer`, { message: msg },
      (r) => {
        // `delivered: false` is an honest partial: the record kept the message but the
        // running turn never saw it. Never render that as a plain success.
        setNote(r && r.ok
          ? (r.delivered ? `steered ${id} · delivered` : `steered ${id} · recorded, not delivered to the running turn`)
          : `refused · ${(r && r.reason) || 'steer failed'}`);
        setSteerFor(null); setSteerText(''); reload();
      },
      (err) => { setNote(`refused · ${refusalReason(err, 'steer failed')}`); reload(); });
  };
  const stopSpawn = (id) => {
    setNote(null);
    act(`/api/subagents/${id}/stop`, {},
      (r) => {
        setNote(r && r.ok
          ? `stop requested · ${id} is ${String((r && r.status) || 'stopping')}`
          : `refused · ${(r && r.reason) || 'stop failed'}`);
        reload();
      },
      (err) => { setNote(`refused · ${refusalReason(err, 'stop failed')}`); reload(); });
  };
  const openTranscript = (id, after = 0) => {
    if (after === 0 && transcriptFor === id) {
      ++transcriptRequest.current; setTranscriptFor(null); setTranscript(null); return;
    }
    const request = ++transcriptRequest.current;
    if (after === 0) {
      setTranscriptFor(id); setTranscript(null);
      if (resultFor !== id) { ++resultRequest.current; setResultFor(null); setFullResult(null); }
      setNote(null);                      // following it leaves the answer to the last action where it is
    }
    apiGet<{ events?: any[]; next?: number; status?: string }>(`/api/subagents/${encodeURIComponent(id)}/transcript?after=${after}&limit=200`, { admin: true })
      .then((r) => {
        if (request !== transcriptRequest.current) return;
        const events = Array.isArray(r && r.events) ? r.events : [];
        setTranscript((prev) => ({
          events: after > 0 && prev && Array.isArray(prev.events) ? [...prev.events, ...events] : events,
          next: typeof (r && r.next) === 'number' ? r.next : (after + events.length),
          status: r && r.status,
        }));
      })
      .catch((err) => {
        if (request !== transcriptRequest.current) return;
        setTranscriptFor(null); setTranscript(null);
        setNote(`refused · ${refusalReason(err, 'transcript failed')}`);
      });
  };
  // H197: an open transcript of a child that runs is followed: what is new is asked for every
  // two seconds, and once more after its end, whose event is the last one.
  const followed = useRef(null);
  useEffect(() => {
    if (!transcriptFor || !transcript || !(transcript.next > 0) || !childRunning({ status: transcript.status })) return undefined;
    followed.current = window.setTimeout(() => openTranscript(transcriptFor, transcript.next), 2000);
    return () => window.clearTimeout(followed.current);
  }, [transcriptFor, transcript]);  // eslint-disable-line react-hooks/exhaustive-deps
  const openResult = (id) => {
    if (resultFor === id) { ++resultRequest.current; setResultFor(null); setFullResult(null); return; }
    const request = ++resultRequest.current;
    setResultFor(id); setFullResult(null);
    if (transcriptFor !== id) { ++transcriptRequest.current; setTranscriptFor(null); setTranscript(null); }
    setNote(null);
    apiGet(`/api/subagents/${encodeURIComponent(id)}/result`, { admin: true })
      .then((r) => { if (request === resultRequest.current) setFullResult(r); })
      .catch((err) => {
        if (request !== resultRequest.current) return;
        setResultFor(null); setFullResult(null);
        setNote(`refused · ${refusalReason(err, 'result failed')}`);
      });
  };
  const loadHistory = () => {
    clearHistoryDetails();
    const request = ++historyRequest.current;
    setHistory(null); setHistoryLoading(true); setHistoryError(null);
    apiGet<{ items?: any[] }>('/api/subagents/history', { admin: true })
      .then((r) => {
        if (request !== historyRequest.current) return;
        setHistory(Array.isArray(r && r.items) ? r.items : []);
        setHistoryLoading(false);
      })
      .catch((err) => {
        if (request !== historyRequest.current) return;
        setHistory(null); setHistoryLoading(false);
        setHistoryError(`refused · ${refusalReason(err, 'retained jobs unavailable')}`);
      });
  };
  const resumeLost = (id) => {
    setNote(null);
    actA(`/api/subagents/${id}/resume`, {},
      (r) => { setNote(`${id} goes on as ${r && r.id}`); reload(); if (historyOpen) loadHistory(); },
      (err) => { setNote(`refused · ${refusalReason(err, 'resume failed')}`); reload(); if (historyOpen) loadHistory(); });
  };
  const clearHistoryDetails = () => {
    if (!history) return;
    if (history.some((job) => job.delegation_id === transcriptFor)) {
      ++transcriptRequest.current; setTranscriptFor(null); setTranscript(null);
    }
    if (history.some((job) => job.delegation_id === resultFor)) {
      ++resultRequest.current; setResultFor(null); setFullResult(null);
    }
  };
  const hideHistory = () => {
    clearHistoryDetails(); setHistory(null); setHistoryOpen(false); setHistoryError(null);
  };
  const claimCompletions = () => {
    setNote(null);
    actA('/api/subagents/completions/claim', {},
      (r) => {
        const rows = Array.isArray(r && r.results) ? r.results : [];
        setClaimedOut(rows);
        setNote(`claimed ${(r && r.claimed) ?? rows.length} completion(s)`);
        reload();
      },
      (err) => setNote(`refused · ${refusalReason(err, 'claim failed')}`));
  };
  const details = (id) => <>
    {transcriptFor === id && (
      <div style={{ margin: '2px 0 6px 8px', padding: 6, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 'var(--n-fs-meta)' }}>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>{transcript ? `transcript · ${transcript.events.length} event(s)${childRunning({ status: transcript.status }) ? ' · following' : ''}` : 'loading transcript…'}</span>
          {transcript && <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => openTranscript(id, transcript.next)}>tail next</button>}
        </div>
        {transcript && (transcript.events.length === 0
          ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>no transcript events recorded yet</div>
          : <ul aria-label={`transcript for ${id}`} style={{ listStyle: 'none', margin: '4px 0 0', padding: 0, fontSize: 'var(--n-fs-meta)', ...mono }}>
              {transcript.events.map((ev, idx) => (
                <li key={ev.seq ?? idx}>{ev.kind || ev.type || 'event'}{ev.tool ? ` · ${ev.tool}` : ''}{ev.status ? ` · ${ev.status}` : ''}{ev.detail ? ` · ${ev.detail}` : ''}</li>
              ))}
            </ul>)}
      </div>
    )}
    {resultFor === id && (
      <div style={{ margin: '2px 0 6px 8px', padding: 6, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
        <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>durable result · reading here does not consume claim delivery</div>
        {fullResult
          ? <pre style={{ ...(typeof fullResult.result === 'string' ? { fontFamily: 'inherit' } : mono), fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '4px 0 0' }}>
              {typeof fullResult.result === 'string' ? fullResult.result : JSON.stringify(fullResult, null, 2)}
            </pre>
          : <div style={{ fontSize: 'var(--n-fs-meta)' }}>loading result…</div>}
      </div>
    )}
  </>;
  return (
    <Card title="SUB-AGENTS" live={asLive(d)} sub={d ? `${stats.total ?? spawns.length} spawn(s)` : null} onReload={reload}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && (
        <>
          <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>capacity</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={atCap ? 'var(--amber)' : 'var(--green)'}>{stats.active ?? 0}/{stats.cap ?? '—'} active</Tag>
              {atCap && <Tag c="var(--amber)">at cap</Tag>}
              <Tag>depth ≤ {stats.max_depth ?? '—'}</Tag>
              <Tag>{stats.total ?? spawns.length} total</Tag>
            </span>
          </Row>
          {gate && (
            <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>new sub-agents</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                {gate.halted && <Tag c="var(--red)">{HALTS[gate.halted] || 'stopped'}</Tag>}
                {gate.paused && <Tag c="var(--amber)">paused</Tag>}
                {gate.accepting && <Tag c="var(--green)">accepting</Tag>}
                <button
                  className="tool-btn"
                  title={gate.paused ? 'let new sub-agents start again' : 'refuse new sub-agents; running ones continue'}
                  onClick={togglePause}
                >{gate.paused ? 'resume spawning' : 'pause spawning'}</button>
              </span>
            </Row>
          )}
          <SpawnTree spawns={spawns} tick={d}
            row={(s, sign) => (
              <Row>
                {sign}
                <span style={{ ...mono, color: 'var(--accent-light)' }}>{s.id}</span>
                <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{String(s.task || '').slice(0, 40)}</span>
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                  <Tag>{s.agent || 'sub'}</Tag>
                  {s.selection && s.selection.model && (
                    <span title={`model chosen by ${s.selection.source === 'setting' ? 'autonomy.subagent_model' : 'the spawn'}`}>
                      <Tag>{s.selection.model}</Tag>
                    </span>
                  )}
                  <Tag c={statusColor(s.status)}>{s.status || '—'}</Tag>
                  {s.stalled && childRunning(s) && <Tag c="var(--amber)">stalled</Tag>}
                  <button
                    className="tool-btn" title="inspect live transcript for this sub-agent"
                    onClick={() => openTranscript(s.id, 0)}
                  >transcript</button>
                  {s.status !== 'running' && (
                    <button
                      className="tool-btn" title="read durable result without claiming delivery"
                      onClick={() => openResult(s.id)}
                    >result</button>
                  )}
                  {s.status === 'running' && (
                    <>
                      <button
                        className="tool-btn" title="send guidance to this running sub-agent"
                        onClick={() => { setSteerFor(steerFor === s.id ? null : s.id); setSteerText(''); }}
                      >steer</button>
                      <button
                        className="tool-btn" title="cancel this running sub-agent"
                        onClick={() => stopSpawn(s.id)}
                      >stop</button>
                    </>
                  )}
                  {s.can_resume && (childRunning(s)
                    ? <button className="tool-btn" title="stop this sub-agent and run it once more with the same task, tools and limits"
                        onClick={() => resumeLost(s.id)}>stop and go on once</button>
                    : <button className="tool-btn" title="run it once more with the same task, tools and limits; its result arrives once"
                        onClick={() => resumeLost(s.id)}>resume once</button>)}
                  {s.status === 'waiting' && (
                    <button className="tool-btn" title="do not let this sub-agent go on; its request stays in Decisions"
                      onClick={() => stopSpawn(s.id)}>stop</button>
                  )}
                </span>
              </Row>
            )}
            after={(s) => <>
              {details(s.id)}
              {s.status === 'waiting' && (
                <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '0 0 4px 8px' }}>
                  waits for your answer to {waitsFor(s.pending_approvals)} in Decisions, then goes on by itself
                </div>
              )}
              {s.status === 'failed' && s.failure && (
                <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', margin: '0 0 4px 8px' }}>
                  {s.failure.error}{s.failure.detail ? ` · ${s.failure.detail}` : ''}
                </div>
              )}
              {steerFor === s.id && (
                <Row>
                  <input
                    style={{ ...inpS, flex: 1 }} autoFocus
                    placeholder={`guidance for ${s.id} (not an approval)`}
                    value={steerText} onChange={(ev) => setSteerText(ev.target.value)}
                    onKeyDown={(ev) => { if (ev.key === 'Enter') sendSteer(s.id); }}
                  />
                  <button
                    className="tool-btn" disabled={!steerText.trim()}
                    onClick={() => sendSteer(s.id)}
                  >send</button>
                </Row>
              )}
            </>}
          />
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>retained child jobs · latest 50</span>
            <span style={{ marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', gap: 5 }}>
              {historyOpen && <button className="tool-btn" disabled={historyLoading} onClick={hideHistory}>hide retained jobs</button>}
              <button className="tool-btn" disabled={historyLoading} onClick={() => { setHistoryOpen(true); loadHistory(); }}>
                {historyOpen ? 'refresh retained jobs' : 'show retained jobs'}
              </button>
            </span>
          </Row>
          {historyOpen && historyLoading && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }}>loading retained jobs…</div>}
          {historyOpen && historyError && <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)' }}>{historyError}</div>}
          {historyOpen && history && !historyLoading && history.length === 0 && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }}>no retained jobs</div>}
          {historyOpen && history && history.map((job) => (
            <React.Fragment key={job.delegation_id}>
              <div className="n-row" style={{ flexWrap: 'wrap' }}>
                <span style={{ ...mono, color: 'var(--accent-light)', overflowWrap: 'anywhere' }}>{job.delegation_id}</span>
                <span style={{ minWidth: 0, overflowWrap: 'anywhere', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{job.goal}</span>
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
                  <Tag>{job.agent || 'sub'}</Tag>
                  <Tag c={statusColor(job.status)}>{job.status}</Tag>
                  {job.status === 'waiting' && <button className="tool-btn" title="do not let this sub-agent go on; its request stays in Decisions"
                    onClick={() => { stopSpawn(job.delegation_id); loadHistory(); }}>stop</button>}
                  <span style={{ fontSize: 'var(--n-fs-meta)' }}>created {showDateTime(job.created_at * 1000)}</span>
                  <button className="tool-btn" onClick={() => openTranscript(job.delegation_id)}>transcript</button>
                  <button className="tool-btn" onClick={() => openResult(job.delegation_id)}>result</button>
                </span>
              </div>
              {(job.interrupted || (job.status === 'failed' && job.continued_by)) && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
                {job.continued_by ? `cut short · it went on once, as ${job.continued_by}` : <>
                  {job.interrupted === 'stalled' ? 'stopped in a stall' : 'stopped at its time limit'}.{' '}
                  <button className="tool-btn" title="run it once more with the same task, tools and limits; its result arrives once"
                    onClick={() => resumeLost(job.delegation_id)}>resume once</button></>}
              </div>}
              {job.status === 'lost' && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
                {job.continued_by ? `lost · it went on once, as ${job.continued_by}` : <>
                  lost · outcome unknown. Check what it did before retrying.{' '}
                  <button className="tool-btn" title="run it once more with the same task, tools and limits; its result arrives once"
                    onClick={() => resumeLost(job.delegation_id)}>resume once</button></>}
              </div>}
              <div style={{ display: 'flex', flexWrap: 'wrap', margin: '0 0 6px 8px' }}>
                <ChildFiles spawn={{ id: job.delegation_id, status: job.status }} />
              </div>
              {details(job.delegation_id)}
            </React.Fragment>
          ))}
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>unclaimed completions</span>
            <button
              className="tool-btn" style={{ marginLeft: 'auto' }}
              title="claim finished sub-agent results not yet consumed"
              onClick={claimCompletions}
            >claim completed</button>
          </Row>
          {claimedOut && claimedOut.length > 0 && (
            <ul aria-label="claimed completions" style={{ listStyle: 'none', margin: '4px 0', padding: 0, fontSize: 'var(--n-fs-meta)', ...noteS }}>
              {claimedOut.map((row, idx) => (
                <li key={row.id || row.spawn_id || idx}>{(row.spawn_id || row.id || '?')} · {row.status || 'done'}{row.summary ? ` · ${String(row.summary).slice(0, 80)}` : ''}</li>
              ))}
            </ul>
          )}
          <Row>
            <input
              style={{ ...inpS, flex: 1 }} placeholder="task for the sub-agent" value={task}
              disabled={pending} onChange={(ev) => setTask(ev.target.value)}
            />
            <input
              style={{ ...inpS, width: 120 }} placeholder="agent (optional)" value={agent}
              disabled={pending} onChange={(ev) => setAgent(ev.target.value)}
            />
            <input
              style={{ ...inpS, width: 140 }} placeholder="model (optional)" value={model}
              disabled={pending} onChange={(ev) => setModel(ev.target.value)}
            />
            <button
              className="tool-btn" title="spawn a sub-agent (long-running)"
              disabled={pending || !task.trim()} onClick={spawn}
            >spawn</button>
          </Row>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>limits of each one (optional)</span>
            <span style={{ marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', gap: 5 }}>
              {[['timeout_seconds', 'seconds'], ['max_turns', 'model turns'], ['max_cost_usd', 'dollars']].map(([key, words]) => (
                <input key={key} type="number" min={key === 'max_cost_usd' ? 0 : 1} step={key === 'max_cost_usd' ? 'any' : 1} style={{ ...inpS, width: 110 }}
                  aria-label={`limit in ${inWords(words)}`} placeholder={inWords(words)} value={limits[key]} disabled={pending}
                  onChange={(ev) => setLimits({ ...limits, [key]: ev.target.value })} />
              ))}
            </span>
          </Row>
          <Row>
            <textarea
              style={{ ...inpS, flex: 1, minHeight: 40 }} placeholder="batch: one task per line (up to 16)"
              value={batch} disabled={pending} onChange={(ev) => setBatch(ev.target.value)}
            />
            <button
              className="tool-btn" title="run these tasks as a batch of sub-agents"
              disabled={pending || !batchTasks.length || batchTasks.length > 16} onClick={runBatch}
            >run batch</button>
          </Row>
          {batchTasks.length > 16 && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)' }}>a batch holds at most 16 tasks</div>}
          {batchOut && batchOut.summary && (
            <div role="status" style={{ ...noteS, marginTop: 6, fontSize: 'var(--n-fs-meta)' }}>
              batch · {batchOut.summary.done} done · {batchOut.summary.failed} failed · {batchOut.summary.refused} refused
            </div>
          )}
          {batchOut && batchOut.notice && (
            <div role="alert" style={{ ...noteS, marginTop: 6, fontSize: 'var(--n-fs-meta)', color: 'var(--red)' }}>{batchOut.notice.message}</div>
          )}
          {pending && <div role="status" style={{ ...noteS, marginTop: 6, color: 'var(--amber)' }}>spawning… the connection is held for the whole turn</div>}
          {note && <div role="alert" style={{ ...noteS, marginTop: 6, color: opensWith(note, 'refused', 'failed') ? 'var(--red)' : 'var(--green)' }}>{note}</div>}
          {guard && (
            <button className="tool-btn" style={{ marginTop: 6 }} disabled={pending}
              title="confirm this model and send the same request again" onClick={confirmGuard}
            >confirm ({guard.needs.join(', ')}) and send</button>
          )}
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
            Spawning is long-running, not fire-and-forget: the POST runs the sub-agent inline and
            the request stays open until the sub-agent&apos;s turn finishes. Cap, recursion-depth and
            budget refusals all answer 429 — the capacity row above says which limit is tight.
            Steer is guidance to a running child, never an approval: a queue decision only ever
            comes from the decision inbox. Steer and stop appear only while a spawn is running.
            One that a stop of the hub cut off is lost: it can go on once, from the retained jobs.
            One that was stopped at its time limit or in a stall can go on once too, here. A limit
            only lowers what the hub allows; one that uses its turns or its money up fails. The
            cost limit counts requests to cloud models: a model on this computer costs nothing.
            With no model named, a child runs on autonomy.subagent_model, or on its agent&apos;s
            own model when that is empty; a child whose model call failed shows why.
          </div>
        </>
      )}
    </Card>
  );
}

/* H34.7 — SystemMapPanel: the Live System Map in the Console (Observe). Renders
   the checked-in topology (served inside /api/system-map) as an inline SVG and
   lights each subsystem with its live reduced status — ok / degraded / attention /
   off / unknown, where unknown never renders green. Edges carry real counters and
   stay static when a counter is absent; nothing here synthesizes motion. Read-only;
   the wall-screen version is the standalone /map page this panel links out to. */
const MAP_STATUS_COLOR = {
  ok: 'var(--green)', degraded: 'var(--amber)', attention: 'var(--red)',
  off: 'var(--ink-3)', unknown: 'var(--ink-3)',
};
function mapCenter(n) { return [n.pos[0] + n.size[0] / 2, n.pos[1] + n.size[1] / 2]; }
function mapEdgePath(a, b) {
  const [ax, ay] = mapCenter(a); const [bx, by] = mapCenter(b);
  if (Math.abs(ay - by) < 6) return `M ${a.pos[0] + a.size[0]} ${ay} L ${b.pos[0]} ${by}`;
  if (Math.abs(ax - bx) < 6) {
    const down = ay < by;
    return `M ${ax} ${down ? a.pos[1] + a.size[1] : a.pos[1]} L ${bx} ${down ? b.pos[1] : b.pos[1] + b.size[1]}`;
  }
  const yExit = ay < by ? a.pos[1] + a.size[1] : a.pos[1];
  const xEnter = bx > ax ? b.pos[0] : b.pos[0] + b.size[0];
  return `M ${ax} ${yExit} L ${ax} ${by} L ${xEnter} ${by}`;
}
export function SystemMapPanel() {
  const { d, e, loading, reload } = useApi('/api/system-map');  // user
  const topo = (d && d.topology) || null;
  const nodes = (d && d.nodes) || {};
  const edges = (d && d.edges) || {};
  const topoNodes = topo ? topo.nodes : [];
  const byId = {};
  topoNodes.forEach((n) => { byId[n.id] = n; });
  const attention = topoNodes.filter((n) => (nodes[n.id] || {}).status === 'attention').length;
  const okCount = topoNodes.filter((n) => (nodes[n.id] || {}).status === 'ok').length;
  return (
    <Card
      title="SYSTEM MAP"
      live={asLive(d, d && d.initialized)}
      sub={d ? `${okCount}/${topoNodes.length} ok${attention ? ` · ${attention} attention` : ''}` : null}
      onReload={reload}
    >
      <State e={e} loading={loading} n={topo ? 1 : 0} />
      {topo && (
        <>
          <svg viewBox={topo.view_box.join(' ')} style={{ width: '100%', height: 'auto', display: 'block' }}>
            {topo.edges.map((ed) => {
              const act = edges[ed.id];
              const hot = act && act.count > 0;
              const [ax, ay] = mapCenter(byId[ed.from]); const [bx, by] = mapCenter(byId[ed.to]);
              return (
                <g key={ed.id}>
                  <path d={mapEdgePath(byId[ed.from], byId[ed.to])} fill="none"
                    stroke={hot ? 'var(--accent-light)' : 'var(--panel-line)'} strokeWidth={1.6} />
                  {act && (
                    <text x={(ax + bx) / 2} y={(ay === by ? ay : (ay + by) / 2) - 7}
                      textAnchor="middle" fill={hot ? 'var(--accent-light)' : 'var(--ink-2)'}
                      style={{ font: 'var(--n-fs-meta) var(--font-mono)' }}>{act.count}</text>
                  )}
                </g>
              );
            })}
            {topoNodes.map((n) => {
              const info = nodes[n.id] || { status: 'unknown', stats: {} };
              const stroke = MAP_STATUS_COLOR[info.status] || 'var(--ink-3)';
              const statusTextColor = stroke === 'var(--ink-3)' ? 'var(--ink-2)' : stroke;
              return (
                <g key={n.id} style={{ cursor: n.href ? 'pointer' : 'default' }}
                  onClick={() => { if (n.href) window.open(internalLink(n.href), '_blank', 'noopener'); }}>
                  <title>{`${n.label} — ${info.status}\n${Object.entries(info.stats || {}).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join('\n')}${info.evidence ? `\nevidence: ${info.evidence}` : ''}`}</title>
                  <rect x={n.pos[0]} y={n.pos[1]} width={n.size[0]} height={n.size[1]} rx={6}
                    fill="var(--surface-2)" stroke={stroke} strokeWidth={1.6}
                    opacity={info.status === 'off' ? 0.55 : 1}
                    strokeDasharray={info.status === 'unknown' ? '4 3' : undefined} />
                  <text x={n.pos[0] + n.size[0] / 2} y={n.pos[1] + 27} textAnchor="middle"
                    fill="var(--ink-2)" style={{ font: '600 var(--n-fs-ui) var(--n-font-label)' }}>{n.label}</text>
                  <text x={n.pos[0] + n.size[0] / 2} y={n.pos[1] + 45} textAnchor="middle"
                    fill={statusTextColor}
                    style={{ font: 'var(--n-fs-meta) var(--n-font-label)' }}>{info.status}</text>
                </g>
              );
            })}
          </svg>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 6 }}>
            <span style={{ ...noteS, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)' }}>topology {topo.version} · unknown never renders green</span>
            <a className="tool-btn" href={internalLink("/map")} target="_blank" rel="noopener noreferrer">open wall map →</a>
          </div>
        </>
      )}
    </Card>
  );
}

/* HUD-v3 C8 (arena + quality-threshold; evals/review already shipped). Two Observe
   panels: the model arena leaderboard (read-only) + the answer-quality gate (read +
   admin set-threshold). Honesty: real ELO/scores; empty-state when no matches yet. */
export function ArenaPanel() {
  const { d, e, loading, reload } = useApi('/api/arena/leaderboard');  // user: stored candidate labels
  const rows = arr(d, 'leaderboard');
  return (
    <Card title="MODEL ARENA" live={asLive(d)} sub={d ? `${rows.length} models` : null} onReload={reload}>
      <State e={e} loading={loading} n={rows.length} />
      {rows.slice(0, 10).map((m, i) => (
        <Row key={m.model ?? i}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{i + 1}. {m.model}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--accent-light)">{Math.round(m.elo)} elo</Tag>
            <Tag c={(m.win_rate ?? 0) >= 0.5 ? 'var(--green)' : 'var(--ink-2)'}>{Math.round((m.win_rate || 0) * 100)}%</Tag>
            <Tag>{m.games ?? ((m.wins || 0) + (m.losses || 0))} games</Tag>
          </span>
        </Row>
      ))}
      {rows.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>no matches yet · run an arena comparison to rank models</div>}
    </Card>
  );
}
export function QualityPanel() {
  const { d, e, loading, reload } = useApi('/api/quality');  // open
  const st = (d && d.stats) || {};
  const [thr, setThr] = useState('');
  const apply = () => { const v = parseFloat(thr); if (!isNaN(v)) actA('/api/quality/threshold', { threshold: v }, () => { setThr(''); reload(); }); };
  return (
    <Card title="ANSWER QUALITY" live={asLive(d)} sub={typeof st.avg_score === 'number' ? `avg ${st.avg_score.toFixed(2)}` : null} onReload={reload}>
      <State e={e} loading={loading} n={typeof st.n === 'number' ? st.n : (d ? 1 : 0)} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>alert threshold</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={st.alerting ? 'var(--red)' : 'var(--green)'}>{st.alerting ? 'ALERTING' : 'ok'}</Tag>
            <Tag>{typeof st.threshold === 'number' ? st.threshold.toFixed(2) : '—'}</Tag>
          </span>
        </Row>
      )}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={thr} onChange={(ev) => setThr(ev.target.value)} placeholder="0.0–1.0" style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={apply}>set threshold</button>
      </div>
    </Card>
  );
}

/* ── Interop ───────────────────────────────────────────── */
/* HUD-v3 C10 — Mesh peers. The A2A peer registry (allowlist + one-time shared secret)
   is admin-guarded and had no control surface (only the inbox did). Surfaces the
   allowlisted peers (secret masked to a hint), a remove control, and an add-peer flow
   that shows the shared secret ONCE (mirrors the backend's return-once contract). */
export function MeshPeersPanel() {
  const { d, e, loading, reload } = useApi('/api/a2a/peers', true, true);  // admin-guarded
  const peers = arr(d, 'peers');
  const [pid, setPid] = useState('');
  const [name, setName] = useState('');
  const [secret, setSecret] = useState(null);
  const add = () => {
    if (!pid.trim()) return;
    actA('/api/a2a/peers', { peer_id: pid.trim(), name: name.trim() }, (r) => {
      setSecret(r && r.secret ? r.secret : null); setPid(''); setName(''); reload();
    });
  };
  return (
    <Card title="MESH PEERS" live={asLive(d)} sub={d ? `${peers.length} allowlisted` : null} onReload={reload}>
      {/* H563: where a peer reaches this hub, as the hub reports it */}
      {d?.listener?.note && <div role="status" style={{ ...noteS, marginBottom: 6, color: d.listener.network ? 'var(--amber)' : 'var(--ink-2)' }}>{d.listener.note}</div>}
      <State e={e} loading={loading} n={peers.length} />
      {peers.slice(0, 12).map((p, i) => (
        <Row key={p.peer_id ?? i}>
          <span style={{ ...(p.name ? noteS : mono), color: 'var(--ink-2)' }}>{p.name || p.peer_id}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {p.secret_hint && <Tag>{p.secret_hint}</Tag>}
            {/* H563: a credential is not permission — suspend a peer without revoking it */}
            <button className="tool-btn" title={p.allowed === false ? 'suspended: allow again' : 'suspend this peer'}
              onClick={() => actA('/api/a2a/peers/' + encodeURIComponent(p.peer_id) + '/policy', { allowed: p.allowed === false }, reload)}>
              {p.allowed === false ? 'allow' : 'suspend'}</button>
            <button className="tool-btn" title="remove" onClick={() => apiDelete('/api/a2a/peers/' + encodeURIComponent(p.peer_id), { admin: true }).then(reload).catch(() => {})}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={pid} onChange={(ev) => setPid(ev.target.value)} placeholder="peer_id" style={{ ...inpS, ...MONO, flex: 1 }} />
        <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="name" style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={add}>add</button>
      </div>
      {secret && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>shared secret (shown once): <span style={mono}>{secret}</span></div>}
    </Card>
  );
}
/* HUD-v3 (Oracle bridge) — truth-sync reconciler. The Oracle keeps the repo's "truth"
   docs synced from GitHub and flags local/remote conflicts; it had no UI. This shows the
   watcher status + conflict list, with sync-now and clear-resolved. GET status/conflicts
   open · sync + resolve admin. */
export function OraclePanel() {
  const { d, e, loading, reload } = useApi('/api/oracle/status');
  const conflicts = arr(d, 'conflicts');
  const syncNow = () => actA('/api/oracle/sync', {}, reload);
  const clearResolved = () => actA('/api/oracle/conflicts/resolve', {}, reload);
  return (
    <Card title="ORACLE SYNC" live={asLive(d)} sub={d ? (d.watcher_running ? 'watching' : 'idle') + (d.last_checked ? ' · ' + d.last_checked : '') : null} onReload={reload}>
      <State e={e} loading={loading} n={conflicts.length} />
      {conflicts.slice(0, 10).map((c, i) => (
        <Row key={c.file_path ?? i}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{c.file_path}</span>
          <span style={{ marginLeft: 'auto' }}><Tag c={c.resolved ? 'var(--green)' : 'var(--amber)'}>{c.resolved ? 'resolved' : 'conflict'}</Tag></span>
        </Row>
      ))}
      {conflicts.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)', marginTop: 6 }}>in sync · no conflicts</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <button className="tool-btn" onClick={syncNow}>sync now</button>
        {conflicts.length > 0 && <button className="tool-btn" onClick={clearResolved}>clear resolved</button>}
      </div>
    </Card>
  );
}

/* HUD-v3 §4.4 — Mic Satellites. The H12.8 satellite hub ("pair a phone/device as a mic
   satellite", shared-GPU inference) had no UI — pairing was a stub. This is the real
   flow: list paired satellites, pair a new one, unpair. All user-guarded. */
export function SatellitesPanel() {
  const { d, e, loading, reload } = useApi('/api/satellites');  // user-guard
  const sats = arr(d, 'satellites');
  const [sid, setSid] = useState('');
  const pair = () => { if (!sid.trim()) return; act('/api/satellites/register', { satellite_id: sid.trim(), meta: {} }, () => { setSid(''); reload(); }); };
  const unpair = (id) => apiDelete('/api/satellites/' + encodeURIComponent(id)).then(reload).catch(() => {});
  return (
    <Card title="MIC SATELLITES" live={asLive(d)} sub={d ? `${sats.length} paired` : null} onReload={reload}>
      <State e={e} loading={loading} n={sats.length} />
      {sats.slice(0, 10).map((s, i) => (
        <Row key={s.id ?? i}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{s.id}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {s.kind && <Tag>{s.kind}</Tag>}
            <button className="tool-btn" title="unpair" onClick={() => unpair(s.id)}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={sid} onChange={(ev) => setSid(ev.target.value)} placeholder="device id (pair a phone as a mic)" style={{ ...inpS, ...MONO, flex: 1 }} />
        <button className="tool-btn" onClick={pair}>pair</button>
      </div>
      {sats.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>no satellites · pair a phone/device to use it as a mic</div>}
    </Card>
  );
}
export function A2AInboxPanel() {
  const { d, e, loading, reload } = useApi('/api/a2a/inbox');
  const items = arr(d, 'inbox', 'tasks');
  const [peersOpen, setPeersOpen] = useState(false);
  const [peers, setPeers] = useState([]);
  const [peerId, setPeerId] = useState('');
  const [peerUrl, setPeerUrl] = useState('');
  const [peerToken, setPeerToken] = useState('');
  const [keepToken, setKeepToken] = useState(false);
  const [allowLan, setAllowLan] = useState(false);
  const [timeoutSec, setTimeoutSec] = useState(60);
  const [caps, setCaps] = useState('');
  const [tenant, setTenant] = useState('');
  const [knownAs, setKnownAs] = useState('');
  const [peerNote, setPeerNote] = useState(null);
  const loadPeers = () => {
    apiGet('/api/a2a/peers', { admin: true })
      .then((r) => setPeers(arr(r, 'peers')))
      .catch((err) => setPeerNote(`refused · ${refusalReason(err, 'could not load peers')}`));
  };
  const togglePeers = () => {
    const next = !peersOpen;
    setPeersOpen(next);
    setPeerNote(null);
    if (next) loadPeers();
  };
  const saveOutbound = () => {
    const id = peerId.trim();
    const url = peerUrl.trim();
    if (!id || !url) return;
    setPeerNote(null);
    const body = {
      url,
      ...(peerToken.trim() ? { token: peerToken.trim() } : {}),
      keep_token: keepToken,
      allow_lan: allowLan,
      timeout: Math.max(5, Math.min(90, Number(timeoutSec) || 60)),
      capabilities: caps.split(',').map((s) => s.trim()).filter(Boolean),
      tenant: tenant.trim(),
      ...(knownAs.trim() ? { known_as: knownAs.trim() } : {}),
    };
    apiPut(`/api/a2a/peers/${encodeURIComponent(id)}/outbound`, body, { admin: true })
      .then(() => { setPeerToken(''); setPeerNote(`outbound configured · ${id}`); loadPeers(); })
      .catch((err) => setPeerNote(`refused · ${refusalReason(err, 'outbound failed')}`));
  };
  const clearOutbound = (id) => {
    setPeerNote(null);
    apiDelete(`/api/a2a/peers/${encodeURIComponent(id)}/outbound`, { admin: true })
      .then(() => { setPeerNote(`outbound cleared · ${id}`); loadPeers(); })
      .catch((err) => setPeerNote(`refused · ${refusalReason(err, 'clear failed')}`));
  };
  return <Card title="A2A APPROVAL INBOX" live={asLive(d)} sub={items.length} onReload={reload}>
    <State e={e} loading={loading} n={items.length} />
    <PeerTasks rows={items} reload={reload} />
    <SentTasks />
    <Row>
      <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>a peer's task does nothing until you decide</span>
      <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={togglePeers}>{peersOpen ? 'hide peers' : 'outbound peers'}</button>
    </Row>
    {peersOpen && (
      <div style={{ marginTop: 6, paddingTop: 6, borderTop: '1px solid var(--panel-line)' }}>
        {peers.map((p, idx) => (
          <Row key={p.peer_id || idx}>
            <span style={mono}>{p.peer_id}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{(p.outbound && p.outbound.url) || 'inbound only'}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
              <button className="tool-btn" onClick={() => { setPeerId(p.peer_id || ''); setPeerUrl((p.outbound && p.outbound.url) || ''); setAllowLan(!!(p.outbound && p.outbound.allow_lan)); setKnownAs((p.outbound && p.outbound.known_as) || ''); }}>select</button>
              <PeerSteps peer={p} say={setPeerNote} reload={loadPeers} />
              {p.outbound && p.outbound.url && (
                <button className="tool-btn" onClick={() => clearOutbound(p.peer_id)}>clear outbound</button>
              )}
            </span>
          </Row>
        ))}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 6 }}>
          <Row>
            <input aria-label="peer id" placeholder="peer id" value={peerId} onChange={(ev) => setPeerId(ev.target.value)} style={{ ...inpS, ...MONO, width: 120 }} />
            <input aria-label="peer outbound url" placeholder="https://peer.example.test" value={peerUrl} onChange={(ev) => setPeerUrl(ev.target.value)} style={{ ...inpS, flex: 1 }} />
          </Row>
          <Row>
            <input aria-label="peer bearer token" type="password" autoComplete="off" placeholder={knownAs.trim() ? 'the secret that hub showed for this one' : 'bearer token (optional, never echoed)'} value={peerToken} onChange={(ev) => setPeerToken(ev.target.value)} style={{ ...inpS, flex: 1 }} />
            <input aria-label="peer timeout" type="number" min={5} max={90} value={timeoutSec} onChange={(ev) => setTimeoutSec(Number(ev.target.value))} style={{ ...inpS, width: 64 }} />
          </Row>
          <Row>
            <input aria-label="peer capabilities" placeholder="capabilities (comma-separated)" value={caps} onChange={(ev) => setCaps(ev.target.value)} style={{ ...inpS, flex: 1 }} />
            <input aria-label="peer tenant" placeholder="tenant (optional)" value={tenant} onChange={(ev) => setTenant(ev.target.value)} style={{ ...inpS, width: 110 }} />
          </Row>
          <Row>
            {/* H246: another Nerva gets signed tasks, and answers when its owner has decided. */}
            <input aria-label="this hub's id there" placeholder="for another Nerva: this hub's id there" value={knownAs} onChange={(ev) => setKnownAs(ev.target.value)} style={{ ...inpS, flex: 1 }} />
          </Row>
          <Row>
            <label style={{ fontSize: 'var(--n-fs-meta)', display: 'flex', gap: 4, alignItems: 'center' }}><input type="checkbox" checked={keepToken} onChange={(ev) => setKeepToken(ev.target.checked)} /> keep stored token</label>
            <label style={{ fontSize: 'var(--n-fs-meta)', display: 'flex', gap: 4, alignItems: 'center' }}><input type="checkbox" checked={allowLan} onChange={(ev) => setAllowLan(ev.target.checked)} /> allow LAN literal</label>
            <button className="tool-btn" style={{ marginLeft: 'auto' }} disabled={!peerId.trim() || !peerUrl.trim()} onClick={saveOutbound}>save outbound</button>
          </Row>
        </div>
        {peerNote && <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: opensWith(peerNote, 'refused') ? 'var(--red)' : 'var(--green)' }}>{peerNote}</div>}
      </div>
    )}
  </Card>;
}
/* ── Observe / Eval ────────────────────────────────────── */
function EvalPanel() {
  const { d, e, loading, reload } = useApi('/api/eval/datasets');
  const ds = arr(d, 'datasets');
  const [open, setOpen] = useState(null);   // dataset name whose runs are expanded
  const [runs, setRuns] = useState([]);
  const [cmp, setCmp] = useState(null);
  const showRuns = (name) => {
    if (open === name) { setOpen(null); setCmp(null); return; }
    setOpen(name); setCmp(null);
    apiGet('/api/eval/datasets/' + encodeURIComponent(name) + '/runs?limit=6').then((r) => setRuns(arr(r, 'runs'))).catch(() => setRuns([]));
  };
  const compare = () => {
    if (!open || runs.length < 2) return;
    const idOf = (r) => r.run_id || r.id || r.ts;
    apiGet(`/api/eval/datasets/${encodeURIComponent(open)}/compare?a=${encodeURIComponent(idOf(runs[1]))}&b=${encodeURIComponent(idOf(runs[0]))}`).then(setCmp).catch(() => setCmp(null));
  };
  return <Card title="EVAL DATASETS" live={asLive(d)} sub={ds.length} onReload={reload}>
    <State e={e} loading={loading} n={ds.length} />
    {ds.slice(0, 8).map((x, i) => <Row key={i}>
      <span style={{ ...mono, cursor: 'pointer', color: open === x.name ? 'var(--accent)' : 'var(--ink)' }} onClick={() => showRuns(x.name)} title="show recent runs">{x.name}</span>
      <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>v{x.latest_version ?? x.version ?? '?'} · {x.cases ?? x.count ?? '?'}</span>
      <Btn onClick={() => act('/api/eval/datasets/run', { name: x.name }, reload)}>run</Btn></Row>)}
    {open && <div style={{ marginTop: 6 }}>
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{open.toUpperCase()} · RECENT RUNS</div>
      {runs.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>no recorded runs</div>}
      {runs.map((r, i) => <Row key={i}><span style={mono}>{r.run_id || r.id ? String(r.run_id || r.id).slice(0, 19) : showStamp(r.ts)}</span>
        <span style={{ marginLeft: 'auto', ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>μ {r.mean_score ?? r.score ?? '—'}</span></Row>)}
      {runs.length >= 2 && <button className="tool-btn" style={{ marginTop: 6 }} onClick={compare}>compare last two</button>}
      {cmp && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
        {/* WFL-078/PNB-018: the API emits `regressed`/`improved` (lists of case
            names) — the old `regressions`/`improvements` keys made a real
            regression render as "0 regression(s)". */}
        <span style={{ color: (cmp.score_delta ?? 0) >= 0 ? 'var(--green)' : 'var(--red)' }}>Δ score {cmp.score_delta ?? '—'}</span>
        <span style={{ color: 'var(--ink-2)' }}> · {(cmp.regressed || []).length} regression(s) · {(cmp.improved || []).length} improvement(s)</span>
        {(cmp.regressed || []).slice(0, 4).map((g, i) => <div key={i} style={{ color: 'var(--red)' }}>− {(typeof g === 'string' ? g : g.case || g.prompt || g.id || '').toString().slice(0, 48)}</div>)}
      </div>}
    </div>}
  </Card>;
}
export function ReviewPanel() {
  const { d, e, loading, reload } = useApi('/api/review/queue?status=pending');
  const q = arr(d, 'queue', 'items');
  /* DRA-52 — `POST /api/review/{item_id}/dataset` (H9.3b) shipped with no caller anywhere, so
     a reviewed turn could be voted on but never promoted into an eval dataset. */
  const [note, setNote] = useState(null);   // {id, ok, text} — last promotion outcome
  /* The refusal has to be shown, not swallowed. This route really does refuse: WFL-088 rejects
     an item with no prompt rather than minting a case that replays empty and scores a fabricated
     1.0. `apiPost` throws on a 4xx (failMutation is `: never`), so without the onErr arg `act`'s
     own `.catch(() => {})` eats it and the button reads as success — precisely the swallowed
     mutation this file warns about at the `act`/`actA` definitions. */
  const promote = (id) => act(
    `/api/review/${id}/dataset`, {},
    (r) => { setNote({ id, ok: true, text: `→ ${r?.dataset || 'dataset'} v${r?.version ?? '?'}` }); reload(); },
    (err) => setNote({ id, ok: false, text: `refused · ${err?.status || 'error'}` }),
  );
  return <Card title="REVIEW QUEUE" live={asLive(d)} sub={q.length} onReload={reload}>
    <State e={e} loading={loading} n={q.length} />
    {q.slice(0, 10).map((it, i) => {
      const id = it.id || it.trace_id;
      return <Row key={i}><span style={{ fontSize: 'var(--n-fs-meta)' }}>{(it.text_preview || it.preview || it.text || '').slice(0, 38)}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center' }}>
          {note && note.id === id && <span style={{ fontSize: 'var(--n-fs-meta)', color: note.ok ? 'var(--green)' : 'var(--red)' }}>{note.text}</span>}
          {it.in_dataset
            ? <Tag c="var(--green)">in dataset</Tag>
            : <button className="tool-btn" title="promote to eval dataset" onClick={() => promote(id)}>⇪</button>}
          <button className="tool-btn" onClick={() => act(`/api/review/${id}/vote`, { verdict: 'up' }, reload)}>👍</button>
          <button className="tool-btn" onClick={() => act(`/api/review/${id}/vote`, { verdict: 'down' }, reload)}>👎</button>
        </span></Row>;
    })}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
      ⇪ promotes a reviewed turn into the `review_flagged` eval dataset (H9.3b). An item with no
      prompt is refused rather than replayed empty (WFL-088); a refusal shows on its own row.
    </div>
  </Card>;
}
/* H417 — Usage: what was used over a period, with which tools and when, and below it the totals
   since the ledger began, by agent, model and place. */
function UsagePage() {
  return <><UsageInsights /><TurnLimits /><UsagePanel /></>;
}
function APMPanel() {
  // Main's measured usage/billing view (totals, locality, agents, models) and, below it,
  // H443's one conversation's usage by purpose — its turns and the reviews made for it.
  return <>
    <UsagePanel />
    <Card title="SESSION USAGE" live="live"><SessionUsage /></Card>
  </>;
}

/* ── Autonomy ──────────────────────────────────────────── */
function SchedulePanel() {
  const [text, setText] = useState('every weekday at 7am'); const [out, setOut] = useState(null);
  return <Card title="NL SCHEDULING" live={'live'}>
    <input value={text} onChange={(e) => setText(e.target.value)} style={{ width: '100%', background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 6, ...noteS }} />
    <button className="tool-btn" style={{ marginTop: 6 }} onClick={() => act('/api/schedule/parse', { text }, (r) => setOut(r))}>parse → cron</button>
    {out && <div style={{ ...(!out.cron && out.error ? noteS : mono), fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{out.cron || out.error || (out.at ? showStamp(out.at) : JSON.stringify(out))}</div>}
  </Card>;
}

/** What a round of a heartbeat said, or why it said nothing. */
const roundText = (r) => r?.result || (r?.status === 'executed' ? 'It has nothing to check, or it is turned off.' : r?.status === 'skipped' ? 'Not run: Nerva is stopped or paused.' : 'It did not finish. The log says why.');
/** What became of it: a round that was for no place says nothing. */
function roundSent(r) {
  if (r.delivery === 'sent') return 'sent to you';
  if (r.delivery === 'quiet') return 'not sent: quiet hours';
  if (r.delivery === 'stopped') return 'not sent: the emergency stop is on';
  return r.delivery === 'failed' ? `not sent everywhere: ${arr(r, 'problems').join('; ')}` : '';
}
function HeartbeatPanel() {
  const { d, e, loading, reload } = useApi('/heartbeat/status');
  const last = useApi('/heartbeat/last', true, true);
  const list = [...arr(d, 'heartbeats'), ...arr(d, 'stopped')];
  const [said, setSaid] = useState<{ id: string; text: string } | null>(null);
  const hb = (id, op) => actA('/heartbeat/' + encodeURIComponent(id) + '/' + op, {}, (r) => {
    if (op === 'run') setSaid({ id, text: roundText(r) });
    all();
  }, (err) => setSaid({ id, text: refusalReason(err) }));
  const all = () => { reload(); last.reload(); };
  return <Card title="HEARTBEATS" live={asLive(d)} sub={list.length} onReload={all}>
    <State e={e} loading={loading} n={list.length} />
    {list.map((h) => { const id = h.agent_id; const on = Boolean(h.next_run); const round = last.d?.rounds?.[id]; return <React.Fragment key={id}><Row>
      <span style={mono}>{id}</span>
      <Tag c={on ? 'var(--green)' : 'var(--ink-2)'}>{on ? 'scheduled' : 'stopped'}</Tag>
      <span title={h.trigger} style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{on ? `next ${showStamp(h.next_run)}` : h.trigger}</span>
      <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
        <button className="tool-btn" title="run once now" onClick={() => hb(id, 'run')}>▶ now</button>
        {on ? <button className="tool-btn" title="stop schedule" onClick={() => hb(id, 'stop')}>⏹</button>
          : <button className="tool-btn" title="start schedule" onClick={() => hb(id, 'start')}>⏵</button>}
      </span></Row>
      {round && <details style={{ ...noteS, color: 'var(--ink-2)', marginBottom: 6 }}>
        <summary>{`last ${showStamp(round.at)}`}{roundSent(round) && ' · '}{roundSent(round)}</summary>
        <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{roundText(round)}</div>
      </details>}
    </React.Fragment>; })}
    {last.e && <div style={{ ...noteS, color: 'var(--ink-2)', marginTop: 6 }}>{last.status === 401 || last.status === 403 ? 'What the last rounds said is shown to the owner only.' : 'What the last rounds said could not be read.'}</div>}
    {last.d && !Object.keys(last.d.rounds || {}).length && <div style={{ ...noteS, color: 'var(--ink-2)', marginTop: 6 }}>No round was made since Nerva started.</div>}
    {said && <div role="status" style={{ ...noteS, color: 'var(--ink-2)', marginTop: 6, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{said.id}: {said.text}</div>}
  </Card>;
}
/** What became of a transcript's action items: how many wait for the owner, and why the others do not. */
function transcriptOutcome(r) {
  const items = arr(r, 'items');
  const found = `${items.length} action item(s)`;
  if (typeof r?.enqueued !== 'number') return `${found} · preview only (queue offline)`;
  const refused = items.filter((it) => it.queued === false);
  const why = [...new Set(refused.map((it) => it.detail || it.reason || 'no reason given'))].join('; ');
  return `${found} · ${r.enqueued} waiting for approval` + (refused.length ? ` · ${refused.length} refused: ${why}` : '');
}
function TranscriptPanel() {
  const [text, setText] = useState('');
  const [src, setSrc] = useState('');
  const [out, setOut] = useState(null);
  const ingest = () => { if (!text.trim()) return; setOut('extracting…'); act('/api/transcripts/ingest', { transcript: text, source: src }, (r) => { setOut(r); setText(''); }); };
  return <Card title="TRANSCRIPT → TASKS" live={'live'}>
    <textarea value={text} onChange={(ev) => setText(ev.target.value)} placeholder="paste a meeting transcript — action items land in the approval queue, nothing executes" style={taS} />
    <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
      <input value={src} onChange={(ev) => setSrc(ev.target.value)} placeholder="source (optional)" style={{ ...inpS, flex: 1 }} />
      <button className="tool-btn" onClick={ingest}>ingest</button>
    </div>
    {out != null && (typeof out === 'string' ? <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{out}</div>
      : <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>
        {transcriptOutcome(out)}
        {(out.items || out.tasks || []).slice(0, 5).map((it, i) => <div key={i} style={{ color: 'var(--ink-2)' }}>· {(it.title || it.text || it).toString().slice(0, 60)}</div>)}
      </div>)}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>governed — every item is an ask-tier task you approve (H12.25)</div>
  </Card>;
}
function EscalationPanel() {
  const { d, e, loading, reload } = useApi('/api/autonomy/escalation/targets');
  const targets = arr(d, 'targets');
  const [msg, setMsg] = useState('');
  const [out, setOut] = useState(null);
  const send = () => { if (!msg.trim()) return; actA('/api/autonomy/escalate', { message: msg.trim() }, (r) => { setOut(r); setMsg(''); }); };
  return <Card title="ESCALATION" live={asLive(d)} sub={targets.length + ' ch'} onReload={reload}>
    <State e={e} loading={loading} n={targets.length} />
    <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>{targets.map((tg, i) => <Tag key={i} c="var(--accent-light)">{tg.channel || tg}</Tag>)}</div>
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={msg} onChange={(ev) => setMsg(ev.target.value)} placeholder="escalation message" onKeyDown={(ev) => { if (ev.key === 'Enter') send(); }} style={{ ...inpS, flex: 1 }} />
      <button className="tool-btn" onClick={send}>send</button>
    </div>
    {out && <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{JSON.stringify(out).slice(0, 140)}</div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>governed channels only (H12.11) · admin</div>
  </Card>;
}
function TemplatesPanel() {
  const { d, e, loading, reload } = useApi('/api/agent-templates');
  const tpls = arr(d, 'templates');
  const [name, setName] = useState('');
  const [out, setOut] = useState(null);
  const inst = (tpl) => act('/api/agent-templates/instantiate', { template: tpl.id || tpl.name || tpl, name: name || undefined }, (r) => setOut(r.config || r));
  return <Card title="AGENT TEMPLATES" live={asLive(d)} sub={tpls.length} onReload={reload}>
    <State e={e} loading={loading} n={tpls.length} />
    {tpls.slice(0, 8).map((tp, i) => <Row key={i}><span style={{ ...mono, color: 'var(--accent-light)' }}>{tp.id || tp.name || tp}</span><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{(tp.description || tp.role || '').slice(0, 36)}</span><Btn onClick={() => inst(tp)}>instantiate</Btn></Row>)}
    <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="new agent name (optional)" style={{ ...inpS, width: '100%', marginTop: 8 }} />
    {out && <Json v={out} />}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>a preview of an agents.yaml config + SOUL skeleton — create the agent from the Agents roster (+ New agent), which keeps it (H10.29, H202)</div>
  </Card>;
}

/* ── Build ─────────────────────────────────────────────── */
/* HUD-v3 C7 (workflow runtime management). WorkflowBuilderPanel covers create/edit;
   this is the missing management surface for the 0.34 runtime: list registered
   pipelines (built-in + user-defined), run one, delete a user-defined one.
   GET open · run user-guard · delete admin. */
export function WorkflowsPanel() {
  const { d, e, loading, reload } = useApi('/api/workflows');
  const rows = arr(d, 'workflows');
  const [out, setOut] = useState(null);
  const run = (id) => { setOut('running ' + id + '…'); act('/api/workflows/run', { pipeline_id: id, input: '' }, (r) => setOut(r && r.ok !== false ? 'ran ' + id + ' · ok' : 'run failed')); };
  const del = (id) => apiDelete('/api/workflows/' + encodeURIComponent(id), { admin: true }).then(reload).catch(() => {});
  return (
    <Card title="WORKFLOWS" live={asLive(d)} sub={d ? `${rows.length} pipelines` : null} onReload={reload}>
      <State e={e} loading={loading} n={rows.length} />
      {rows.slice(0, 12).map((w, i) => (
        <Row key={w.id ?? i}>
          <span style={{ ...noteS, color: 'var(--ink-2)' }}>{w.name || w.id}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag>{(w.steps || []).length} steps</Tag>
            <button className="tool-btn" onClick={() => run(w.id)}>run</button>
            <button className="tool-btn" title="delete" onClick={() => del(w.id)}>✕</button>
          </span>
        </Row>
      ))}
      {out && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{out}</div>}
    </Card>
  );
}
/* DRA-28 — this replaces the read-only `StepGenPanel`, whose caption told the
   owner to "paste into the workflow builder": a builder that only existed in the
   legacy v1 surface (agents/web/static/workflows.js), never in the default v2
   HUD. NOTE for the next reader: the route-parity gate is blind to this gap —
   `/api/workflows` and `/api/workflows/{id}` already had GET/run/delete callers,
   and the legacy v1 file counts as a client, so nothing flagged the missing
   create/edit path. Generate → add to draft → save closes it. */
const stepFromCfg = (cfg, steps) => {
  const n = steps.length;
  const step: any = {
    id: 's' + (n + 1),
    // `WorkflowStep.from_dict` does d["agent_id"] — a missing key is a 422, so it is always present.
    agent_id: cfg.agent || '',
    prompt_template: cfg.prompt || '{_input}',
    // chain onto the previous step so the DAG is valid on the very first save
    depends_on: n ? [steps[n - 1].id] : [],
  };
  if (cfg.kind && cfg.kind !== 'agent') step.kind = cfg.kind;   // to_dict omits kind==='agent'
  if (cfg.kind === 'transform') step.transform = { op: cfg.transform || 'summarize' };
  return step;
};
export function WorkflowBuilderPanel() {
  const { d, e, loading, reload } = useApi('/api/workflows');
  const rows = arr(d, 'workflows');
  const [desc, setDesc] = useState('');
  const [gen, setGen] = useState(null);
  const [wid, setWid] = useState('');
  const [name, setName] = useState('');
  const [desc2, setDesc2] = useState('');
  const [stepsText, setStepsText] = useState('[]');
  const [existing, setExisting] = useState(false);
  const [note, setNote] = useState('');

  const parseSteps = () => {
    let parsed;
    try { parsed = JSON.parse(stepsText); } catch { return null; }
    return Array.isArray(parsed) ? parsed : null;
  };
  const generate = () => {
    if (!desc.trim()) return;
    setNote('generating…');
    act('/api/workflows/step/generate', { description: desc },
      (r) => { setGen((r && r.step) || r); setNote(''); },
      (err) => setNote(`refused · ${err?.message || 'generate_failed'}`));
  };
  const addStep = () => {
    if (!gen) return;
    const steps = parseSteps();
    if (steps === null) { setNote('steps must be a JSON array'); return; }
    setStepsText(JSON.stringify(steps.concat([stepFromCfg(gen, steps)]), null, 2));
    setNote('');
  };
  const pick = (id) => {
    const w = rows.find((row) => String(row.id) === id);
    if (!w) { setWid(''); setName(''); setDesc2(''); setStepsText('[]'); setExisting(false); setNote(''); return; }
    setWid(w.id); setName(w.name || ''); setDesc2(w.description || '');
    setStepsText(JSON.stringify(w.steps || [], null, 2)); setExisting(true); setNote('');
  };
  const save = () => {
    const steps = parseSteps();
    if (steps === null) { setNote('steps must be a JSON array'); return; }
    const id = wid.trim();
    if (!id) { setNote('an id is required'); return; }
    const body = { id, name, description: desc2, steps };
    setNote('saving…');
    // apiPost/apiPut THROW on 4xx — a silent admin write is exactly the bug this
    // catch exists to prevent (422 invalid workflow definition / 401 no token).
    const sent = existing
      ? apiPut('/api/workflows/' + encodeURIComponent(id), body, { admin: true })
      : apiPost('/api/workflows', body, { admin: true });
    sent
      .then((r: any) => { setNote(`saved · ${(r && r.id) || id}`); setExisting(true); reload(); })
      .catch((err) => setNote(`refused · ${err?.message || 'save_failed'}`));
  };

  return <Card title="WORKFLOW BUILDER" live={asLive(d)} sub={d ? `${rows.length} pipelines` : null} onReload={reload}>
    <State e={e} loading={loading} n={undefined} />
    <textarea
      aria-label="workflow step description"
      value={desc}
      onChange={(ev) => setDesc(ev.target.value)}
      placeholder="describe the workflow step — e.g. 'have vision summarize the week's research and hand it to veronica'"
      style={{ ...taS, minHeight: 48 }}
    />
    <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap' }}>
      <button className="tool-btn" type="button" onClick={generate}>generate step</button>
      <button className="tool-btn" type="button" disabled={!gen} onClick={addStep} aria-label="add step to draft">add step to draft</button>
    </div>
    {gen != null && <Json v={gen} max={110} />}
    <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '10px 0 4px' }}>DRAFT</div>
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
      <select aria-label="workflow to edit" value={existing ? wid : ''} onChange={(ev) => pick(ev.target.value)} style={inpS}>
        <option value="">new workflow…</option>
        {rows.map((w, i) => <option key={w.id ?? i} value={w.id}>{w.name || w.id}</option>)}
      </select>
      <input aria-label="workflow draft id" value={wid} onChange={(ev) => setWid(ev.target.value)} placeholder="id" style={{ ...inpS, ...MONO }} />
      <input aria-label="workflow draft name" value={name} onChange={(ev) => setName(ev.target.value)} placeholder="name" style={inpS} />
      <input aria-label="workflow draft description" value={desc2} onChange={(ev) => setDesc2(ev.target.value)} placeholder="description" style={inpS} />
    </div>
    <textarea
      aria-label="workflow draft steps"
      value={stepsText}
      onChange={(ev) => setStepsText(ev.target.value)}
      spellCheck={false}
      style={{ ...codeS, marginTop: 6 }}
    />
    <button className="tool-btn" style={{ marginTop: 6 }} type="button" onClick={save} aria-label="save workflow">
      {existing ? 'save workflow (update)' : 'save workflow'}
    </button>
    {note && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'refused', 'steps must') ? 'var(--red)' : 'var(--accent-light)', marginTop: 6 }}>{note}</div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>generate → add to draft → save (admin) · the steps JSON is the editor of record for router/critic/loop/subflow configs (H10.7)</div>
  </Card>;
}
/* DRA-08 Phase 3, console half. `SandboxExecuteBody.tools` was added so the governed
   ToolRPC runtime finally gets a production caller, and until now nothing could set it:
   the flag existed on the route and on no button. The checkbox below is that caller.

   Three refusals matter, and each gets its own words rather than a generic failure:
     · 422 — the pipeline is python-only, so shell + tools is refused, not silently
       downgraded to an ungoverned run;
     · 503 — `orch.tool_rpc` is missing. The route deliberately does NOT fall back to
       `execute_python` here, because a silent fallback would run the very same code
       WITHOUT the governance the checkbox was ticked to get. The panel says that;
     · 403 — the sandbox itself is DEV_MODE-gated, as before.
   `/sandbox/status` carries an additive `tool_rpc: {available, tools}` block, so the
   checkbox can be disabled with the backend's own reason instead of offering a control
   that is guaranteed to 503. */
export function SandboxPanel() {
  const { d: st, reload } = useApi('/sandbox/status');
  /* K3 — the owner's window onto their OWN session kernel. The route takes no id:
     it derives the key from this request's authority, so there is nothing here that
     could address someone else's interpreter. `kernel: null` therefore means "you
     have none", never "none exist". */
  const { d: ks, reload: reloadKernels } = useApi('/sandbox/kernels');
  const [code, setCode] = useState('');
  const [lang, setLang] = useState('python');
  const [tools, setTools] = useState(false);
  const [out, setOut] = useState(null);
  const [resetNote, setResetNote] = useState('');
  const rpc = (st && st.tool_rpc) || null;
  const rpcAvailable = !!(rpc && rpc.available);
  const sessionMode = ks?.mode === 'session';
  const kernel = (ks && ks.kernel) || null;
  const resetKernel = () => {
    setResetNote('resetting…');
    apiPost<{ reset?: boolean; reason?: string }>('/sandbox/kernels/reset', {})
      .then((res) => {
        /* A successful call over an empty seat is NOT a failure, and a failed call
           is NOT an empty seat. Saying "reset" for both would teach an owner to
           distrust the button on the one day it mattered. */
        setResetNote(res?.reason === 'teardown_unconfirmed'
          ? 'reset UNCONFIRMED — the kernel may still be running; retry reset'
          : res?.reset ? 'kernel destroyed — the next cell starts over'
            : 'nothing to reset · ' + (res?.reason || 'no kernel was running'));
        reloadKernels();
      })
      .catch((err) => setResetNote('reset UNCONFIRMED · ' + refusalReason(err, err?.message || '')
        + ' — the kernel may still be running; check status'));
  };
  const run = () => {
    if (!code.trim()) return;
    setOut('running…');
    apiPost('/sandbox/execute', { code, language: lang, tools })
      .then(setOut)
      .catch((err) => setOut(
        err?.status === 403 ? 'sandbox disabled — set DEV_MODE=1 on the server'
          : err?.status === 400 ? 'refused · ' + refusalReason(err, 'not run')
          : err?.status === 422 ? 'refused · ' + refusalReason(err, 'tool_rpc_pipeline_python_only') + ' — the governed pipeline is python-only'
          : err?.status === 503 ? 'refused · ' + refusalReason(err, 'tool_rpc unavailable') + ' — NOT run ungoverned as a fallback'
          : 'offline · ' + refusalReason(err, err?.message || '')));
  };
  const insecure = st?.insecure_host_exec;
  const shellWithTools = tools && lang !== 'python';
  return <Card title="SANDBOX" live={asLive(st)} sub={st ? (st.backend || st.active_backend || (st.docker ? 'docker' : 'subprocess')) : null} onReload={reload}>
    {insecure && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginBottom: 6 }}>⚠ host-exec fallback active — code runs WITHOUT isolation</div>}
    <textarea value={code} onChange={(ev) => setCode(ev.target.value)} placeholder={lang === 'python' ? 'print("hello from the sandbox")' : 'echo hello'} style={codeS} spellCheck={false} />
    <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      <select value={lang} onChange={(ev) => setLang(ev.target.value)} style={inpS}><option value="python">python</option><option value="shell">shell</option></select>
      <label style={{ ...noteS, fontSize: 'var(--n-fs-meta)', display: 'flex', alignItems: 'center', gap: 4, color: rpcAvailable ? 'var(--ink-2)' : 'var(--ink-2)' }}
        title={rpcAvailable ? 'run through the governed ToolRPC pipeline (python only)' : 'the governed runtime is not attached on this server — the route would refuse with 503'}>
        <input type="checkbox" checked={tools} disabled={!rpcAvailable} onChange={(ev) => setTools(ev.target.checked)} />
        governed tools
      </label>
      <button className="tool-btn" onClick={run}>execute</button>
    </div>
    {shellWithTools && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>shell + governed tools will be refused 422 — the pipeline is python-only</div>}
    {out != null && (typeof out === 'string' ? <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{out}</div>
      : <>
        <Json v={(out.stdout || out.output || '') + (out.stderr ? '\n[stderr] ' + out.stderr : '') || out} />
        {/* Only rendered when the governed run actually reported them — an absent
            `tool_calls` is not zero tool calls, it is a run that never went through
            the pipeline, and a "0 tools" line would read as governed and idle. */}
        {(out.tool_calls != null || out.timed_out != null) && (
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>governed</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              {out.tool_calls != null && <Tag>{out.tool_calls} tool calls</Tag>}
              {out.timed_out != null && <Tag c={out.timed_out ? 'var(--red)' : 'var(--green)'}>{out.timed_out ? 'timed out' : 'completed'}</Tag>}
            </span>
          </Row>
        )}
      </>)}
    {ks && <div style={{ marginTop: 8, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>
      <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>session kernel</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
          <Tag c={sessionMode ? 'var(--green)' : 'var(--ink-2)'}>{ks.mode || 'unknown'}</Tag>
          {!sessionMode && ks.reason && <Tag>{ks.reason}</Tag>}
        </span>
      </Row>
      {kernel ? <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>yours</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
          {kernel.machine && <Tag>on {kernel.machine}</Tag>}
          <Tag>{kernel.cells_run} cells</Tag>
          <Tag>idle {Math.round(kernel.idle_seconds)}s</Tag>
          <Tag c={kernel.quarantined ? 'var(--amber)' : kernel.alive ? 'var(--green)' : 'var(--red)'}>
            {kernel.quarantined ? 'teardown unconfirmed' : kernel.alive ? 'alive' : 'gone'}
          </Tag>
        </span>
      </Row>
        : <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
          {sessionMode ? 'no kernel yet — the first cell starts one' : 'each call runs in its own container'}
        </div>}
      {sessionMode && <button className="tool-btn" style={{ marginTop: 6 }} onClick={resetKernel}>reset kernel</button>}
      {resetNote && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>{resetNote}</div>}
    </div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
      Docker-isolated execution, audited (DEV_MODE gate){rpc && !rpcAvailable ? ' · governed tools unavailable on this server' : ''}
    </div>
  </Card>;
}

/* DRA-06 — 0.65 screen reflex, console half. The capture-to-answer core
   (agents/core/screen_reflex.py) had no product caller at all; POST
   /api/screen/reflex is its first one. Honest scope: the OS-level screen grab
   and the 0.64 global hotkey that fires it are host-gated and NOT shipped here;
   the panel says so, and names the HUD's own shortcut (screen-ask.tsx, which
   also holds the capture used below). What the console can really
   produce is bytes: a picked file, a pasted screenshot, or getDisplayMedia where
   the browser offers it. The route refuses a non-loopback VLM with a 503, so the
   screen never leaves the host; this panel shows that posture up front. */
export function ScreenReflexPanel() {
  const vlm = useApi('/api/vlm/status');
  const [img, setImg] = useState('');
  const [imgName, setImgName] = useState('');
  const [question, setQuestion] = useState('');
  const [mode, setMode] = useState('answer');
  const [out, setOut] = useState(null);
  const [note, setNote] = useState('');
  const canCapture = canCaptureScreen();
  const configured = !!vlm.d && vlm.d.configured === true;
  const isLocal = configured && vlm.d.local === true;
  const policyMessages = policyNotices(vlm.d, out);
  const generated = out?.ok === true && out?.generated === true;

  const load = (bytes, label) => { setImg(bytes); setImgName(label || 'screenshot'); setOut(null); setNote(''); };
  const readBlob = (blob, label) => {
    imageBase64(blob).then((bytes) => load(bytes, label))
      .catch((err) => setNote(`refused · ${err?.message || 'unreadable picture'}`));
  };
  const onPaste = (ev) => {
    const f = ev.clipboardData && ev.clipboardData.files && ev.clipboardData.files[0];
    if (f) readBlob(f, f.name || 'pasted screenshot');
  };
  const capture = async () => {
    try {
      load(await captureScreen(), 'screen capture');
    } catch (err: any) {
      setNote(`refused · screen capture unavailable (${err?.message || 'denied'})`);
    }
  };
  const observe = () => {
    if (!configured || !isLocal || !img) return;
    setOut(null);
    setNote('observing…');
    // apiPost THROWS on the route's 503s (no VLM / non-loopback VLM) — without
    // this catch the button would read as a silent success.
    apiPost('/api/screen/reflex', { image_base64: img, question, mode })
      .then((r) => { setOut(r); setNote(''); })
      .catch((err) => setNote(`refused · ${err?.message || 'reflex_failed'}`));
  };

  const elements = arr(out, 'elements');
  return <Card
    title="SCREEN REFLEX"
    live={asLive(vlm.d, configured && isLocal)}
    sub={vlm.d ? (configured ? `${vlm.d.backend} · ${vlm.d.default_model || 'model unset'}` : 'no VLM') : null}
    onReload={vlm.reload}
  >
    {vlm.d && !configured && (
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>
        {visionRefusal(vlm.d)}
      </div>
    )}
    {configured && !isLocal && (
      <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginBottom: 6 }}>
        {visionRefusal(vlm.d)}
      </div>
    )}
    {policyMessages.map((message) => <div key={message} role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>{message}</div>)}
    <div onPaste={onPaste}>
      <input
        aria-label="screenshot image file"
        type="file"
        accept="image/*"
        onChange={(ev) => { const f = ev.target.files && ev.target.files[0]; if (f) readBlob(f, f.name); }}
        style={{ ...inpS, width: '100%' }}
      />
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        {img ? `loaded · ${imgName}` : 'pick a screenshot, or paste one here (⌘/Ctrl+V)'}
      </div>
    </div>
    <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      {canCapture && <button className="tool-btn" type="button" onClick={capture} aria-label="capture screen">capture screen</button>}
      <select aria-label="reflex mode" value={mode} onChange={(ev) => setMode(ev.target.value)} style={inpS}>
        <option value="answer">answer</option>
        <option value="ground">ground</option>
      </select>
      <button className="tool-btn" type="button" disabled={!configured || !isLocal || !img} onClick={observe} aria-label="observe screen">observe screen</button>
    </div>
    <input
      aria-label="reflex question"
      value={question}
      onChange={(ev) => setQuestion(ev.target.value)}
      placeholder="question (optional) — e.g. what is this error asking me to do?"
      style={{ ...inpS, width: '100%', marginTop: 6 }}
    />
    {generated && (
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink)', marginTop: 8, whiteSpace: 'pre-wrap' }}>{out.answer}</div>
    )}
    {generated && out.mode === 'ground' && elements.map((el, i) => (
      <Row key={`${el.label}:${i}`}>
        <span style={{ ...noteS, color: 'var(--accent-light)' }}>{`${el.label} · (${el.x}, ${el.y})`}</span>
        <span style={{ marginLeft: 'auto' }}><Tag>{el.source || 'vlm'}</Tag></span>
      </Row>
    ))}
    {out && !generated && (
      <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 8 }}>{typeof out.reason === 'string' && out.reason.trim() ? out.reason.slice(0, 500) : 'no answer'}</div>
    )}
    {note && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'refused') ? 'var(--red)' : 'var(--amber)', marginTop: 6 }}>{note}</div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
      screen bytes are held in memory and sent to the local VLM on the Nerva server · {displayChord(chordOf(loadOverrides(), 'session.screen'))} captures
      and answers over any HUD page (change it under Keyboard shortcuts) · a global hotkey from other programs + the OS-level grab stay host-gated
    </div>
  </Card>;
}

/* ── Agents ops ────────────────────────────────────────── */
export function LearningPanel() {
  const { d, e, loading, reload } = useApi('/learning');
  const cands = arr(d, 'promotion_suggestions', 'promotion_candidates', 'candidates');
  const [agent, setAgent] = useState('');
  const [note, setNote] = useState('');
  /* DRA-41 — the H20.4 self-evolution trigger, beside its promotion twin: the
     trajectory→prompt-optimization mechanism had no caller anywhere in the
     product. Both halves land in the same gated decision inbox; approval routes
     the owner to the prompt-VC commit, it does not hot-swap a live prompt. */
  const [evolveNote, setEvolveNote] = useState('');
  // What the suggestions rest on: how many answers were counted, and what went wrong for whom.
  const counted = d?.stats;
  const hints = Object.entries(d?.optimizations || {}).filter(([, hint]) => typeof hint === 'string' && hint) as [string, string][];
  const promote = (id) => { if (!id) return; actA('/learning/promote', { bench_agent: id }, (r) => { setNote(r?.promoted ? 'promoted ' + id : 'not promoted'); setAgent(''); reload(); }); };
  return <Card title="LEARNING · BENCH" live={asLive(d)} sub={cands.length} onReload={reload}>
    <State e={e} loading={loading} n={cands.length} />
    {typeof counted?.total_interactions === 'number' && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
      {counted.total_interactions === 0 ? <>No answers counted yet.</> : <>{counted.total_interactions} answers counted, {Math.floor(100 * counted.successful / counted.total_interactions)}% without an error.</>}</div>}
    {hints.map(([id, hint]) => <details key={id}><summary style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }}>What went wrong for {id}</summary>
      <pre style={{ ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '4px 0' }}>{hint}</pre></details>)}
    {cands.slice(0, 8).map((c, i) => { const id = c.agent || c.bench_agent || c.id || (typeof c === 'string' ? c : ''); return <Row key={i}><span style={mono}>{id}</span><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{c.trigger || c.reason || c.uses || ''}</span><Btn onClick={() => promote(id)}>promote</Btn></Row>; })}
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={agent} onChange={(ev) => setAgent(ev.target.value)} placeholder="bench agent id (e.g. bruce)" style={{ ...inpS, ...MONO, flex: 1 }} />
      <button className="tool-btn" onClick={() => promote(agent.trim().toLowerCase())}>promote</button>
    </div>
    <div style={{ display: 'flex', gap: 8, marginTop: 6, alignItems: 'center' }}>
      <button className="tool-btn" onClick={() => actA('/api/learning/propose', {}, reload)}>propose promotions</button>
      <button
        className="tool-btn"
        onClick={() => {
          setEvolveNote('proposing…');
          // apiPost THROWS on the route's 503 (no orchestrator) — without onErr
          // this button would read as a silent success.
          actA('/api/learning/evolve', {},
            (r) => { setEvolveNote(`${r?.count ?? 0} prompt optimization(s) proposed`); reload(); },
            (err) => {
              const status = Number(err?.status);
              setEvolveNote(`refused${Number.isFinite(status) ? ` · HTTP ${status}` : ''}`);
            });
        }}
      >propose prompt optimizations</button>
      {note && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)' }}>{note}</span>}
      {evolveNote && <span role="status" style={{ fontSize: 'var(--n-fs-meta)', color: opensWith(evolveNote, 'refused') ? 'var(--red)' : 'var(--ink-2)' }}>{evolveNote}</span>}
    </div>
  </Card>;
}
/* ── Admin ─────────────────────────────────────────────── */
const MODEL_ACTIONS = defineStrings({
  en: { configure: 'configure', load: 'load', unload: 'unload' },
  ro: { configure: 'Selectare', load: 'Încărcare', unload: 'Eliberare' },
});
const MODEL_STATES = defineStrings({
  en: { loaded: 'loaded', ready: 'ready', unavailable: 'unavailable', 'residency unknown': 'residency unknown', 'availability unknown': 'availability unknown' },
  ro: { loaded: 'încărcat', ready: 'disponibil', unavailable: 'indisponibil',
    'residency unknown': 'încărcare necunoscută', 'availability unknown': 'disponibilitate necunoscută' },
});

export function LMStudioPanel() {
  const { d, e, loading, reload } = useApi('/api/models/local', true, true);
  const ro = useRomanian();
  /* VLM leg of the local-model surface: user-guarded GET /api/vlm/status. The
     backend deliberately reports reachable:null (no probe) — render "not probed",
     never up/down. */
  const vlm = useApi('/api/vlm/status');
  const vlmD = vlm.d;
  const models = e ? [] : arr(d, 'models');
  const [providerFilter, setProviderFilter] = useState('');
  const [search, setSearch] = useState('');
  const providers = [...new Set(models.map((m) => String(m.provider || 'unknown')))].sort();
  const shown = models.filter((m) => (!providerFilter || String(m.provider || 'unknown') === providerFilter)
    && `${m.name || ''} ${m.id || ''}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const unknown = ro ? 'necunoscut' : 'unknown';
  const count = (value, zero = false) => Number.isSafeInteger(value) && (zero ? value >= 0 : value > 0)
    ? value.toLocaleString(ro ? 'ro-RO' : 'en-US') : unknown;
  const bytes = (value) => {
    if (!Number.isSafeInteger(value) || value < 0) return unknown;
    const exact = `${count(value, true)} ${ro ? 'octeți' : 'bytes'}`;
    if (value < 1024 ** 2) return exact;
    const gib = value >= 1024 ** 3;
    const size = (value / (gib ? 1024 ** 3 : 1024 ** 2))
      .toLocaleString(ro ? 'ro-RO' : 'en-US', { maximumFractionDigits: 1 });
    return `${size} ${gib ? 'GiB' : 'MiB'} (${exact})`;
  };
  const named = (value) => typeof value === 'string' && value.trim() ? value : unknown;
  const reported = (value) => typeof value === 'boolean'
    ? (value ? (ro ? 'da' : 'yes') : (ro ? 'nu' : 'no')) : unknown;
  const [note, setNote] = useState('');
  const [blocked, setBlocked] = useState(null);        // H382: a load that needs other models gone first
  const measurement = useMeasurement(reload);
  const say = (r) => { setNote(typeof r === 'object' ? (r.detail || r.status || (r.ok ? 'ok' : JSON.stringify(r).slice(0, 60))) : String(r)); reload(); };
  const runAction = (label, path, id, provider = '', extra = {}) => {
    setBlocked(null);
    const action = pick(MODEL_ACTIONS, ro ? 'ro' : 'en')[label] || label;
    setNote(`${action}…`);
    const body = provider ? { model: id, provider } : { model: id, ...extra };
    apiPost(path, body, { admin: true }).then(say).catch((err) => {
      const status = Number(err?.status);
      const room = readNoRoom(err, id);
      if (room) setBlocked(room);
      setNote((room?.reason || localModelRefusal(err)
        || `${action} ${ro ? 'a eșuat' : 'failed'}${Number.isFinite(status) ? ` · HTTP ${status}` : ''}`.slice(0, 80))
        + wentForIt(err, ro));
      reload();
    });
  };
  return <Card title={ro ? 'MODELE LOCALE' : 'LOCAL MODELS'} live={asLive(e ? null : d)} sub={models.length + (ro ? ' modele' : ' models')} onReload={reload}>
    <State e={e} loading={loading} n={models.length} />
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
      <label>{ro ? 'Furnizor' : 'Provider'}{' '}<select aria-label={ro ? 'Furnizor' : 'Provider'} value={providerFilter}
        onChange={(ev) => setProviderFilter(ev.target.value)}>
        <option value="">{ro ? 'Toți furnizorii' : 'All providers'}</option>
        {providers.map((provider) => <option key={provider} value={provider}>{provider}</option>)}
      </select></label>
      <label>{ro ? 'Caută modele' : 'Search models'}{' '}<input type="search" aria-label={ro ? 'Caută modele' : 'Search models'}
        value={search} onChange={(ev) => setSearch(ev.target.value)} style={inpS} /></label>
    </div>
    <FreeMemory memory={d?.memory} ro={ro} />
    <MakeRoom blocked={blocked} ro={ro} onLoad={(id) => runAction('load', '/api/llm/load', id, '', { make_room: true })} />
    {models.length > 0 && <div style={{ ...noteS, color: 'var(--ink-2)', marginBottom: 6 }}>
      {ro ? `${shown.length} din ${models.length} modele` : `${shown.length} of ${models.length} models`}
    </div>}
    {shown.map((m) => {
      const id = String(m.id || m.name || '');
      const provider = String(m.provider || 'unknown');
      const lmStudioLifecycle = provider.trim().toLowerCase() === 'lm-studio';
      const key = `${provider}:${id}`;
      const status = localModelStatus(m);
      const statusLabel = pick(MODEL_STATES, ro ? 'ro' : 'en')[status] || status;
      const statusColor = status === 'loaded' ? 'var(--green)'
        : status.includes('unknown') ? 'var(--amber)'
          : 'var(--ink-2)';
      const controls = m.controls || {};
      const fitness = readFitness(m.fitness);
      const details = m.details && typeof m.details === 'object' && !Array.isArray(m.details) ? m.details : {};
      const facts = [
        [ro ? 'Context încărcat (tokeni)' : 'Loaded context (runtime)', count(details.context_tokens)],
        [ro ? 'Context maxim din catalog (tokeni)' : 'Catalog maximum context', count(details.max_context_tokens)],
        [ro ? 'Dimensiune în catalog' : 'Catalog size', bytes(details.size_bytes)],
        [ro ? 'Memorie video utilizată' : 'Resident VRAM (runtime)', bytes(details.vram_bytes)],
        [ro ? 'Parametri' : 'Parameters', named(details.parameters)],
        [ro ? 'Cuantizare' : 'Quantization', named(details.quantization)],
        [ro ? 'Acceptă imagini' : 'Vision', reported(details.vision)],
        [ro ? 'Antrenat să folosească instrumente, conform furnizorului' : 'Tool-use training (provider-reported)', reported(details.tool_use)],
      ];
      return <div key={key}><Row>
        <span style={{ ...mono, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{id}</span>
        {m.name && m.name !== id && <span style={{ ...noteS, color: 'var(--ink-2)' }}>{m.name}</span>}
        <Tag>{provider}</Tag>
        <Tag c={statusColor}>{statusLabel}</Tag>
        {m.configured === true && <Tag c="var(--accent-light)">{ro ? 'implicit' : 'configured'}</Tag>}
        <FitnessTag fitness={fitness} ro={ro} />
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
          {controls.can_configure === true && m.configured !== true && <button
            className="tool-btn"
            title={ro ? `Alege ${key} ca model implicit` : `configure ${key}`}
            onClick={() => runAction('configure', '/api/models/local/switch', id, provider)}
          >{ro ? 'Alege ca implicit' : 'set default'}</button>}
          {fitness && m.available !== false && <button
            className="tool-btn" disabled={measurement.running}
            title={ro ? `Măsoară ${key} pe acest calculator: durează minute și încarcă modelul` : `measure ${key} on this computer: it takes minutes and loads the model`}
            onClick={() => measurement.start(provider, id)}
          >{ro ? 'Măsoară' : 'measure'}</button>}
          {lmStudioLifecycle && controls.can_load === true && <button
            className="tool-btn"
            title={ro ? `Încarcă ${key}` : `load ${key}`}
            onClick={() => runAction('load', '/api/llm/load', id)}
          >▶</button>}
          {lmStudioLifecycle && controls.can_unload === true && <button
            className="tool-btn"
            title={ro ? `Eliberează memoria ocupată de ${key}` : `unload ${key}`}
            onClick={() => runAction('unload', '/api/llm/unload', id)}
          >⏏</button>}
        </span>
      </Row>
        <details style={{ margin: '0 0 8px 8px' }}>
          <summary>{ro ? 'Detalii' : 'Details'}</summary>
          <div style={{ ...mono, overflowWrap: 'anywhere', whiteSpace: 'normal' }}>
            {ro ? 'ID exact al modelului' : 'Exact model ID'}: {id}
          </div>
          {facts.map(([label, value]) => <div key={label} style={{ ...noteS, color: 'var(--ink-2)' }}>{label}: {value}</div>)}
          <FitnessFacts fitness={fitness} ro={ro} />
        </details>
      </div>;
    })}
    <MeasurementLine run={measurement.run} error={measurement.error} stop={measurement.stop} ro={ro} />
    {note && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{note}</div>}
    {vlmD && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: vlmD.configured ? 'var(--ink-2)' : 'var(--ink-2)', marginTop: 6 }}>
      VLM · {vlmD.configured
        ? `${vlmD.backend} · ${vlmD.default_model || (ro ? 'fără model implicit' : 'no default model')} · ${vlmD.local ? 'local' : ro ? 'la distanță' : 'remote'} · ${ro ? 'conexiune neverificată' : 'reachable not probed'}`
        : `${ro ? 'oprit' : 'off'} · ${vlmD.reason || (ro ? 'neconfigurat' : 'not configured')}`}
    </div>}
    {models.length > 0 && <div data-testid="set-default-scope" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{ro
      ? 'Butonul „Alege ca implicit” setează două lucruri: modelul și serverul lui ca server principal. Nerva pornește apoi numai cu acel server, chiar dacă rulează și celălalt. Ca să aleagă din nou singură (întâi LM Studio, apoi Ollama), pune llm.backend_type pe auto în Setări sau scrie nerva config set llm.backend_type auto.'
      : 'The button "set default" sets two things: the model, and its server as the main one. From then on Nerva uses that server alone as the main one, also when the other runs. To let it choose again (LM Studio first, then Ollama), set llm.backend_type to auto in Settings, or type nerva config set llm.backend_type auto.'}</div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>{ro
      ? 'Modelul implicit poate fi diferit de cel încărcat în memorie. Butoanele disponibile depind de furnizor.'
      : 'configured routing is independent from provider-reported residency · lifecycle actions follow backend capabilities'}</div>
  </Card>;
}
/* DRA-29 — browser-picked images are sent as data: URIs to the strict-loopback
   describe route. The destination and optional policy warnings are visible
   before submission; non-loopback configuration is refused by both UI and route. */
export const VLM_MAX_IMAGES = 8;
const VLM_MAX_IMAGE_BYTES = 4 * 1024 * 1024;
export function VlmDescribePanel() {
  const { d: vlmD, e, loading, reload } = useApi('/api/vlm/status');
  const [prompt, setPrompt] = useState('');
  const [images, setImages] = useState<Array<{ name: string; data: string }>>([]);
  const [out, setOut] = useState(null);
  const [note, setNote] = useState('');
  const configured = !!vlmD && vlmD.configured === true;
  const isLocal = configured && vlmD.local === true;
  const destination = configured ? String(vlmD.base_url || 'an unnamed endpoint') : '';
  const policyMessages = [...new Set([vlmD?.data_policy_note, vlmD?.warning, vlmD?.retry_notice,
    out?.data_policy_note, out?.warning, out?.retry_notice, out?.size_notice]
    .filter((value) => typeof value === 'string' && value.trim()).map((value) => value.trim().slice(0, 500)))];
  const described = out?.ok === true && typeof out?.response === 'string' && !!out.response.trim();

  const addFiles = (files) => {
    const picked = Array.from(files || []);
    if (!picked.length) return;
    const skipped: string[] = [];
    const taking: any[] = [];
    picked.forEach((f: any) => {
      if (f.size > VLM_MAX_IMAGE_BYTES) { skipped.push(`${f.name} · over 4 MB`); return; }
      if (images.length + taking.length >= VLM_MAX_IMAGES) { skipped.push(`${f.name} · over the ${VLM_MAX_IMAGES}-image limit`); return; }
      taking.push(f);
    });
    setNote(skipped.length ? `skipped · ${skipped.join(' · ')}` : '');
    taking.forEach((f: any) => {
      const take = (result: string) => {
        if (!result.startsWith('data:')) return;
        setImages((prev) => (prev.length >= VLM_MAX_IMAGES ? prev : prev.concat([{ name: f.name || 'image', data: result }])));
      };
      if (isSvg(f)) {
        rasterizeSvg(f).then(take, () => setNote(`skipped · ${f.name} · the SVG could not be drawn`));
        return;
      }
      const reader = new FileReader();
      reader.onload = () => take(String(reader.result || ''));
      reader.readAsDataURL(f);
    });
  };

  const describe = () => {
    if (!configured || !isLocal || !prompt.trim() || !images.length) return;
    setOut(null);
    setNote('describing…');
    apiPost('/api/vlm/describe', { prompt, images: images.map((i) => i.data), model: '' })
      .then((r: any) => {
        setOut(r);
        const success = r?.ok === true && typeof r?.response === 'string' && !!r.response.trim();
        const reason = typeof r?.error === 'string' ? r.error : typeof r?.reason === 'string' ? r.reason : '';
        setNote(success ? '' : `describe failed${reason.trim() ? ` · ${reason.trim().slice(0, 500)}` : ' · no answer'}`);
      })
      .catch((err) => {
        const status = Number(err?.status);
        setOut(null);
        setNote(`describe failed${Number.isFinite(status) ? ` · HTTP ${status}` : ''}`);
      });
  };

  return <Card
    title="VLM · DESCRIBE"
    live={asLive(vlmD, configured && isLocal)}
    sub={vlmD ? (configured ? `${vlmD.backend} · ${vlmD.default_model || 'model unset'}` : 'no VLM') : null}
    onReload={reload}
  >
    <State e={e} loading={loading} n={null} />
    {vlmD && !configured && (
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>
        VLM off · {vlmD.reason || 'not configured'} — configure JARVIS_VLM_BACKEND / JARVIS_VLM_URL
      </div>
    )}
    {configured && isLocal && (
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
        {destination} · loopback · reachable not probed
      </div>
    )}
    {configured && !isLocal && (
      <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginBottom: 6 }}>
        refused · {destination} is not loopback — a local VLM on the Nerva server is required
      </div>
    )}
    {policyMessages.map((message) => <div key={message} role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 6 }}>{message}</div>)}
    <input
      aria-label="image files to describe"
      type="file"
      accept="image/*"
      multiple
      onChange={(ev) => { addFiles(ev.target.files); }}
      style={{ ...inpS, width: '100%' }}
    />
    {images.map((im, i) => (
      <Row key={`${im.name}:${i}`}>
        <span style={{ ...mono, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{im.name}</span>
        <Btn onClick={() => setImages(images.filter((_, j) => j !== i))}>remove</Btn>
      </Row>
    ))}
    <input
      aria-label="describe prompt"
      value={prompt}
      maxLength={4000}
      onChange={(ev) => setPrompt(ev.target.value)}
      placeholder="prompt — e.g. what does this receipt total?"
      style={{ ...inpS, width: '100%', marginTop: 6 }}
    />
    <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center' }}>
      <button
        className="tool-btn"
        type="button"
        disabled={!configured || !isLocal || !prompt.trim() || !images.length}
        onClick={describe}
        title={configured && !isLocal ? 'refused · destination must be loopback' : 'describe the picked image(s)'}
      >describe</button>
      <span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{images.length}/{VLM_MAX_IMAGES} image(s)</span>
    </div>
    {described && (
      <>
        <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink)', marginTop: 8, whiteSpace: 'pre-wrap' }}>{out.response}</div>
        <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>model · {out.model || 'unnamed'}</div>
      </>
    )}
    {note && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: opensWith(note, 'refused', 'describe failed') ? 'var(--red)' : 'var(--amber)', marginTop: 6 }}>{note}</div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
      images are read in the browser into data: URIs — the backend rejects file paths, so no host file can be smuggled through this control
    </div>
  </Card>;
}
export { AuthProfilesPanel };
export function OAuthPanel() {
  const { d, e, loading, reload } = useApi('/api/oauth/status');
  /* same dead-fallback bug: /api/oauth/status returns a bare {service: {...}} map */
  const fromArr = arr(d, 'services');
  const svcs = fromArr.length ? fromArr : Object.entries(d || {}).filter(([, v]) => v && typeof v === 'object').map(([k, v]: [string, any]) => ({ service: k, ...(v || {}) }));
  const [renewed, setRenewed] = useState(null);
  /* The sign-in happens in another tab: back in this window the state is read again. */
  useEffect(() => {
    window.addEventListener('focus', reload);
    return () => window.removeEventListener('focus', reload);
  }, [reload]);
  const renew = (name) => {
    setRenewed(null);
    actA('/api/oauth/refresh?service=' + name, {},
      (r) => { setRenewed(r && r.ok ? `${name} · renewed` : `refused · ${name} · ${(r && r.error) || 'not renewed'}`); reload(); },
      (err) => setRenewed(`refused · ${name} · ${refusalReason(err, 'not renewed')}`));
  };
  const [nousProfile, setNousProfile] = useState('default');
  const [nousState, setNousState] = useState(null);
  const [nousLogin, setNousLogin] = useState(null);
  const [nousNote, setNousNote] = useState(null);
  const prof = () => nousProfile.trim() || 'default';
  const loadNous = () => {
    setNousNote(null);
    apiGet(`/api/oauth/nous/status?profile=${encodeURIComponent(prof())}`, { admin: true })
      .then((r) => setNousState(r))
      .catch((err) => setNousNote(`refused · ${(err && err.body && err.body.error) || refusalReason(err, 'Nous status unavailable')}`));
  };
  const startNous = () => {
    setNousNote(null);
    actA('/api/oauth/nous/login', { profile: prof() },
      (r) => { setNousLogin(r); setNousNote(`enter code ${(r && r.user_code) || ''} at Nous Portal, then poll`); },
      (err) => setNousNote(`refused · ${(err && err.body && err.body.error) || refusalReason(err, 'Nous login unavailable')}`));
  };
  const pollNous = () => {
    if (!nousLogin || !nousLogin.login_id) return;
    setNousNote(null);
    actA('/api/oauth/nous/poll', { profile: prof(), login_id: nousLogin.login_id },
      (r) => {
        if (r && r.state === 'complete') {
          setNousLogin(null);
          setNousNote('Nous device sign-in complete');
          loadNous();
        } else if (r && r.state === 'expired') {
          setNousLogin(null);
          setNousNote('Nous login code expired · start again');
        } else {
          setNousNote(`pending · retry after ${(r && r.retry_after) || 5}s`);
        }
      },
      (err) => setNousNote(`refused · ${(err && err.body && err.body.error) || refusalReason(err, 'Nous poll failed')}`));
  };
  const logoutNous = () => {
    setNousNote(null);
    actA('/api/oauth/nous/logout', { profile: prof() },
      () => { setNousLogin(null); setNousNote('Nous credentials cleared'); loadNous(); },
      (err) => setNousNote(`refused · ${(err && err.body && err.body.error) || refusalReason(err, 'Nous logout failed')}`));
  };
  return <Card title="OAUTH" live={asLive(d)} sub={svcs.length} onReload={reload}>
    <State e={e} loading={loading} n={svcs.length} />
    {svcs.slice(0, 8).map((s, i) => <Row key={i}><span style={mono}>{s.service || s.label || s.key}</span>
      <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center' }}>
        <Tag c={s.connected ? 'var(--green)' : s.missing_permission ? 'var(--amber)' : 'var(--ink-2)'}>{signInWord(s)}</Tag>
        {s.connected ? <button className="tool-btn" aria-label={`refresh ${s.service || s.key}`} onClick={() => renew(s.service || s.key)}>refresh</button>
          : arr(s, 'needs').length ? <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>set <span style={mono}>{s.needs.join(', ')}</span> first</span> : null}
        {s.configured && <AccountConnect service={s.service || s.key} name={s.service || s.key} connected={!!s.connected} progress={s.sign_in} poll={reload} onChanged={() => {}} />}
      </span></Row>)}
    {renewed && <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: opensWith(renewed, 'refused') ? 'var(--red)' : 'var(--ink-2)' }}>{renewed}</div>}
    <div style={{ marginTop: 8, paddingTop: 6, borderTop: '1px solid var(--panel-line)' }}>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>Nous Portal</span>
        <input aria-label="Nous profile" value={nousProfile} onChange={(ev) => setNousProfile(ev.target.value)} placeholder="default" style={{ ...inpS, width: 96 }} />
        {nousState && (
          <Tag c={nousState.usable ? 'var(--green)' : nousState.authenticated ? 'var(--amber)' : 'var(--ink-2)'}>
            {nousState.usable ? 'usable' : nousState.authenticated ? 'reauth needed' : 'signed out'}
          </Tag>
        )}
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
          <button className="tool-btn" onClick={loadNous}>check Nous</button>
          <button className="tool-btn" onClick={startNous}>Nous login</button>
          {nousState && nousState.authenticated && <button className="tool-btn" onClick={logoutNous}>Nous logout</button>}
        </span>
      </Row>
      {nousLogin && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
          <span style={mono}>code: {nousLogin.user_code}</span> ·{' '}
          <a href={nousLogin.verification_uri_complete || nousLogin.verification_uri} target="_blank" rel="noopener noreferrer">open Nous Portal</a>
          <button className="tool-btn" style={{ marginLeft: 8 }} onClick={pollNous}>poll Nous</button>
        </div>
      )}
      {nousNote && <div role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 4, color: opensWith(nousNote, 'refused') ? 'var(--red)' : 'var(--ink-2)' }}>{nousNote}</div>}
    </div>
  </Card>;
}
const splitTags = (text: string) => text.split(',').map((s) => s.trim()).filter(Boolean);
/* A list typed as comma-separated text. The text stays as typed while it is edited: built
   again from the list on each keystroke it lost every space and comma just typed, so an entry
   with spaces in it (security.credential_bindings) could not be written at all. */
function TagsField({ name, val, on, style }: { name: string; val: any; on: (v: string[]) => void; style: any }) {
  const shown = Array.isArray(val) ? val.join(', ') : (val || '');
  const [text, setText] = useState(shown);
  // A value that did not come from this box (a reset, an import, a reload) replaces the text.
  const current = splitTags(text).join(', ') === splitTags(shown).join(', ') ? text : shown;
  return <input aria-label={'value of ' + name} value={current} title={current}
    onChange={(e) => { setText(e.target.value); on(splitTags(e.target.value)); }} style={style} />;
}
function settingsField(it, val, on, suggest?: string[]) {
  const ip = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: '3px 6px', ...mono, fontSize: 'var(--n-fs-meta)' };
  // H613: a text setting with known choices (voice.tts_voice: the Piper voices, the command
  // provider) offers them, and still takes any value typed.
  if (suggest && suggest.length && (it.kind === 'text' || !it.kind)) {
    const id = 'suggest-' + it.key;
    return <>
      <input list={id} aria-label={'value of ' + it.key} value={val == null ? '' : val} onChange={(e) => on(e.target.value)} style={{ ...ip, width: 150 }} />
      <datalist id={id} data-testid={id}>{suggest.map((o) => <option key={o} value={o} />)}</datalist>
    </>;
  }
  switch (it.kind) {
    case 'toggle': return <input type="checkbox" checked={!!val} onChange={(e) => on(e.target.checked)} />;
    case 'select': {
      // A saved value that is not on offer now (H459: the trigger of a missing plugin) is shown, not the first choice.
      const opts = it.opts || [];
      const shown = val == null || val === '' || opts.some((o) => String(o) === String(val)) ? opts : [val, ...opts];
      return <select value={val} onChange={(e) => on(e.target.value)} style={ip}>{shown.map((o) => <option key={o} value={o}>{o}</option>)}</select>;
    }
    case 'number': case 'slider': return <input type="number" value={val} onChange={(e) => on(e.target.value === '' ? '' : Number(e.target.value))} style={{ ...ip, width: 84 }} />;
    case 'tags': return <TagsField name={it.key} val={val} on={on} style={{ ...ip, width: 150 }} />;
    // A JSON setting is edited as JSON and saved parsed (H340 review: skills.template_vars
    // saved from a text box was a string the hub ignored). Text that does not parse is sent
    // as typed, so the hub's refusal names what is wrong.
    case 'json': return <textarea aria-label={'json value of ' + it.key} defaultValue={typeof val === 'string' ? val : JSON.stringify(val === undefined ? {} : val)} onChange={(e) => { try { on(JSON.parse(e.target.value)); } catch { on(e.target.value); } }} rows={2} style={{ ...ip, width: 220 }} />;
    default: return <input value={val == null ? '' : val} onChange={(e) => on(e.target.value)} style={{ ...ip, width: 150 }} />;
  }
}
export function SettingsPanel() {
  const { d, e, loading, reload } = useApi('/api/admin/settings');
  const [billingView, setBillingView] = useState(false);
  const [ownerView, setOwnerView] = useState(false);      // H268/H632: one value by name, the source map
  // H165 — a setting FLAGS.md documents links to its section: its cost, at the toggle.
  const costs = sectionIndex(useApi('/api/help/docs').d, 'flags');
  // H613 — the voices this hub can speak with (Piper models, the command provider).
  const voiceCaps: any = useApi('/api/voice/capabilities').d;
  const voiceChoices: string[] = Array.isArray(voiceCaps?.voices) ? voiceCaps.voices.filter((v) => typeof v === 'string') : [];
  // Howard's model: the ones Ollama has on this machine that can answer a message.
  const localModels: any = useApi('/api/models/local', true, true).d;
  const howardChoices: string[] = Array.isArray(localModels?.models) ? localModels.models
    .filter((m: any) => m?.provider === 'ollama' && m.available === true && !m.cloud && !m.embedding && typeof m.id === 'string')
    .map((m: any) => m.id) : [];
  const [dirty, setDirty] = useState<Record<string, any>>({});
  const [saved, setSaved] = useState(null);
  const [savedKeys, setSavedKeys] = useState<string[]>([]);      // H207: what the last save changed, by name
  const [refused, setRefused] = useState<string[]>([]);
  // H262 — the categories a save sent to Approvals instead (a retention write that deletes
  // deeper than approved: 202, its retention keys queued, the rest written).
  const [sent, setSent] = useState<string[]>([]);
  // H268 — the saved settings only the next start reads, named by the hub.
  const [atRestart, setAtRestart] = useState<string[]>([]);
  const [counts, setCounts] = useState<string[]>([]);            // H672: when the last save counts
  const [retentionTick, setRetentionTick] = useState(0);
  // H157 — one search across every category (key or label), a reset per category, and a
  // configuration moved between boxes as JSON (SettingsTransfer).
  // H207 — the page address may name one setting: it is searched for, marked and focused.
  const [linked, setLinked] = useState(() => linkedSetting());
  const [query, setQuery] = useState(linked);
  useEffect(() => {
    const onHash = () => {
      const name = linkedSetting();
      if (name) { setLinked(name); setQuery(name); setBillingView(false); setOwnerView(false); }
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  const linkedRow = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const row = d ? linkedRow.current : null;
    if (!row) return;
    row.scrollIntoView?.({ block: 'center' });
    row.querySelector<HTMLElement>('input, select, textarea')?.focus({ preventScroll: true });
  }, [linked, !d]);
  const cats = d && typeof d === 'object' ? d : {};
  const shownCats = Object.entries(cats)
    .map(([cat, items]: [string, any]) => [cat, (items || []).filter((it) => settingMatches(cat, it, query))] as [string, any[]])
    .filter(([, items]) => items.length > 0);
  const nMatches = shownCats.reduce((n, [, items]) => n + items.length, 0);
  // Edits kept under a search: saved with the rest, and counted so the owner knows.
  const visible = new Set(shownCats.flatMap(([cat, items]) => items.map((it) => `${cat}.${it.key}`)));
  const nHidden = Object.entries(dirty).reduce((n, [cat, o]) => n + Object.keys(o).filter((k) => !visible.has(`${cat}.${k}`)).length, 0);
  // A reset or an import changes the stored values: unsaved edits of those categories are
  // dropped, or "save" would write the old values back over them (review-H157 m3).
  const dropDirty = (cats: string[]) => setDirty((p) => { const n = { ...p }; for (const c of cats) delete n[c]; return n; });
  // H259: a reset (one category or all) or an undo re-reads the list of resets.
  const [resetTick, setResetTick] = useState(0);
  const afterReset = (cats: string[]) => { dropDirty(cats); setResetTick((n) => n + 1); setRetentionTick((n) => n + 1); reload(); };
  const setVal = (cat, key, v) => setDirty((p) => {
    // An edit that comes back to the stored value is no change, so nothing is sent for it.
    const stored = (cats[cat] || []).find((it) => it.key === key);
    const rest = { ...(p[cat] || {}), [key]: v };
    if (stored && JSON.stringify(stored.value) === JSON.stringify(v)) delete rest[key];
    const next = { ...p, [cat]: rest };
    if (!Object.keys(rest).length) delete next[cat];
    return next;
  });
  const valOf = (cat, it) => (dirty[cat] && it.key in dirty[cat]) ? dirty[cat][it.key] : it.value;
  const nDirty = Object.values(dirty).reduce((a, o) => a + Object.keys(o).length, 0);
  // H378 — a model choice the hub's selection guards ask about (a very expensive model, a
  // vendor that trains on prompts) keeps its edits and opens a confirmation; confirming sends
  // the category again with the owner's flags.
  const guard = useSelectionGuard();
  // What was saved waits when this answer says so: one put back as the hub started with it does not.
  const stillAtRestart = (keys: string[], waiting: string[]) =>
    setAtRestart((p) => [...new Set([...p.filter((name) => !keys.includes(name)), ...waiting])]);
  const saveGuarded = (cat: string, values: Record<string, any>) => (flags: GuardFlags) =>
    apiPut('/api/admin/settings/' + cat, { values, ...flags }, { admin: true })
      .then((r: any) => {
        setSaved((r && r.updated) || 0); setSavedKeys(storedKeys(cat, values, r)); setRefused([]);
        setSent(sentFor(cat, r)); setRetentionTick((n) => n + 1);
        stillAtRestart(storedKeys(cat, values, r), arr(r, 'restart_required')); setCounts(whenItCounts([r]));
        setDirty((p) => {                            // drop what was saved; a later edit stays
          const rest = { ...(p[cat] || {}) };
          for (const k of Object.keys(values)) if (JSON.stringify(rest[k]) === JSON.stringify(values[k])) delete rest[k];
          const next = { ...p };
          if (Object.keys(rest).length) next[cat] = rest; else delete next[cat];
          return next;
        });
        reload();
      })
      .catch((err: any) => setRefused([`${cat}: ${refusedWhy(err, 'not saved')}`]));
  const save = async () => {
    // A refused category keeps its edits and shows the hub's own reason (review-H318b n-4:
    // "updated 0" over a 422 read as saved, and the typed text stayed in the box).
    let n = 0;
    const kept: Record<string, any> = {};
    const why: string[] = [];
    const queued: string[] = [];
    const restart: string[] = [];
    const answers: any[] = [];
    const stored: string[] = [];
    // H262: the ungated one of retention / memory first, one at a time (saveOrder).
    const retentionOn = (cats.retention || []).some((it: any) => it && it.key === 'enabled' && it.value === true);
    for (const cat of saveOrder(Object.keys(dirty), retentionOn)) {
      try {
        const r: any = await apiPut('/api/admin/settings/' + cat, { values: dirty[cat] }, { admin: true });
        n += (r && r.updated) || 0;
        stored.push(...storedKeys(cat, dirty[cat], r));
        queued.push(...sentFor(cat, r));
        restart.push(...arr(r, 'restart_required'));
        answers.push(r);
      }
      catch (err) {
        kept[cat] = dirty[cat];
        guard.catchGuard(saveGuarded(cat, dirty[cat]), (e) => why.push(`${cat}: ${refusedWhy(e, 'not saved')}`))(err);
      }
    }
    setSaved(n); setSavedKeys(stored); setRefused(why); setSent(queued); stillAtRestart(stored, restart); setCounts(whenItCounts(answers)); setDirty(kept); setRetentionTick((t) => t + 1); reload();
  };
  return <>
    <div role="tablist" aria-label="Settings sections" style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
      <button type="button" role="tab" aria-selected={!billingView && !ownerView} className="tool-btn" onClick={() => { setBillingView(false); setOwnerView(false); }}>Settings</button>
      <button type="button" role="tab" aria-selected={ownerView} className="tool-btn" onClick={() => { setBillingView(false); setOwnerView(true); }}>Configuration</button>
      <button type="button" role="tab" aria-selected={billingView} className="tool-btn" onClick={() => { setBillingView(true); setOwnerView(false); }}>Billing</button>
    </div>
    {billingView ? <UsagePanel /> : ownerView ? <OwnerConfig /> : <Card title="SETTINGS DB" live={asLive(d)} sub={Object.keys(cats).length + ' cat'} onReload={reload}>
    <State e={e} loading={loading} n={Object.keys(cats).length} />
    <SettingsSearch value={query} onChange={setQuery} matches={nMatches} />
    {query.trim() && nMatches === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>no setting matches “{query.trim()}”</div>}
    <div style={{ maxHeight: 300, overflow: 'auto' }}>
      {shownCats.map(([cat, items]) => (
        <div key={cat} style={{ marginBottom: 6 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '6px 0 2px', display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>{inWords(String(cat).toUpperCase())}</span>
            {(cats[cat] || []).some((it) => it.source !== 'undeclared') && (
              <span style={{ marginLeft: 'auto' }}><ResetCategory cat={cat} count={(cats[cat] || []).length} onDone={(c) => afterReset([c])} /></span>
            )}
          </div>
          {cat === 'retention' && <RetentionBanner refresh={retentionTick} />}
          {cat === 'voice' && <VoiceCommands />}
          {(items || []).map((it) => (
            <div key={it.key} ref={linked === `${cat}.${it.key}` ? linkedRow : undefined} data-linked={linked === `${cat}.${it.key}` || undefined}
              style={linked === `${cat}.${it.key}` ? { outline: '1px solid var(--cyan)', outlineOffset: 2 } : undefined}>
            <Row>
              <a href={settingHref(`${cat}.${it.key}`)} title={`${cat}.${it.key}`}
                style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', flex: '0 0 46%', textDecoration: 'none' }}>{inWords(String(it.label || it.key))}</a>
              {costs[`${cat}.${it.key}`] && (
                <a href={docHref('flags', costs[`${cat}.${it.key}`])} target="_blank" rel="noopener noreferrer"
                  style={{ ...noteS, fontSize: 'var(--n-fs-meta)' }} title="what flipping this costs (FLAGS.md)">cost ↗</a>
              )}
              {/* H259: a setting that differs from its declared default says so, and ↺ stages the
                  default for the next save (a secret carries no default, so never). */}
              {!it.written_by && !it.managed && 'default' in it && JSON.stringify(valOf(cat, it)) !== JSON.stringify(it.default) && <>
                <span title={`default: ${shownSetting(it.default)}`} style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--amber)' }}>changed</span>
                <button className="tool-btn" style={{ padding: '0 5px', fontSize: 'var(--n-fs-meta)' }} title={`default: ${shownSetting(it.default)}`}
                  aria-label={`put ${cat}.${it.key} back to its default`} onClick={() => setVal(cat, it.key, it.default)}><span aria-hidden="true">↺</span></button>
              </>}
              {/* review-H329 F1: a setting only its own route writes (the skill switches) is
                  shown, with where to change it; the hub refuses it in a settings save. */}
              {/* G1: a setting the administrator pinned shows its value and the file that pins
                  it, never an edit box; the hub refuses a write that would change it. */}
              {it.managed
                ? <span data-testid="managed-setting" style={{ marginLeft: 'auto', textAlign: 'right' }}>
                    <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{shownSetting(it.value)}</span>
                    <span style={{ display: 'block', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}
                      title={it.managed.source}>🔒 managed by your administrator{it.managed.leaves && it.managed.leaves.length ? ` (${it.managed.leaves.join(', ')})` : ''}</span>
                  </span>
                : it.written_by
                ? <span style={{ marginLeft: 'auto', textAlign: 'right' }}>
                    <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{shownSetting(it.value)}</span>
                    <span style={{ display: 'block', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>change it in {it.written_by}</span>
                  </span>
                : <span style={{ marginLeft: 'auto' }}>{settingsField(it, valOf(cat, it), (v) => setVal(cat, it.key, v),
                    cat === 'voice' && it.key === 'tts_voice' ? voiceChoices
                      : cat === 'llm' && it.key === 'howard_model' ? howardChoices
                      : cat === 'general' && it.key === 'timezone' ? knownZones() : undefined)}
                    {/* H248: what the posture forces is in effect; the box holds what is saved for later. */}
                    {it.overlay && <span data-testid="posture-setting" style={{ display: 'block', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}
                      title={it.overlay}>in effect: {shownSetting(it.in_effect)}, set by the selected posture</span>}</span>}
            </Row>
            </div>
          ))}
        </div>
      ))}
    </div>
    {nDirty > 0 && <button className="tool-btn" style={{ marginTop: 8 }} onClick={save}>💾 save {nDirty} change{nDirty === 1 ? '' : 's'}{nHidden ? ` (${nHidden} hidden by the search)` : ''}</button>}
    {saved != null && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)', marginLeft: 8 }}>updated {saved}</span>}
    {saved != null && savedKeys.length > 0 && <span data-testid="saved-keys" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginLeft: 6 }}>{savedKeys.join(', ')}</span>}
    {counts.length > 0 && <div data-testid="when-it-counts" role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
      {counts.map((line) => <div key={line}>{line}</div>)}</div>}
    {atRestart.length > 0 && <div data-testid="restart-required" role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>
      restart the hub to apply: {atRestart.join(', ')}</div>}
    {refused.map((r) => <div key={r} role="alert" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 4 }}>not saved · {r}</div>)}
    {sent.length > 0 && <div data-testid="sent-to-approvals" role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>
      {sent.map((line) => <div key={line}>{line}</div>)}
    </div>}
    {guard.view}
    <SettingsTransfer categories={cats} onDone={(cats) => { dropDirty(cats); reload(); }} />
    <ResetAll onDone={() => afterReset(Object.keys(cats))} />
    <UndoReset refresh={resetTick} onDone={(cats) => { dropDirty(cats); reload(); }} />
  </Card>}
  </>;
}
function PromptsPanel() {
  const [agent, setAgent] = useState('jarvis');
  const { d, e, loading, reload } = useApi('/api/admin/prompts/' + encodeURIComponent(agent) + '/history', true, true);
  const vers = arr(d, 'history', 'versions');
  const [pick, setPick] = useState([]);          // up to 2 selected versions → [A, B]
  const [diff, setDiff] = useState(null);
  const [ab, setAb] = useState(null);
  const [edit, setEdit] = useState(null);        // { version, content, message }
  const [preview, setPreview] = useState(null);
  const [said, setSaid] = useState<Said>(null);
  const a = pick[0], b = pick[1];
  const base = '/api/admin/prompts/' + encodeURIComponent(agent);
  // What was read for another agent than the one picked now is dropped; what a write did is said
  // with that agent's name.
  const shown = useRef(agent); shown.current = agent;
  const here = (fn) => (r) => { if (shown.current === agent) fn(r); };
  const say = (text, bad = false) => setSaid(shown.current === agent ? { bad, text } : { bad, text: `${agent}: ${text}`, of: agent });
  const unread = (what) => here((err) => setSaid({ bad: true, text: notDone(what, err, { read: true }) }));
  const refused = (what) => (err) => say(notDone(what, err), true);
  const drafts = useRef(new Map());              // agent -> the edit left open when another was picked
  const inp = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 5, ...mono, fontSize: 'var(--n-fs-meta)' };

  const onAgent = (v) => { drafts.current.set(agent, edit); setAgent(v); setPick([]); setDiff(null); setAb(null); setEdit(drafts.current.get(v) || null); setPreview(null);
    // A line that names its agent stays until the next action: it may land between two keys.
    setSaid((line) => line?.of ? line : null); };
  const toggle = (vn) => setPick((p) => p.includes(vn) ? p.filter((x) => x !== vn) : [...p, vn].slice(-2));
  const loadAB = () => apiGet(base + '/ab', { admin: true }).then(here((r: any) => setAb(r.ab || null))).catch(here(() => setAb(null)));
  const doDiff = () => { if (a == null || b == null) return; setDiff('…'); apiGet(`${base}/diff?a=${a}&b=${b}`, { admin: true }).then(here((r: any) => { setDiff(r.diff ?? ''); setSaid(null); })).catch(here((err) => { setDiff(null); unread('no diff')(err); })); };
  const doAB = () => { if (a == null || b == null) return; apiPost(`${base}/ab`, { a, b, split: 0.5 }, { admin: true }).then(() => { say(`A/B started · v${a} vs v${b}`); here(loadAB)(null); }).catch(refused('A/B not started')); };
  const rollback = (vn) => apiPost(`${base}/rollback`, { version: vn }, { admin: true }).then((r: any) => { say('rolled back to v' + vn + (r?.live ? ' · live' : '')); here(reload)(null); }).catch((err: any) => say(refusalText(err), true));
  const loadEdit = (vn) => apiGet(`${base}/version/${vn}`, { admin: true }).then(here((v: any) => { setEdit({ version: vn, content: v.content || '', message: '' }); setPreview(null); setSaid(null); })).catch(unread(`v${vn} not opened`));
  const doPreview = () => { if (!edit) return; apiPost(`${base}/preview`, { proposed: edit.content }, { admin: true }).then(here((r) => { setPreview(r); setSaid(null); })).catch(unread('no preview')); };
  // Closed only if untouched since it was sent: what was typed while the hub answered stays.
  const closeEdit = (saved) => {
    if (shown.current !== agent) { if (drafts.current.get(agent) === saved) drafts.current.delete(agent); return; }
    setEdit((cur) => cur === saved ? null : cur); setPreview(null); setPick([]); reload();
  };
  const doCommit = () => { if (!edit) return; apiPost(`${base}/commit`, { content: edit.content, message: edit.message || ('edit of v' + edit.version) }, { admin: true }).then((r: any) => { say('committed v' + (r.version?.version ?? '?')); closeEdit(edit); }).catch(refused('not committed')); };
  // H156: apply = a new version AND the live persona (the agent's next turn uses it).
  const doApply = () => { if (!edit) return; apiPut('/api/admin/agents/' + encodeURIComponent(agent) + '/soul', { content: edit.content, message: edit.message || ('edit of v' + edit.version) }, { admin: true }).then((r: any) => { say('applied v' + (r.version?.version ?? '?') + ' · live'); closeEdit(edit); }).catch((err: any) => say(refusalText(err), true)); };

  useEffect(() => { loadAB(); }, [agent]); // eslint-disable-line

  return <Card title="PROMPT VERSIONS" live={asLive(d)} sub={agent + ' · ' + vers.length} onReload={reload}>
    <input value={agent} onChange={(ev) => onAgent(ev.target.value)} placeholder="agent id" style={{ ...inp, width: '100%', marginBottom: 6 }} />
    <State e={e} loading={loading} n={vers.length} />
    {vers.slice(0, 10).map((v, i) => {
      const vn = v.version ?? i;
      const slot = a === vn ? 'A' : b === vn ? 'B' : null;
      return <Row key={i}>
        <span onClick={() => toggle(vn)} style={{ ...mono, cursor: 'pointer', color: slot ? 'var(--accent)' : 'var(--accent-light)' }} title="pick A/B">v{vn}</span>
        {slot && <Tag c="var(--accent)">{slot}</Tag>}
        {v.is_current && <Tag c="var(--green)">current</Tag>}
        <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={v.message}>{(v.message || v.author || v.hash || '').slice(0, 22)}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
          <button className="tool-btn" onClick={() => loadEdit(vn)} title="edit → new version">✎</button>
          {!v.is_current && <button className="tool-btn" onClick={() => rollback(vn)} title="rollback to this">⟲</button>}
        </span>
      </Row>;
    })}
    <div style={{ display: 'flex', gap: 6, marginTop: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      <button className="tool-btn" onClick={doDiff} disabled={a == null || b == null}>diff {a ?? '·'}↔{b ?? '·'}</button>
      <button className="tool-btn" onClick={doAB} disabled={a == null || b == null}>A/B {a ?? '·'}↔{b ?? '·'}</button>
    </div>
    <SaidLine said={said} />
    {diff != null && <DiffView text={diff === '…' ? '' : diff} />}
    {ab && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginTop: 8, padding: 8, background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      <div style={{ color: 'var(--ink-2)' }}>A/B · v{ab.a} vs v{ab.b} · split {Math.round((ab.split ?? 0.5) * 100)}% → B</div>
      {[ab.a, ab.b].map((ver) => { const r = (ab.results || {})[ver] || {}; const m = (ab.means || {})[ver]; return <Row key={ver}><span style={MONO}>v{ver}{ab.winner === ver ? ' ★' : ''}</span><span style={{ ...MONO, marginLeft: 'auto', color: 'var(--ink-2)' }}>n={r.n ?? 0} · μ={m == null ? '—' : m}</span></Row>; })}
    </div>}
    {edit && <div style={{ marginTop: 8 }}>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>editing from v{edit.version} → commits a NEW version (non-destructive)</div>
      <textarea value={edit.content} onChange={(ev) => setEdit({ ...edit, content: ev.target.value })} style={{ width: '100%', minHeight: 110, ...inp, fontFamily: 'var(--n-font-ui)' }} />
      <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap' }}>
        <input value={edit.message} onChange={(ev) => setEdit({ ...edit, message: ev.target.value })} placeholder="commit message" style={{ ...inp, fontFamily: 'var(--n-font-ui)', flex: 1, minWidth: 120 }} />
        <button className="tool-btn" onClick={doPreview}>preview</button>
        <button className="tool-btn" onClick={doCommit} title="save a version only; the persona in use does not change">commit</button>
        <button className="tool-btn" onClick={doApply} title="save a version and make it the live persona">apply</button>
        <button className="tool-btn" onClick={() => { setEdit(null); setPreview(null); }}>✕</button>
      </div>
      {preview && <div style={{ marginTop: 6 }}>
        <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: preview.valid ? 'var(--green)' : 'var(--amber)' }}>+{preview.added_lines} −{preview.removed_lines} · {preview.valid ? 'valid' : 'warn: ' + (preview.warnings || []).join('; ')}</div>
        <DiffView text={preview.diff} />
      </div>}
    </div>}
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>click v# to pick A/B · ✎ edit · ⟲ rollback (an agent's rollback is live) · commit saves a version, apply makes it live (H10.22, H156)</div>
  </Card>;
}
// The last eight messages with the tool calls between them (D18), so a turn with many calls
// does not push its own question out of sight.
function roomRowsStart(turns: any[], shown = 8) {
  let messages = 0;
  for (let i = turns.length - 1; i >= 0; i -= 1) if (turns[i].role !== 'tool' && ++messages === shown) return i;
  return 0;
}
export function RoomsPanel() {
  const { d, e, loading, reload } = useApi('/api/rooms');
  const rooms = arr(d, 'rooms');
  const [name, setName] = useState(''); const [sel, setSel] = useState(''); const [msg, setMsg] = useState('');
  const [showFailover, setShowFailover] = useState(false);
  const [confirmPromote, setConfirmPromote] = useState(false);
  const [mayForce, setMayForce] = useState(false);
  const [askOff, setAskOff] = useState<boolean | null>(null);      // H475: the other hub may still write; with the force that was asked
  const [failoverJson, setFailoverJson] = useState('');
  const [failoverNote, setFailoverNote] = useState('');
  const hist = useApi(sel ? '/api/rooms/' + encodeURIComponent(sel) + '/history' : '/api/rooms', Boolean(sel));
  const rep = useApi(sel ? `/api/rooms/${encodeURIComponent(sel)}/replica-state` : '/api/rooms', Boolean(sel));
  const repData: any = rep.d || {};
  const turns = arr(hist.d, 'history');
  const inp = { background: 'var(--surface)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 4, padding: 5, ...mono, fontSize: 'var(--n-fs-meta)', flex: 1 };
  const create = () => { if (!name.trim()) return; apiPost('/api/rooms', { name: name.trim() }).then(() => { setName(''); reload(); }).catch(() => {}); };
  const whyNot = (err: any, otherwise: string) => (typeof err?.body?.detail === 'string' ? err.body.detail : refusalReason(err, otherwise));
  const send = () => {
    if (!sel || !msg.trim()) return;
    void answering(apiPost('/api/rooms/' + encodeURIComponent(sel) + '/message', { message: msg.trim() }))
      .then(() => { setMsg(''); hist.reload(); rep.reload(); })
      .catch((err: any) => { setFailoverNote(whyNot(err, 'message refused')); rep.reload(); });
  };
  const exportLogPage = () => {
    if (!sel) return;
    apiGet(`/api/rooms/${encodeURIComponent(sel)}/log-page`)
      .then((page: any) => {
        setFailoverJson(JSON.stringify(page, null, 2));
        setFailoverNote(`exported ${(page?.entries || []).length} log entries @ epoch ${page?.authority_epoch ?? 1}`);
      })
      .catch((err: any) => setFailoverNote(String(err?.message || 'export failed')));
  };
  const ingestReplicaPage = () => {
    if (!sel || !failoverJson.trim()) return;
    let parsed: any = null;
    try { parsed = JSON.parse(failoverJson); } catch { setFailoverNote('invalid JSON log page'); return; }
    apiPost(`/api/rooms/${encodeURIComponent(sel)}/replicate`, { page: parsed }, { admin: true })
      .then((res: any) => {
        setFailoverNote(`replicated ${res?.applied ?? 0} entries (skipped ${res?.skipped_duplicates ?? 0})`);
        hist.reload(); rep.reload(); reload();
      })
      .catch((err: any) => setFailoverNote(String(err?.message || 'replicate refused')));
  };
  // The epoch on screen goes with the step: a room that moved on meanwhile is not taken over (H245).
  const promoteRoom = (force = false, holderOff = false) => {
    if (!sel) return;
    setFailoverNote('asking the other hub to let go of the room; this can take half a minute');
    apiPost(`/api/rooms/${encodeURIComponent(sel)}/promote`, { confirm: confirmPromote, force, holder_off: holderOff, expected_epoch: repData.authority_epoch }, { admin: true })
      .then((res: any) => {
        if (res?.fencing_proof) setFailoverJson(JSON.stringify(res.fencing_proof, null, 2));
        setConfirmPromote(false); setMayForce(false); setAskOff(null);
        setFailoverNote(`this hub holds the room now @ epoch ${res?.authority_epoch}`);
        rep.reload(); reload();
      })
      .catch((err: any) => {
        setFailoverNote(whyNot(err, 'promote refused'));
        setMayForce(['copy_behind', 'copy_only'].includes(err?.body?.error));
        setAskOff(err?.body?.error === 'holder_may_write' ? force : null);
        rep.reload();
      });
  };
  // The hub answers these when the room's reply is written; until then, and while the agents discuss, no tip comes (pointer.tsx).
  const [waits, setWaits] = useState(0);
  const answering = <T,>(step: Promise<T>): Promise<T> => { setWaits((n) => n + 1); return step.finally(() => setWaits((n) => n - 1)); };
  const roomStep = (step: Promise<unknown>, done: (r: any) => string) => { step
    .then((r: any) => { setFailoverNote(done(r)); hist.reload(); reload(); })
    .catch((err: any) => setFailoverNote(whyNot(err, 'refused'))); };
  const selRoom = rooms.find((r) => r.id && r.id === sel);
  const renameRoom = () => {
    const was = rooms.find((r) => r.id === sel)?.name || '';
    const next = window.prompt('name of this room', was);
    if (!next?.trim() || next.trim() === was) return;
    apiPatch(`/api/rooms/${encodeURIComponent(sel)}`, { name: next.trim() }, { admin: true }).then(() => { setFailoverNote(''); reload(); })
      .catch((err: any) => setFailoverNote(whyNot(err, 'not renamed')));
  };
  const demoteRoom = () => {
    if (!sel || !failoverJson.trim()) return;
    let parsed: any = null;
    try { parsed = JSON.parse(failoverJson); } catch { setFailoverNote('invalid JSON fencing proof'); return; }
    apiPost(`/api/rooms/${encodeURIComponent(sel)}/demote`, { proof: parsed }, { admin: true })
      .then((res: any) => {
        setFailoverNote(`fenced @ epoch ${res?.authority_epoch} (${res?.authority_host || 'remote'})`);
        rep.reload(); reload();
      })
      .catch((err: any) => setFailoverNote(String(err?.message || 'demote refused')));
  };
  // H484: the least this room asks. Raising it is one step, lowering it two, as for the approval mode.
  const selMode = agentModeKnown(rooms.find((r) => (r.id || r.name) === sel)?.approval_mode)
    ? rooms.find((r) => (r.id || r.name) === sel).approval_mode as AgentMode : null;
  const [looserRoom, setLooserRoom] = useState<{ room: string; mode: AgentMode } | null>(null);
  const [roomModeNote, setRoomModeNote] = useState('');
  const writeRoomMode = (room: string, mode: string) => setRoomApprovalMode(room, mode)
    .then((r) => { setRoomModeNote(agentModeRefusalNote(`room ${room}`, mode, r) || ''); setLooserRoom(null); reload(); })
    .catch(() => { setRoomModeNote(`room ${room}: ${mode} was not applied (the hub refused the request)`); setLooserRoom(null); });
  const chooseRoomMode = (mode: AgentMode) => {
    setRoomModeNote('');
    if (!selMode || mode === selMode) { setLooserRoom(null); return; }
    if (AGENT_MODE_RANK[mode] < AGENT_MODE_RANK[selMode]) setLooserRoom({ room: sel, mode });
    else void writeRoomMode(sel, mode);
  };
  return <Card title="ROOMS" live={asLive(d)} sub={rooms.length} onReload={reload}>
    <State e={e} loading={loading} n={rooms.length} />
    {rooms.slice(0, 10).map((r, i) => <Row key={i}><span style={{ ...mono, color: sel === (r.id || r.name) ? 'var(--accent)' : 'var(--accent-light)', cursor: 'pointer' }} onClick={() => { setSel(r.id || r.name); setFailoverNote(''); setMayForce(false); setAskOff(null); }}>{r.name || r.id}</span>{r.authority_role && <Tag c={r.authority_role === 'fenced' ? 'var(--amber)' : 'var(--ink-2)'}>{r.authority_role}·e{r.authority_epoch ?? 1}</Tag>}<span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{(r.agents || []).join(', ')}</span></Row>)}
    <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
      <input value={name} onChange={(ev) => setName(ev.target.value)} placeholder="new room" style={inp} />
      <button className="tool-btn" onClick={create}>+ room</button>
    </div>
    {sel && <div style={{ display: 'flex', gap: 6, marginTop: 6 }} data-answering={waits || selRoom?.discussion?.running ? '' : undefined}>
      <input value={msg} onChange={(ev) => setMsg(ev.target.value)} placeholder={'message ' + sel + ' (@agent)'} onKeyDown={(ev) => { if (ev.key === 'Enter') send(); }} style={{ ...inp, fontFamily: 'var(--n-font-ui)' }} />
      <button className="tool-btn" onClick={send}>send</button>
      <button className="tool-btn" onClick={() => roomStep(answering(apiPost(`/api/rooms/${encodeURIComponent(sel)}/retry`, {})), () => '')} title="let an agent answer the last message once more">retry</button>
      <button className="tool-btn" onClick={() => roomStep(apiPost(`/api/rooms/${encodeURIComponent(sel)}/stop`, {}, { admin: true }), (r) => (r?.stopped || r?.discussion_ended ? 'stopped' : 'nothing is being answered here'))} title="end the answer that is being written, or the discussion of the agents">stop</button>
      <button className="tool-btn" onClick={renameRoom}>rename…</button>
      {selRoom && <DeleteRoom room={selRoom.id} role={selRoom.authority_role} onRefused={(reason) => setFailoverNote(`not deleted · ${reason}`)}
        onDeleted={() => { setSel(''); setFailoverNote(''); reload(); }} />}
      <button className="tool-btn" onClick={() => setShowFailover((v) => !v)} title="which hub holds this room, and taking it over">{showFailover ? 'hide failover' : 'failover'}</button>
    </div>}
    {selRoom && <RoomDiscussion key={selRoom.id} room={selRoom} onChange={() => { reload(); hist.reload(); }} />}
    {sel && selMode && <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      <label style={{ ...noteS, color: 'var(--ink-2)' }}>asks at least{' '}
        <select value={looserRoom?.room === sel ? looserRoom.mode : selMode} aria-label="Approval floor of this room"
          onChange={(ev) => chooseRoomMode(ev.target.value as AgentMode)} style={{ ...inp, flex: 'none' }}>
          <option value="auto">auto · as the hub does</option><option value="ask">ask · side effects wait</option><option value="off">off · everything waits</option>
        </select></label>
      {looserRoom?.room === sel && <ConfirmAction tier={RISK_TIER.REVERSIBLE} armed block repeatConfirms={false}
        label={`room on ${looserRoom.mode}`} groupLabel="Confirm the looser room policy"
        prompt={looserRoom.mode === 'auto' ? 'This room will ask only as much as the hub does.' : 'This room will let reads run without asking.'}
        armedLabel={`Lower this room to ${looserRoom.mode}`} cancelLabel="cancel" onCancel={() => setLooserRoom(null)}
        onConfirm={() => writeRoomMode(looserRoom.room, looserRoom.mode)} />}
      {roomModeNote && <span role="alert" style={{ ...noteS, color: 'var(--amber)' }}>{roomModeNote}</span>}
    </div>}
    {sel && showFailover && <div style={{ marginTop: 8, padding: 8, background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
        <Tag c={repData.authority_role === 'fenced' ? 'var(--amber)' : 'var(--accent-light)'}>{repData.authority_role || 'owner'} · epoch {repData.authority_epoch ?? 1}</Tag>
        <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>host {repData.authority_host || 'local'} · seq {repData.last_seq ?? 0}</span>
        <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={exportLogPage}>export page</button>
        <button className="tool-btn" onClick={ingestReplicaPage}>replicate</button>
        <button className="tool-btn" onClick={demoteRoom}>fence/demote</button>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
        <label style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', display: 'flex', alignItems: 'center', gap: 4 }}>
          <input type="checkbox" checked={confirmPromote} onChange={(ev) => setConfirmPromote(ev.target.checked)} />
          confirm epoch+1 takeover
        </label>
        <button className="tool-btn" disabled={!confirmPromote} onClick={() => promoteRoom()}>promote replica</button>
        {mayForce && <button className="tool-btn" disabled={!confirmPromote} onClick={() => promoteRoom(true)}>take it with what is here</button>}
        {askOff !== null && <button className="tool-btn" disabled={!confirmPromote} onClick={() => promoteRoom(askOff, true)}>the other hub is switched off, take it</button>}
      </div>
      <textarea value={failoverJson} onChange={(ev) => setFailoverJson(ev.target.value)} rows={3} placeholder="paste room log page JSON (replicate) or fencing proof JSON (demote)" style={{ ...inp, width: '100%', resize: 'vertical' }} />
    </div>}
    {sel && repData.standing?.why && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 4 }}>This room takes no messages here now: {repData.standing.why}.</div>}
    {sel && failoverNote && <div role="status" style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{failoverNote}</div>}
    {sel && <div style={{ marginTop: 8, padding: 8, background: 'var(--surface)', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>HISTORY · <span style={IDENT}>{sel}</span></span>
        <button className="tool-btn" style={{ marginLeft: 'auto' }} title="reload room history" onClick={hist.reload}>↻</button>
      </div>
      <State e={hist.e} loading={hist.loading} n={turns.length} />
      {turns.slice(roomRowsStart(turns, Math.max(8, (selRoom?.discussion?.replies ?? 0) + 1))).map((t, i) => {
        if (t.role === 'tool') return <Row key={i}>
          <Tag c={t.outcome === 'ok' ? 'var(--ink-2)' : 'var(--amber)'}>{t.outcome || 'tool'}</Tag>
          <span style={{ ...noteS, color: 'var(--ink-2)', flex: 1, whiteSpace: 'normal', overflowWrap: 'anywhere' }}>
            {t.tool && <span style={mono} title={t.child ? 'child agent ' + t.child : undefined}>{t.agent}{t.child ? ' › ' + t.child : ''} · {t.tool} </span>}{t.text}
          </span>
        </Row>;
        const label = t.agent || t.role || 'turn';
        const text = t.content || t.message || t.text || '';
        const ts = t.at || t.created_at || t.ts || '';
        return <Row key={i}>
          <Tag c={t.role === 'assistant' ? 'var(--accent-light)' : 'var(--ink-2)'}>{label}</Tag>
          <span style={{ ...noteS, color: 'var(--ink-2)', flex: 1, whiteSpace: 'normal', overflowWrap: 'anywhere' }}>{text}</span>
          {ts && <span style={{ ...mono, marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{showStamp(ts)}</span>}
        </Row>;
      })}
    </div>}
  </Card>;
}

// "What it did" — a chronological view over the hash-chained audit log (every real
// action) merged with the autonomy task queue. Answers the owner's "show me what it
// did, visually" ask. Honest: empty state when there's no activity, never fabricated.
export function ActivityTimelinePanel() {
  const audit = useApi('/api/admin/audit?limit=40', true, true);
  const tasks = useApi('/tasks?view=history');
  const [flt, setFlt] = useState<'all' | 'audit' | 'task'>('all');
  const rows = arr(audit.d, 'rows');
  const tks = arr(tasks.d, 'tasks');
  const all = [
    ...rows.map((r: any) => ({ ts: r.timestamp || r.ts || '', kind: r.event_type || 'event', text: r.summary || r.content_preview || '', src: 'audit' })),
    ...tks.map((t: any) => ({ ts: t.created_at || t.updated_at || '', kind: t.kind || 'task', text: (t.title || '') + (t.decision ? ' · ' + t.decision : (t.status ? ' · ' + t.status : '')), src: 'task' })),
  ].filter((x) => x.ts).sort((a, b) => String(b.ts).localeCompare(String(a.ts)));
  const items = (flt === 'all' ? all : all.filter((x) => x.src === flt)).slice(0, 40);
  const fbtn = (id: 'all' | 'audit' | 'task', label: string) => <button className="tool-btn"
    style={{ borderColor: flt === id ? 'var(--accent-light)' : undefined, color: flt === id ? 'var(--accent-light)' : undefined }}
    onClick={() => setFlt(id)}>{label}</button>;
  return <Card title="ACTIVITY · what it did" live={asLive(audit.d)} sub={items.length} onReload={() => { audit.reload(); tasks.reload(); }}>
    <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>{fbtn('all', 'all')}{fbtn('audit', 'audit')}{fbtn('task', 'tasks')}</div>
    <State e={audit.e} loading={audit.loading} n={items.length} />
    {items.length === 0 && !audit.loading && <Row><span style={{ ...noteS, color: 'var(--ink-2)' }}>no activity yet — actions and decisions will appear here</span></Row>}
    {items.map((it, i) => <Row key={i}>
      <Tag c={it.src === 'task' ? 'var(--accent-light)' : 'var(--ink-2)'}>{it.kind}</Tag>
      <span style={{ ...noteS, color: 'var(--ink-2)', flex: 1, whiteSpace: 'normal', overflowWrap: 'anywhere' }}>{it.text}</span>
      <span style={{ ...mono, marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{showStamp(it.ts)}</span>
    </Row>)}
  </Card>;
}

// PROJECTS — unifies Rooms (topic threads with persistent history + @mention roster)
// and Missions (governed workspaces) into one surface, plus session history and the
// activity timeline, so the owner can run multiple subjects in parallel with history.
// Reuses the existing panels (their data layer already works); this is the layout.
const PROJECTS_SAMPLE = defineCatalog({
  en: {
    note: 'Demo sample · read-only projects',
    board: 'Exhibition planning', columns: ['To do', 'In progress', 'Done'],
    cards: ['Write the wall labels', 'Review the floor plan', 'Choose a venue'],
    rooms: 'Rooms', room: 'Exhibition team', roomDetail: '4 members',
    missions: 'Missions', mission: 'Prepare the gallery', missionDetail: '2 of 4 steps',
    sessions: 'Sessions', session: 'Lighting plan', sessionDetail: 'Yesterday',
    activity: 'Activity', event: 'Venue confirmed', eventDetail: 'Today',
  },
  ro: {
    note: 'Exemplu demo · proiecte doar pentru citire',
    board: 'Pregătirea expoziției', columns: ['De făcut', 'În lucru', 'Finalizat'],
    cards: ['Scrie etichetele lucrărilor', 'Verifică planul sălii', 'Alege sala'],
    rooms: 'Camere', room: 'Echipa expoziției', roomDetail: '4 membri',
    missions: 'Misiuni', mission: 'Amenajarea galeriei', missionDetail: '2 din 4 pași',
    sessions: 'Sesiuni', session: 'Planul de iluminat', sessionDetail: 'Ieri',
    activity: 'Activitate', event: 'Sala a fost confirmată', eventDetail: 'Astăzi',
  },
});

function ProjectsSample({ lang }: { lang: Lang }) {
  const s = pick(PROJECTS_SAMPLE, lang);
  return <div style={{ padding: '16px 20px', maxWidth: 1440, margin: '0 auto' }}>
    <p role="note" style={{ ...noteS, color: 'var(--ink-2)', margin: '0 0 12px' }}>{s.note}</p>
    <Card title={s.board} live="seed">
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
        {s.columns.map((column, i) => <div key={column}>
          <div style={{ ...LABEL, color: 'var(--ink-2)', marginBottom: 6 }}>{column}</div>
          <Row><span style={noteS}>{s.cards[i]}</span></Row>
        </div>)}
      </div>
    </Card>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16, alignItems: 'start' }}>
      <Card title={s.rooms} live="seed"><Row><span style={noteS}>{s.room}</span><Tag>{s.roomDetail}</Tag></Row></Card>
      <Card title={s.missions} live="seed"><Row><span style={noteS}>{s.mission}</span><Tag>{s.missionDetail}</Tag></Row></Card>
      <Card title={s.sessions} live="seed"><Row><span style={noteS}>{s.session}</span><Tag>{s.sessionDetail}</Tag></Row></Card>
      <Card title={s.activity} live="seed"><Row><span style={noteS}>{s.event}</span><Tag>{s.eventDetail}</Tag></Row></Card>
    </div>
  </div>;
}

export function ProjectsMode({ onDiscussResult, demo = false, lang = 'en' }: { t?: unknown; demo?: boolean; lang?: Lang; onDiscussResult?: (ref: { board: string; taskId: string }) => void }) {
  if (demo) return <ProjectsSample lang={lang} />;
  return <div style={{ padding: '16px 20px', maxWidth: 1440, margin: '0 auto' }}>
    <div style={{ ...LABEL, textTransform: 'none', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 12 }}>PROJECTS · rooms = topic threads with history · missions = governed workspaces · sessions = reopen a past chat</div>
    <OpsActionLog />
    <KanbanView onDiscussResult={onDiscussResult} />
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16, alignItems: 'start' }}>
      <RoomsPanel />
      <MissionsPanel />
      <SessionsPanel />
      <ActivityTimelinePanel />
    </div>
  </div>;
}

// H23.16 — network monitor: reads the egress ledger (GET /api/admin/network/calls)
// and proves LOCAL_ONLY plugins make zero outbound calls. `clean` is the headline:
// green when no local-only plugin ever made an allowed external call.
/* DRA-23 residual — the headline used to come from `clean` alone, which is derived from
   `local_only_violations`: a LOCAL_ONLY agent that dialled out. Model traffic is not in
   that list by construction — LLM backends have no manifest gate, so `llm:*` rows record
   what left and can never record a block — and the panel therefore rendered `local-only ✓`
   directly above an `llm:gemini · 12 ext` row. The word this panel exists to say was the
   one thing it could get wrong.

   So the headline now accounts for `model_egress_total` as its own term. The three states
   are kept distinct rather than merged into a boolean, because they mean different things
   to the person reading them: a policy VIOLATION is a broken promise; model egress is
   permitted, expected on a cloud-routed install, and still not "local-only"; and clean is
   clean. `model_egress_total` absent (an older backend) reads as unknown, never as zero —
   `?? null` rather than `|| 0`, since a missing measurement that renders as 0 is the same
   false all-clear in a different place. */
/* H381 — the ledger survives a restart. The backend reads tallies and `recent` back from
   the on-disk ledger, so the panel shows rows recorded before this hub started next to
   live ones, and says which is which: the `ledger` row states since when the proof is
   kept (or that it is memory-only and will be lost on restart, with the store error),
   and the "requested model destinations" rows list the newest model calls by host with their
   origin — `restored` (an earlier or other process), `live`, or `unsaved` (the write
   failed). An older backend with no `ledger` block renders no ledger claim at all. */
const EGRESS_ORIGIN_COLOR: Record<string, string> = {
  live: 'var(--green)', restored: 'var(--ink-2)', unsaved: 'var(--red)',
};

function modelDestination(host: string, port?: number | null): string {
  if (!host) return '?';
  if (typeof port !== 'number' || !Number.isInteger(port) || port < 1 || port > 65535) return host;
  const address = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
  return `${address}:${port}`;
}

export function NetworkMonitorPanel() {
  const { d, e, loading, reload } = useApi('/api/admin/network/calls', true, true);
  const plugins = (d && d.plugins) || {};
  const names = Object.keys(plugins);
  const ext = d ? d.external_egress_total : 0;
  const violations = (d && d.local_only_violations) || [];
  const clean = d ? d.clean : true;
  const model = d && d.model_egress_total != null ? Number(d.model_egress_total) : null;
  const ledger = d && d.ledger ? d.ledger : null;
  /* H035/H493 — which keys the hub puts in for a script or a local MCP server that holds only
     a token, and which servers still hold the key itself. An older backend sends no block. */
  const boundary = d && d.credential_boundary ? d.credential_boundary : null;
  /* H645 — whether the programs the hub starts are held to the owner's network lists. */
  const programs = d && d.child_network ? d.child_network : null;
  /* H281 — the declared way out: the proxy, and whether it was seen to open the encrypted traffic. */
  const way = d && d.way_out && d.way_out.declared ? d.way_out : null;
  const prompts = ((d && d.recent) || []).filter((r) => String(r.plugin || '').startsWith('llm:')).slice(0, 6);
  const headline = !d ? null
    : !clean ? 'VIOLATION'
    : model == null ? 'no policy violations · model egress unmeasured'
    : model > 0 ? `no policy violations · ${model} model calls left the box`
    : 'local-only ✓';
  return (
    <Card title="network monitor" live={asLive(d)} sub={headline} onReload={reload}>
      <State e={e} loading={loading} n={names.length} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>egress</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={ext > 0 ? 'var(--amber)' : 'var(--green)'}>{ext} external</Tag>
            <Tag c={model == null ? 'var(--ink-2)' : model > 0 ? 'var(--amber)' : 'var(--green)'}>
              {model == null ? 'model —' : `${model} model`}
            </Tag>
            <Tag c={clean ? 'var(--green)' : 'var(--red)'}>{clean ? 'clean' : 'violation'}</Tag>
          </span>
        </Row>
      )}
      {violations.length > 0 && (
        <Row><span style={{ ...noteS, color: 'var(--red)' }}>⚠ local-only egress: {violations.join(', ')}</span></Row>
      )}
      {ledger && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>ledger</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
            {ledger.persistent
              ? <Tag c="var(--green)">{ledger.since ? `saved since ${showDate(ledger.since)}` : 'saved · empty'}</Tag>
              : <Tag c="var(--amber)">memory only — lost on restart</Tag>}
            {ledger.persistent && <Tag c="var(--ink-2)">{`${Number(ledger.restored_events || 0)} restored`}</Tag>}
            <Tag c="var(--green)">{`${Number(ledger.live_events || 0)} live`}</Tag>
            {Number(ledger.unsaved_events || 0) > 0 && <Tag c="var(--red)">{`${Number(ledger.unsaved_events)} unsaved`}</Tag>}
          </span>
        </Row>
      )}
      {ledger && ledger.error && (
        <Row><span style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>ledger store: {String(ledger.error)}</span></Row>
      )}
      {way && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>way out</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
            {way.problem ? <Tag c="var(--red)">nothing goes out</Tag> : <Tag c="var(--ink-2)">{`through ${(way.proxy || []).join(', ')}`}</Tag>}
            {way.opens === 'yes' && <Tag c="var(--amber)">the proxy can read the traffic</Tag>}
            {way.opens === 'no' && <Tag c="var(--green)">it passes the traffic unopened</Tag>}
          </span>
        </Row>
      )}
      {way && way.problem && (
        <Row><span style={{ ...noteS, color: 'var(--red)' }}>{`${way.source}: ${way.problem}. The local model still answers`}</span></Row>
      )}
      {boundary && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>keys lent to scripts and MCP servers</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
            <Tag c="var(--ink-2)">{`${(boundary.bindings || []).length} bound`}</Tag>
            {boundary.raw_child_keys === 'refused' && <Tag c="var(--green)">real keys refused</Tag>}
          </span>
        </Row>
      )}
      {boundary && boundary.problem && (
        <Row><span style={{ ...noteS, color: 'var(--red)' }}>no key is lent: {String(boundary.problem)}</span></Row>
      )}
      {((boundary && boundary.bindings) || []).map((b) => (
        <Row key={`bound-${b.name}`}>
          <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{`${b.name} → ${(b.origins || []).join(', ')}`}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--ink-2)">{(b.methods || []).join(' ')}</Tag>
            {!b.available && <Tag c="var(--amber)">no value set</Tag>}
          </span>
        </Row>
      ))}
      {((boundary && boundary.uncovered_servers) || []).map((s) => (
        <Row key={`uncovered-${s.server}`}>
          <span style={{ ...noteS, color: 'var(--amber)' }}>{`MCP server ${s.server} holds a real key: ${(s.names || []).join(', ')}`}</span>
        </Row>
      ))}
      {((boundary && boundary.refused_servers) || []).map((s) => (
        <Row key={`refused-${s.server}`}>
          <span style={{ ...noteS, color: 'var(--amber)' }}>{`MCP server ${s.server} was not started, it would hold a real key: ${(s.names || []).join(', ')}. ${(s.names || []).some((n) => String(n).endsWith('the command')) ? 'A key in the command cannot be bound there: let the server read it from a variable and bind that' : 'Bind the key'} in security.credential_bindings, or add ${s.allow_as || s.server} to security.raw_key_servers, then press connect`}</span>
        </Row>
      ))}
      {programs && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>commands, hooks, local MCP servers</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
            {!programs.restricted && <Tag c="var(--ink-2)">not restricted</Tag>}
            {programs.restricted && programs.can_hold && <Tag c="var(--green)">held to your lists</Tag>}
            {programs.restricted && !programs.can_hold && <Tag c="var(--amber)">not started</Tag>}
          </span>
        </Row>
      )}
      {programs && programs.restricted && !programs.can_hold && (
        <Row><span style={{ ...noteS, color: 'var(--amber)' }}>this machine cannot hold a program to your network lists, so commands, agent code, hooks and local MCP servers are not started; add the ones you need to security.child_network_open</span></Row>
      )}
      {programs && programs.restricted && programs.can_hold && programs.unknown_addresses > 0 && (
        <Row><span style={{ ...noteS, color: 'var(--amber)' }}>{`the addresses of ${programs.unknown_addresses} refused websites are not known, so a program can reach one under a name you did not refuse; to close that, list the only hosts in security.child_network_hosts`}</span></Row>
      )}
      {programs && programs.problem && (
        <Row><span style={{ ...noteS, color: 'var(--red)' }}>{String(programs.problem)}</span></Row>
      )}
      {programs && (programs.hosts || []).length > 0 && (
        <Row><span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{`programs may reach only ${programs.hosts.join(', ')}`}</span></Row>
      )}
      {programs && programs.restricted && (programs.open || []).length > 0 && (
        <Row><span style={{ ...noteS, color: 'var(--amber)' }}>{`outside your network lists: ${programs.open.join(', ')}`}</span></Row>
      )}
      {prompts.length > 0 && (
        <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>requested model destinations</span></Row>
      )}
      {prompts.map((r, i) => (
        <Row key={`${r.ts}-${i}`}>
          <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{`${r.plugin} → ${modelDestination(r.host, r.port)}`}</span>
          {typeof r.task === 'string' && r.task && <Tag c="var(--ink-2)">{r.task}</Tag>}
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {!r.allowed && <Tag c="var(--red)">refused</Tag>}
            {r.via && <Tag c="var(--ink-2)">via proxy</Tag>}
            {r.origin && <Tag c={EGRESS_ORIGIN_COLOR[r.origin] || 'var(--ink-2)'}>{r.origin}</Tag>}
            <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{showStamp(r.ts)}</span>
          </span>
        </Row>
      ))}
      {names.map((name) => {
        const p = plugins[name];
        return (
          <Row key={name}>
            <span style={mono}>{name}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              {p.external > 0 && <Tag c="var(--amber)">{p.external} ext</Tag>}
              {p.blocked > 0 && <Tag c="var(--red)">{p.blocked} blocked</Tag>}
              <Tag c="var(--green)">{p.allowed} ok</Tag>
            </span>
          </Row>
        );
      })}
    </Card>
  );
}

export function FeedbackPanel() {
  const { d, e, loading, reload } = useApi('/api/feedback/summary', true, true);  // admin summary
  const [score, setScore] = useState(9);
  const [msg, setMsg] = useState('');
  const [sent, setSent] = useState(false);
  const submit = () => act('/api/feedback', { kind: 'nps', score, message: msg }, () => { setSent(true); setMsg(''); reload(); });
  const nps = d ? d.nps : null;
  const byKind = (d && d.by_kind) || {};
  const recent = (d && d.recent) || [];
  return (
    <Card title="FEEDBACK · NPS" live={asLive(d)} sub={d ? (nps == null ? 'no scores' : `NPS ${nps}`) : null} onReload={reload}>
      <State e={e} loading={loading} n={recent.length} />
      {d && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>nps</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c="var(--green)">{d.promoters || 0} prom</Tag>
            <Tag c="var(--red)">{d.detractors || 0} detr</Tag>
            <Tag c={nps == null ? 'var(--ink-2)' : (nps >= 0 ? 'var(--green)' : 'var(--red)')}>{nps == null ? '—' : nps}</Tag>
          </span>
        </Row>
      )}
      {Object.keys(byKind).length > 0 && (
        <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>by kind</span><span style={{ marginLeft: 'auto', ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{Object.entries(byKind).map(([k, v]) => `${k}:${v}`).join('  ')}</span></Row>
      )}
      {recent.slice(0, 6).map((r, i) => (
        <Row key={i}><Tag>{r.kind}{r.score != null ? ` ${r.score}` : ''}</Tag><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{(r.message || '').slice(0, 40)}</span></Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, alignItems: 'center' }}>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>NPS</span>
        <input type="number" min={0} max={10} value={score} onChange={(ev) => setScore(Number(ev.target.value))} style={{ ...inpS, width: 64 }} />
        <input value={msg} onChange={(ev) => setMsg(ev.target.value)} placeholder="comment…" style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={submit}>send</button>
      </div>
      {sent && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)', marginTop: 4 }}>thanks — recorded locally</div>}
    </Card>
  );
}

/* Where each first-run step is done. Opening one from a first-run screen records `start`
   (GAP-0): without it nobody can tell a step that stopped someone from one never opened. */
const FIRST_RUN_PAGES = {
  intro: '/v2/console/docs',
  model: '/v2/console/model-setup',
  test_chat: '/v2/console/command-center',
  autonomy: '/v2/console/autonomy-control',
  product_posture: '/v2/console/settings',
};
const recordStep = (step, event, then?, onErr?, more = {}) => act('/api/onboarding/funnel', { step, event, ...more }, then, onErr);

function OpenStep({ step, onOpen }: { step: any; onOpen?: () => void }) {
  const page = Object.prototype.hasOwnProperty.call(FIRST_RUN_PAGES, step.key) ? FIRST_RUN_PAGES[step.key] : null;
  if (!page) return null;
  return (
    <a className="console-link" href={pageHref(page)} aria-label={`open ${step.title}`}
      onClick={(ev) => {
        recordStep(step.key, 'start');
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;   // a new tab: the browser opens it
        ev.preventDefault();
        navigatePage(page);
        if (onOpen) onOpen();
      }}>open →</a>
  );
}

export function OnboardingPanel() {
  const { d, e, loading, reload } = useApi('/api/onboarding/wizard');
  const steps = (d && d.steps) || [];
  const done = new Set((d && d.completed) || []);
  const [said, setSaid] = useState<Said>(null);      // H630: the first task is done only once a model has answered
  const finish = (s) => { setSaid(null); recordStep(s.key, 'complete', reload, (err) => setSaid({ bad: true, text: notDone(s.title, err) })); };
  return (
    <Card title="ONBOARDING" live={asLive(d)} sub={d ? (d.complete ? 'complete ✓' : `${done.size}/${steps.length}`) : null} onReload={reload}>
      <State e={e} loading={loading} n={steps.length} />
      {d && d.hint && <Row><span style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>⚠ {d.hint}</span></Row>}
      {steps.map((s) => {
        const ok = done.has(s.key);
        return (
          <Row key={s.key}>
            <span style={{ color: ok ? 'var(--green)' : 'var(--ink-2)' }}>{ok ? '✓' : '○'} {s.title}</span>
            {!ok && <span style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
              <OpenStep step={s} />
              <button className="tool-btn" onClick={() => finish(s)}>done</button>
            </span>}
          </Row>
        );
      })}
      <SaidLine said={said} />
    </Card>
  );
}

function LocalImageProposalPreview({ args }: { args: any }) {
  const hasReference = args && typeof args === 'object' && !Array.isArray(args)
    && (Object.prototype.hasOwnProperty.call(args, 'reference') || Object.prototype.hasOwnProperty.call(args, 'references'));
  if (!hasReference) return <p>Local image · {Number.isInteger(args?.width) ? args.width : 512} × {Number.isInteger(args?.height) ? args.height : 512}
    {' · '}{Number.isInteger(args?.steps) ? args.steps : 20} steps</p>;

  // The local worker defaults edit strength to 60 and takes canvas size from the
  // first opaque reference. Only validated handles belong in an approval preview.
  const edit = { ...args, strength: args.strength === undefined ? 60 : args.strength };
  const steps = edit.steps === undefined ? 20 : edit.steps;
  if (!editValid(edit) || args.width !== undefined || args.height !== undefined
    || !Number.isSafeInteger(steps) || steps < 1 || steps > 40) {
    return args?.region !== undefined ? <p role="alert">Local image region edit · source or region details invalid; review before approval.</p>
      : <p>Local image edit · source details unavailable</p>;
  }
  const references = edit.references ?? [edit.reference];
  return <>
    <p>Local image edit · source size from first reference · {steps} steps · change strength {edit.strength}%
      {edit.upscale === 2 && <> · 2× bicubic upscale</>}</p>
    <ol aria-label="Local image references" style={{ overflowWrap: 'anywhere' }}>
      {references.map((reference: string, index: number) => <li key={reference}>Reference {index + 1} · {reference}</li>)}
    </ol>
    {edit.region && <ImageRegionProof reference={edit.reference!} region={edit.region} />}
  </>;
}

/* HUD-v3 B1 — the DECISION INBOX (the product north-star). The frontend READ /tasks (the
   autonomy queue, drawn as a network fan) but had NO control to resolve a blocked
   decision. This is it: the blocked queue (GET /autonomy/tasks?status=blocked) with
   accept / reject / defer, each → POST /autonomy/tasks/{id}/decision {action} (admin).
   H315 — under them, the plans the agent is working through (GET /sessions/todo).
   H318 — and the skill changes the agent proposed, each with its whole diff
   (GET /api/skills/proposals; panels/skill-changes.tsx).
   Phase B (PHASE_B_PLAN.md §5.4) — the same grading as the docket, so this page is no way
   around it: accept, approve once and save & approve go through ConfirmAction at the task's
   risk tier (tier 0 one click, tier 1 two steps, tiers 2–3 and an unknown tier a typed phrase
   from docket/phrases.ts; Enter in the phrase box does nothing); "Allow always" and "reject
   group" take two steps; reject and defer stay one click. Only a fresh press decides: a held
   key's repeat or the second click of a double-click never confirms or rejects (by then the
   next card may sit under the pointer), and a card's decision in flight disables its controls
   so it is not sent twice. Every request decision is posted by api/decisions.ts, and while the
   demo sample is on none of them is enabled; nor are the approve and reject of the skill
   changes and skill batches below, which this page passes the demo flag (§1.4). */
/** H062: the words a card would send and the chat they go to, in view before the decision.
    H648: also the review a webhook drafted, with its pull request and commit.
    H524: and the text of a sound clip, with the service that gets it and the voice. */
function MessageToSend({ task }) {
  const t = inTwo(useRomanian());
  const tool = task.kind === 'toolrpc.channel_send';
  const review = task.kind === 'writeback.github.review_pull' ? task.payload?.fields : null;
  const clip = task.kind === 'toolrpc.text_to_speech';
  const text = tool || clip ? task.payload?.args?.text : review ? review.body : task.kind === 'channel.reply' ? task.payload?.text : null;
  if (typeof text !== 'string' || !text) return null;
  return (
    <div role="region" aria-label={t('Message to send', 'Mesajul de trimis')} style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', maxHeight: 320, overflow: 'auto', overflowWrap: 'anywhere' }}>
      <div style={{ color: 'var(--ink-2)' }}>{t('To', 'Către')} {clip ? `${task.payload.text_is_sent_to}, ${task.payload.args.voice}` : tool ? `${task.payload.args.channel} (${task.payload.args.destination})`
        : review ? `${review.repo}#${review.pull}, ${t('a comment-only review of commit', 'o recenzie doar cu comentarii pentru commitul')} ${review.commit}` : task.payload.channel}</div>
      <div style={{ whiteSpace: 'pre-wrap' }}>{text}</div>
    </div>
  );
}

/** H311: the picture and the question a card would send to an image model outside this computer. */
function PictureToSend({ task }) {
  const args = task.kind === 'toolrpc.vision_analyze_cloud' ? task.payload?.args : null;
  if (!args || typeof args !== 'object') return null;
  const lines = [['to', `${task.payload.model} (${task.payload.address})`], ['picture', args.source],
    ...(args.region ? [['part', ['x', 'y', 'width', 'height'].map((key) => `${key} ${args.region[key]}`).join(', ') + ' px']] : []),
    ['question', args.question]];
  return (
    <div role="region" aria-label="Picture to send" style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', maxHeight: 320, overflow: 'auto', overflowWrap: 'anywhere' }}>
      {lines.map(([name, value]) => <div key={name} style={{ whiteSpace: 'pre-wrap' }}><span style={{ color: 'var(--ink-2)' }}>{name} · </span>{String(value)}</div>)}
    </div>
  );
}

/** H305: the whole code a card would run, where, and what the yes covers. */
function CodeToRun({ task }) {
  const args = task.kind === 'toolrpc.execute_code_run' ? task.payload?.args : null;
  if (typeof args?.code !== 'string') return null;
  const says = [['runs on', args.account ? `${args.place} (${args.account})` : args.place], ['image', args.image], ['is given', args.given],
    ['your yes covers', args.covers === 'session'
      ? `later code of the same conversation, without another question, until its session ends (${Math.max(1, Math.floor(args.idle_seconds / 60))} minutes without use, or a reset)`
      : 'this code, once']];
  return (
    <div role="region" aria-label="Code to run" style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', maxHeight: 320, overflow: 'auto', overflowWrap: 'anywhere' }}>
      {says.map(([name, value]) => <div key={name}><span style={{ color: 'var(--ink-2)' }}>{name} · </span>{String(value)}</div>)}
      <code style={{ display: 'block', whiteSpace: 'pre-wrap', marginTop: 4 }}>{args.code}</code>
    </div>
  );
}

/** The whole of what a media card plays or stops and on which device, or each picture and clip that
    becomes one video, before the decision. */
function MediaToPlay({ task }) {
  const lines = ['media.present', 'media.restore'].includes(task.kind) || (task.kind === 'media.video' && task.payload?.render)
    ? task.payload?.preview : null;
  if (!lines || typeof lines !== 'object') return null;
  return (
    <div role="region" aria-label="Media request" style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', maxHeight: 320, overflow: 'auto', overflowWrap: 'anywhere' }}>
      {Object.entries(lines).map(([name, value]) => <div key={name}><span style={{ color: 'var(--ink-2)' }}>{name} · </span>{String(value)}</div>)}
    </div>
  );
}

/** What the hub says this request keeps about people, in view before the decision. */
function PrivacyNote({ task }) {
  const text = task.payload?.privacy_note;
  if (typeof text !== 'string' || !text) return null;
  return <div role="note" aria-label="Privacy" style={{ ...noteS, margin: '4px 0 8px 12px', color: 'var(--amber)', overflowWrap: 'anywhere' }}>{text}</div>;
}

export function DecisionInboxPanel() {
  const say = inTwo(useRomanian());   // H284 — what carries the decision, in the page's language
  const { d, e, loading, reload } = useApi(DOCKET_FEED_PATH, true, true);  // admin
  useEffect(() => {
    window.addEventListener('nerva:image-proposed', reload);
    return () => window.removeEventListener('nerva:image-proposed', reload);
  }, [reload]);
  const pending = arr(d, 'tasks');
  const taskIds = new Set(pending.map(t => t.id));
  const groupLeaders = new Map();
  const groupFollowers = new Set();
  arr(d, 'groups').forEach(group => {
    const members = group.member_ids;
    // A group is drawn as one only when "reject group" can send it back as the hub sent it
    // (api/decisions.ts rejectGroup: an id, the snapshot, task-id members); otherwise its
    // members are cards of their own.
    if (!Array.isArray(members) || members.length < 2 || members.length !== group.count
        || new Set(members).size !== members.length || !members.includes(group.leader_id)
        || !members.every(id => taskIds.has(id) && Number.isSafeInteger(id) && id > 0)
        || typeof group.id !== 'string' || !group.id || typeof group.snapshot !== 'string' || !group.snapshot) return;
    groupLeaders.set(group.leader_id, group);
    members.forEach(id => { if (id !== group.leader_id) groupFollowers.add(id); });
  });
  // H137 — `?card=<id>` (a chat reply's link to the card its turn queued) shows that card
  // first, outlined and scrolled into view; deciding it is the same as any other card.
  const focusCard = (() => {
    try { const v = Number(new URLSearchParams(window.location.search).get('card')); return Number.isSafeInteger(v) && v > 0 ? v : null; }
    catch { return null; }
  })();
  const unfocused = pending.filter(t => !groupFollowers.has(t.id));
  const cards = focusCard == null ? unfocused
    : [...unfocused.filter(t => t.id === focusCard), ...unfocused.filter(t => t.id !== focusCard)];
  const [shownCards, setShownCards] = useState(10);
  useEffect(() => {
    if (focusCard == null) return;
    const el = document.getElementById('decision-card-' + focusCard);
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'center' });
  }, [focusCard, pending.length]);
  // H277: an opinion is advisory. Poll only queued/running judgments, with a
  // separate wall-clock budget per card (32 queued items / two judge slots).
  // Loading, failed reads and unrelated refreshes never extend that budget.
  const judgeDeadlines = useRef(new Map());
  const [judgeExpired, setJudgeExpired] = useState(new Set());
  useEffect(() => {
    if (!d) return;
    const timeout = Number(d.judge?.timeout);
    const budget = (17 * (Number.isFinite(timeout) && timeout > 0 ? timeout : 20) + 5) * 1000;
    const now = Date.now();
    const deadlines = new Map();
    const waiting = [];
    arr(d, 'tasks').forEach(t => {
      if (judgeDeadlines.current.has(t.id)) deadlines.set(t.id, judgeDeadlines.current.get(t.id));
      if (t.judge_pending === true && !t.judge) {
        if (!deadlines.has(t.id)) deadlines.set(t.id, now + budget);
        waiting.push(t.id);
      }
    });
    judgeDeadlines.current = deadlines;
    let timer;
    const schedule = () => {
      const current = Date.now();
      setJudgeExpired(new Set(waiting.filter(id => deadlines.get(id) <= current)));
      const remaining = waiting.map(id => deadlines.get(id) - current).filter(ms => ms > 0);
      if (!remaining.length) return;
      timer = window.setTimeout(() => {
        // Re-check real time after browser throttling before issuing a read.
        if (waiting.some(id => deadlines.get(id) > Date.now())) reload();
        schedule();
      }, Math.min(3000, ...remaining));
    };
    schedule();
    return () => window.clearTimeout(timer);
  }, [d, reload]);
  const interrupts = useApi('/autonomy/interrupts', true, true);   // admin — the calm-by-the-numbers budget
  const ib = interrupts.d;
  const plans = useApi(PLANS_PATH, true, true);   // H315 — the agent's checklists, intent before the card
  const changes = useApi(SKILL_CHANGES_PATH, true, true);   // H318 — skill changes, each with its whole diff
  const batches = useApi(SKILL_BATCHES_PATH, true, true);   // H665 — atomic multi-skill batches
  const umbrellas = useApi(SKILL_CONSOLIDATIONS_PATH, true, true);   // H348 — applied consolidations, with undo
  const cardFeed = useApi(TOOL_CARDS_PATH, true, true);   // H487 — requests that wait as tool cards
  const [imageReturn,setImageReturn] = useState<number | null>(null);
  const [editing, setEditing] = useState(null);   // task id whose payload is being edited
  const [draft, setDraft] = useState('');
  const [decisionReasons, setDecisionReasons] = useState<Record<string, string>>({});
  const [groupError, setGroupError] = useState('');
  const [consentPending, setConsentPending] = useState(new Set<number>());
  const consentOffer = (task) => {
    const offer = task?.consent_offer;
    if (!offer || !/^[a-f0-9]{64}$/.test(offer.revision || '')
        || !Number.isSafeInteger(offer.count) || offer.count < 1 || offer.count > 64
        || !Array.isArray(offer.choices) || offer.choices.join(',') !== 'session,always,deny'
        || !Array.isArray(offer.categories) || !offer.categories.length || offer.categories.length > 64
        || !offer.categories.every(category => typeof category.description === 'string'
          && category.description.length > 0 && category.description.length <= 500
          && typeof category.permanent === 'boolean')) return null;
    return offer;
  };
  // While the demo sample is on, no request is decided here (api/decisions.ts would refuse too).
  const demo = demoActive();
  // The requests whose decision is in flight: one decision per request at a time, whatever
  // clicks arrive before the answer (the ref answers at once; the state disables the controls).
  const inflight = useRef(new Set<number>());
  const [inFlight, setInFlight] = useState<ReadonlySet<number>>(new Set());
  const hold = (ids) => {
    if (ids.some(id => inflight.current.has(id))) return false;
    ids.forEach(id => inflight.current.add(id));
    setInFlight(new Set(inflight.current));
    return true;
  };
  const release = (ids) => {
    ids.forEach(id => inflight.current.delete(id));
    setInFlight(new Set(inflight.current));
  };
  // A click that is the first of its sequence (or came from the keyboard): the second click of a
  // double-click is not a decision.
  const firstClick = (ev) => !(ev && ev.detail > 1);
  const decideConsent = (task, choice) => {
    const offer = consentOffer(task);
    if (!offer || consentPending.has(task.id)) return;
    const reason = (decisionReasons[task.id] || '').trim();
    setGroupError('');
    setConsentPending(previous => new Set(previous).add(task.id));
    const settled = () => setConsentPending(previous => {
      const next = new Set(previous); next.delete(task.id); return next;
    });
    return Promise.resolve().then(() => consentRequest(task.id, { choice, revision: offer.revision, reason })).then((outcome) => {
      settled();
      if (!outcome.ok) setGroupError(outcome.reason || say('Consent offer changed; reload and review.', 'Permisiunea oferită s-a schimbat; reîncarcă și verifică.'));
      reload();
      return outcome.ok;
    }, () => { settled(); setGroupError(say('Consent offer changed; reload and review.', 'Permisiunea oferită s-a schimbat; reîncarcă și verifică.')); return false; });
  };
  const rejectGroup = (group) => {
    const ids = [...group.member_ids];
    if (!hold(ids)) return Promise.resolve(false);
    setGroupError('');
    const reason = (decisionReasons[group.leader_id] || '').trim();
    // A group the client cannot send back (it throws before posting) is said, never swallowed.
    return Promise.resolve().then(() => rejectGroupRequest(group, reason)).then((outcome) => {
      if (!outcome.ok) { setGroupError(outcome.reason || say('Group decision refused; reload and review.', 'Hotărârea pentru grup a fost refuzată; reîncarcă și verifică.')); return false; }
      setDecisionReasons(previous => {
        const next = { ...previous }; group.member_ids.forEach(id => { delete next[id]; }); return next;
      });
      if (group.member_ids.includes(editing)) setEditing(null);
      reload();
      return true;
    }, () => { setGroupError(say('Group decision refused; reload and review.', 'Hotărârea pentru grup a fost refuzată; reîncarcă și verifică.')); return false; })
      .finally(() => release(ids));
  };
  // Resolves true when the hub took the decision; a refusal keeps a confirmation armed and is
  // said in the hub's own words. A second decision about a request in flight is not sent.
  const decide = (id, action, payload?) => {
    if (!hold([id])) return Promise.resolve(false);
    const image = pending.some(t=>t.id===id && isImageProposal(t) && !isCatalogRefreshProposal(t));
    const reason = (decisionReasons[id] || '').trim();
    setGroupError('');
    return Promise.resolve().then(() => decideRequest(id, action, { ...(payload !== undefined ? { payload } : {}), reason })).then((outcome) => {
      if (!outcome.ok) { setGroupError(outcome.reason || say('Decision refused; reload and review.', 'Hotărârea a fost refuzată; reîncarcă și verifică.')); return false; }
      if(image && Number.isSafeInteger(id) && id>0) setImageReturn(id);
      setDecisionReasons(previous => { const next = { ...previous }; delete next[id]; return next; });
      setEditing(null); reload();
      return true;
    }, () => { setGroupError(say('Decision refused; reload and review.', 'Hotărârea a fost refuzată; reîncarcă și verifică.')); return false; })
      .finally(() => release([id]));
  };
  const startEdit = (t) => { setEditing(t.id); setDraft(JSON.stringify(t.payload || {}, null, 2)); };
  // The edited payload: a JSON object, or null while the draft is not one (save & approve waits).
  const draftPayload = (() => {
    try { const p = JSON.parse(draft); return p && typeof p === 'object' && !Array.isArray(p) ? p : null; } catch { return null; }
  })();
  const saveEdit = (id) => (draftPayload ? decide(id, 'edit', draftPayload) : false);
  // The friction a task's accept takes (confirm.tsx confirmStyle): a non-number tier is the
  // strictest; the typed phrase is the docket's (docket/phrases.ts), the edited amount for an edit.
  const acceptTier = (t) => (typeof t.risk_tier === 'number' ? t.risk_tier : Number.NaN);
  // (an edited payload decides whether the request is money, and so whether its amount is typed)
  const acceptPhrase = (t, payload = t.payload) => phraseFor(t, tierKey(t.risk_tier, isMoney({ ...t, payload })), 'typed', 'en', payload);
  // dry-run preview (H12.5) — "see what it'll do before you approve" (the open preview endpoint)
  const [preview, setPreview] = useState(null);   // { id, data }
  const loadPreview = (id) => {
    if (preview && preview.id === id) { setPreview(null); return; }
    setPreview({ id, data: null });
    previewRequest(id)
      .then((r) => setPreview({ id, data: r || {} }))
      .catch(() => setPreview({ id, data: { error: say('preview unavailable', 'previzualizarea nu este disponibilă') } }));
  };
  const tierColor = (n) => n >= 3 ? 'var(--red)' : n === 2 ? 'var(--amber)' : 'var(--ink-2)';
  // The image-proposal predicates live in docket/special.ts (moved unchanged), shared with the docket.
  const cloudImageLabel = (task) => ({'cloud-image':'OpenAI', 'cloud-image-codex':'Codex OAuth',
    'cloud-image-fal':'FAL', 'cloud-image-openrouter':'OpenRouter', 'cloud-image-krea':'Krea',
    'cloud-image-xai':'xAI', 'cloud-image-deepinfra':'DeepInfra'}[task.payload?.plugin]);
  const kreaStyleLines = (raw) => {
    if (typeof raw !== 'string' || raw.length > 22000) return [];
    try {
      const rows = JSON.parse(raw);
      if (!Array.isArray(rows) || rows.length < 1 || rows.length > 10) return [];
      return rows.map(row => {
        if (!row || typeof row !== 'object' || Array.isArray(row)
          || Object.keys(row).sort().join(',') !== 'strength,url'
          || typeof row.url !== 'string' || row.url.length > 2048 || !row.url.startsWith('https://')
          || typeof row.strength !== 'number' || !Number.isFinite(row.strength)
          || row.strength < -2 || row.strength > 2) throw new Error('invalid style reference');
        return `${row.url} · strength ${row.strength}`;
      });
    } catch { return []; }
  };
  return (
    <div id="decision-inbox"><Card title={say('DECISION INBOX', 'DECIZII')} live={asLive(d)}
      sub={d ? `${pending.length} ${say('awaiting you', 'te așteaptă')}` + (ib && ib.per_day != null ? ` · ${ib.used ?? 0}/${ib.per_day} ${say('interrupts today', 'întreruperi azi')}` : '') : null}
      onReload={() => { reload(); interrupts.reload(); plans.reload(); changes.reload(); }}>
      <State e={e} loading={loading} n={pending.length} />
      {demo && <p role="note" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{say('The demo sample is on: the requests in this queue and the skill changes further down cannot be decided here. Exit the demo to decide them.', 'Rulează exemplul demonstrativ: cererile din această coadă și modificările de mai jos nu pot fi hotărâte aici. Ieși din demonstrație ca să le hotărăști.')}</p>}
      {groupError && <div role="alert" style={{ color: 'var(--red)' }}>{groupError}</div>}
      {imageReturn && <p><a href={internalLink("/v2/console/images?image_task="+imageReturn)}>Watch decided image task</a></p>}
      {focusCard != null && !pending.some(t => t.id === focusCard) && d &&
        <p role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{say(`card #${focusCard} is no longer waiting (already decided or withdrawn)`, `cardul #${focusCard} nu mai așteaptă (a fost deja hotărât sau retras)`)}</p>}
      {cards.slice(0, shownCards).map((t, i) => (
        <div key={t.id ?? i} id={t.id != null ? 'decision-card-' + t.id : undefined}
          data-focused={t.id === focusCard ? 'true' : undefined}
          style={t.id === focusCard ? { outline: '1px solid var(--accent)', borderRadius: 4 } : undefined}>
          <div className="n-row" style={{ flexWrap: 'wrap' }}>
            <span style={{ ...noteS, color: 'var(--ink-2)', flex: '1 1 12rem', overflowWrap: 'anywhere' }}>{t.title || t.kind || ('task ' + t.id)}</span>
            <span style={{ display: 'flex', flexWrap: 'wrap', gap: 5, alignItems: 'center', maxWidth: '100%' }}>
              {typeof t.risk_tier === 'number' && <Tag c={tierColor(t.risk_tier)}>{say('tier', 'nivel')} {t.risk_tier}</Tag>}
              {approvalModeNote(t.approval_mode, t.asked_under) &&
                <span role="note" title={approvalModeNote(t.approval_mode, t.asked_under).why}
                  aria-label={`Approval mode for ${t.title || t.kind || ('task ' + t.id)}`}
                  style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', padding: '1px 5px', border: '1px solid var(--panel-line)', borderRadius: 3, color: 'var(--ink-2)' }}>
                  {approvalModeNote(t.approval_mode, t.asked_under).label}</span>}
              {t.command_risk?.level && t.command_risk.level !== 'none' &&
                <span role="note" aria-label={`Command risk for ${t.title || t.kind || ('task ' + t.id)}`} data-command-risk={t.command_risk.level}
                  style={{ fontSize: 'var(--n-fs-meta)', flex: '1 1 100%', overflowWrap: 'anywhere', color: t.command_risk.level === 'caution' ? 'var(--ink-2)' : 'var(--red)' }}>
                  {String(t.command_risk.summary || say('This command could not be checked.', 'Comanda nu a putut fi verificată.'))}</span>}
              {!isImageProposal(t) && <button className="tool-btn" title={say('dry-run preview', 'ce ar face, fără să ruleze')} onClick={() => loadPreview(t.id)}>{say('preview', 'previzualizează')}</button>}
              <ConfirmAction tier={acceptTier(t)} className="tool-btn" title={say('accept', 'aprobă')} label={groupLeaders.has(t.id) ? say('approve once', 'aprobă o dată') : '✓'}
                phrase={acceptPhrase(t)} enterConfirms={false} repeatConfirms={false} armedLabel={say('confirm accept', 'confirmă aprobarea')}
                inputLabel={say(`type ${acceptPhrase(t)} to accept ${t.title || t.kind || ('task ' + t.id)}`, `scrie ${acceptPhrase(t)} ca să aprobi ${t.title || t.kind || ('task ' + t.id)}`)}
                groupLabel={say(`confirming accept of ${t.title || t.kind || ('task ' + t.id)}`, `confirmarea aprobării pentru ${t.title || t.kind || ('task ' + t.id)}`)}
                disabled={demo || inFlight.has(t.id) || (t.kind === 'memory.forget' && !memoryApprovalScope(t))} onConfirm={() => decide(t.id, 'accept')} />
              {!isImageProposal(t) && t.kind !== VOICE_COMMAND_KIND && t.kind !== 'memory.forget' && t.kind !== ERASE_CHATS_KIND && <button className="tool-btn" title={say('edit', 'editează')} disabled={demo || inFlight.has(t.id)} onClick={() => startEdit(t)}>{say('edit', 'editează')}</button>}
              <button className="tool-btn" title={say('reject', 'refuză')} disabled={demo || inFlight.has(t.id)} onClick={(ev) => { if (firstClick(ev)) decide(t.id, 'reject'); }}>✕</button>
              <button className="tool-btn" title={say('defer', 'amână')} disabled={demo || inFlight.has(t.id)} onClick={(ev) => { if (firstClick(ev)) decide(t.id, 'defer'); }}>{say('defer', 'amână')}</button>
              {groupLeaders.has(t.id) && <ConfirmAction tier={RISK_TIER.REVERSIBLE} className="tool-btn" label={say('reject group', 'refuză grupul')} repeatConfirms={false}
                armedLabel={say(`confirm reject all ${groupLeaders.get(t.id).count}`, `confirmă refuzul pentru toate ${groupLeaders.get(t.id).count}`)}
                disabled={demo || groupLeaders.get(t.id).member_ids.some(id => inFlight.has(id))}
                onConfirm={() => rejectGroup(groupLeaders.get(t.id))} />}
            </span>
          </div>
          {typeof t.approval_deadline_at === 'string' && Number.isFinite(Date.parse(t.approval_deadline_at)) &&
            <div role="note" aria-label={say(`Approval deadline for ${t.title || t.kind || ('task ' + t.id)}`, `Termenul de aprobare pentru ${t.title || t.kind || ('task ' + t.id)}`)}
              style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 4 }}>
              {say('Expires without a response:', 'Expiră fără răspuns:')} <time dateTime={t.approval_deadline_at}>
                {showDateTime(t.approval_deadline_at)}
              </time>
            </div>}
          {groupLeaders.has(t.id) && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>
            {say(`${groupLeaders.get(t.id).count} matching requests · approval applies only to this task; the next remains pending.`, `cereri identice: ${groupLeaders.get(t.id).count} · aprobarea e doar pentru sarcina aceasta; următoarea așteaptă în continuare.`)}
          </div>}
          <textarea aria-label={say(`Your decision reason for ${t.title || t.kind || ('task ' + t.id)}`, `Motivul hotărârii tale pentru ${t.title || t.kind || ('task ' + t.id)}`)}
            placeholder={say('Your decision reason (optional)', 'Motivul hotărârii tale (opțional)')} maxLength={280}
            value={decisionReasons[t.id] || ''} style={taS}
            onChange={event => setDecisionReasons(previous => ({ ...previous, [t.id]: event.target.value }))} />
          {t.kind === 'prompt_optimization' && <div style={{ margin: '6px 0 10px 12px', maxWidth: '100%' }}>
            <p>Accept approves this proposal and closes this review. The current prompt stays unchanged. Copy any text you want to keep before accepting. Save a new version separately in Prompt VC.</p>
            <details>
              <summary>Proposed prompt (read only)</summary>
              <div role="region" aria-label="Full proposed prompt" style={{ marginTop: 8, maxHeight: 320, overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                {typeof t.payload?.proposed_prompt === 'string' ? t.payload.proposed_prompt : 'Proposed prompt unavailable.'}
              </div>
            </details>
          </div>}
          {t.kind === 'agent_promotion' && <div role="region" aria-label="Promotion proposal review" style={{ margin: '6px 0 10px 12px', maxWidth: '100%', overflowWrap: 'anywhere' }}>
            <p>Accept records your review and closes this proposal. Activate the agent separately in Learning.</p>
            {typeof t.payload?.source_agent === 'string' && t.payload.source_agent.trim() && <p>Source agent · {t.payload.source_agent}</p>}
            {Number.isSafeInteger(t.payload?.count) && t.payload.count >= 0 && <p>Interactions · {t.payload.count}
              {Number.isSafeInteger(t.payload?.threshold) && t.payload.threshold > 0 && <> / {t.payload.threshold} threshold</>}
            </p>}
            <p>Rationale · {typeof t.payload?.rationale === 'string' && t.payload.rationale.trim() ? t.payload.rationale : 'unavailable'}</p>
          </div>}
          {consentOffer(t) && <div role="group" aria-label={say('Reusable terminal consent', 'Permisiune refolosibilă pentru terminal')} style={{ margin: '6px 0 10px 12px', fontSize: 'var(--n-fs-meta)' }}>
            {consentOffer(t).categories.map((category, index) => <div key={index}>
              {category.description}{!category.permanent && say(' · session only', ' · doar pentru sesiune')}
            </div>)}
            <div>{say(`Applies to ${consentOffer(t).count} matching requests.`, `Cereri la care se aplică: ${consentOffer(t).count}.`)}</div>
            <div style={{ display: 'flex', gap: 6, marginTop: 5 }}>
              <button className="tool-btn" disabled={consentPending.has(t.id) || demo} onClick={(ev) => { if (firstClick(ev)) decideConsent(t, 'session'); }}>{say('Allow this session', 'Permite în această sesiune')}</button>
              <ConfirmAction tier={RISK_TIER.REVERSIBLE} className="tool-btn" label={say('Allow always', 'Permite mereu')} armedLabel={say('confirm allow always', 'confirmă: permite mereu')}
                prompt={say(`a standing permission for ${consentOffer(t).count} matching requests`, `o permisiune permanentă; cereri la care se aplică: ${consentOffer(t).count}`)} repeatConfirms={false}
                disabled={consentPending.has(t.id) || demo} onConfirm={() => decideConsent(t, 'always')} />
              <button className="tool-btn" disabled={consentPending.has(t.id) || demo} onClick={(ev) => { if (firstClick(ev)) decideConsent(t, 'deny'); }}>{say('Deny matching requests', 'Refuză cererile identice')}</button>
            </div>
            {consentOffer(t).categories.some(category => !category.permanent)
              && <div>{say('Session-only warnings stay limited to this session when you choose always.', 'Avertismentele valabile doar pentru sesiune rămân în această sesiune și când alegi „mereu”.')}</div>}
          </div>}
          {t.judge?.advisory === false && <div role="note" aria-label={String(t.kind).startsWith('toolrpc.file_') ? 'Guardian verdict on a file edit' : 'Guardian terminal verdict'} style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
            <div style={{ color: 'var(--amber)' }}>
              {t.judge.decision === 'deny' ? say('Guardian denied this', 'Gardianul a refuzat') : say('Guardian escalated this', 'Gardianul îți trimite')} {String(t.kind).startsWith('toolrpc.file_') ? say('file edit', 'modificarea acestui fișier') : say('command', 'această comandă')} · {say('awaiting your decision', 'așteaptă hotărârea ta')}
            </div>
            <div style={{ color: 'var(--ink-2)' }}>
              {t.judge.judge?.provider || 'unknown provider'} · {t.judge.judge?.model || 'unknown model'} · {t.judge.judge?.local ? 'local' : 'remote'}
            </div>
            <div>{say('Your approval applies once to this task.', 'Aprobarea ta e valabilă o singură dată, pentru această sarcină.')}</div>
          </div>}
          {t.judge && t.judge.advisory !== false && <div role="note" aria-label="Advisory model opinion" style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
            <div style={{ color: 'var(--ink-2)' }}>{say('Model opinion · advisory only · you decide', 'Părerea unui model · doar un sfat · tu hotărăști')}</div>
            <div style={{ color: Number(t.judge.score) >= 70 ? 'var(--amber)' : 'var(--ink-2)' }}>
              {say('Risk score', 'Scor de risc')} {t.judge.score}/100 · {t.judge.judge?.provider || 'unknown provider'} · {t.judge.judge?.model || 'unknown model'} · {t.judge.judge?.local ? 'local' : 'remote'}
            </div>
            {t.judge.truncated && <div style={{ color: 'var(--amber)' }}>{say('Judged on a shortened copy of the task.', 'Judecată după o copie scurtată a sarcinii.')}</div>}
            {Array.isArray(t.judge.flags) && t.judge.flags.length > 0 && <div style={{ color: 'var(--amber)' }}>
              <div>{say('Flagged arguments may have manipulated this model opinion.', 'Argumentele marcate pot să fi influențat părerea modelului.')}</div>
              {t.judge.flags.map((flag, k) => <Tag key={k} c="var(--amber)">{String(flag)}</Tag>)}
            </div>}
            <blockquote style={{ margin: '4px 0', whiteSpace: 'pre-wrap', fontStyle: 'italic' }}>{t.judge.rationale || say('No rationale supplied.', 'Fără explicație.')}</blockquote>
          </div>}
          {!t.judge && t.judge_pending === true && <div style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            {t.judge_mode === 'smart'
              ? (judgeExpired.has(t.id) ? say('Guardian review is taking longer · refresh to check again; you can decide now.', 'Verificarea gardianului durează mai mult · actualizează ca să verifici din nou; poți hotărî acum.') : say('Guardian review pending · you can decide now.', 'Gardianul încă verifică · poți hotărî acum.'))
              : (judgeExpired.has(t.id) ? say('Advisory model opinion is taking longer · refresh to check again; you can decide now.', 'Părerea modelului durează mai mult · actualizează ca să verifici din nou; poți hotărî acum.') : say('Advisory model opinion pending · you can decide now.', 'Părerea modelului încă nu a venit · poți hotărî acum.'))}
          </div>}
          {isImageProposal(t) && <div style={{ fontSize: 'var(--n-fs-label)', margin: '6px 0' }}>
            {isCatalogRefreshProposal(t) ? <>
              <p>DeepInfra catalog refresh · GET {t.payload.url}</p>
              <p>This reads the provider catalog after approval. It does not submit paid image generation.</p>
              {Number.isSafeInteger(t.id) && t.id > 0 && <p>Decision Inbox task {t.id} · check Images configuration after approval.</p>}
            </> : <>
            <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{typeof (isCloudImageProposal(t) ? t.payload?.image?.body?.prompt : t.payload?.args?.prompt) === 'string' ? (isCloudImageProposal(t) ? t.payload.image.body.prompt : t.payload.args.prompt).slice(0,4000) : 'Image prompt unavailable.'}</p>
            {isCloudImageProposal(t) ? <>
              <p>{cloudImageLabel(t)} · {String(t.payload.image.body.selected_model || t.payload.image.body.model || 'unavailable')} · {String(t.payload.image.body.size || 'unavailable')}
                {t.payload.image.body.quality && <> · {String(t.payload.image.body.quality)}</>}
                {t.payload.image.body.resolution && <> · {String(t.payload.image.body.resolution)}</>}
                {' · '}{isKreaResumeProposal(t) ? 'saved job status GET after approval; no generation POST.'
                  : isKreaEnhanceProposal(t) ? 'Enhance 2× potentially paid after approval.'
                  : t.payload.plugin === 'cloud-image-codex' ? 'configured Codex account after approval.' : 'potentially paid after approval.'}</p>
              {t.payload.plugin === 'cloud-image-openrouter' && <p style={{ overflowWrap: 'anywhere' }}>Provider limits · {providerLimits(t.payload.image.provider_routing)}</p>}
              {isKreaResumeProposal(t) && <p>Resume saved Krea job {t.payload.image.resume.job_id} from image task {t.payload.image.resume.task_id}.</p>}
              {kreaEnhanceDetails(t) && <>
                <p>Enhance 2× may alter detail. Source image task {t.payload.image.enhance.task_id} · artifact {t.payload.image.enhance.artifact_id}.</p>
                <p style={{overflowWrap:'anywhere'}}>Source image URL · {t.payload.image.body.image_url}</p>
              </>}
              {t.payload.plugin === 'cloud-image-krea' && <>
                {!kreaEnhanceDetails(t) && <p>{t.payload.image.body.modality === 'style_guided_generation' ? 'Style-guided generation' : 'Text-to-image generation'}
                  {t.payload.image.body.creativity && <> · creativity {String(t.payload.image.body.creativity)}</>}</p>}
                {t.payload.image.body.modality === 'style_guided_generation' && <p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>
                  Style references · {kreaStyleLines(t.payload.image.body.style_references_json).join('\n') || 'unavailable'}
                </p>}
              </>}
              {Array.isArray(t.payload.image.body.references) && t.payload.image.body.references.length > 0 && <p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>
                References · {t.payload.image.body.references.slice(0,16).map(ref=>typeof ref === 'string' ? ref.slice(0,2048) : 'unavailable').join('\n')}
              </p>}
            </> : <LocalImageProposalPreview args={t.payload?.args} />}
            <p>Changes require a fresh proposal in Images. Reject this proposal before replacing it.</p>
            {Number.isSafeInteger(t.id) && t.id > 0 && <a href={internalLink("/v2/console/images?image_task=" + t.id)}>Watch image task</a>}
            </>}
          </div>}
          {t.kind === RETENTION_KIND && <RetentionCard task={t} />}
          {t.kind === VOICE_COMMAND_KIND && <VoiceCommandCard task={t} />}
          {t.kind === 'memory.forget' && <MemoryApprovalScope task={t} />}
          <MessageToSend task={t} />
          <PictureToSend task={t} />
          <CodeToRun task={t} />
          <MediaToPlay task={t} />
          {t.kind === ERASE_CHATS_KIND && <ErasedChats task={t} />}
          {t.kind === UNINSTALL_KIND && <UninstallRequest task={t} />}
          <PrivacyNote task={t} />
          {t.rollback && <div style={{ margin: '3px 0 7px 12px', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            <div><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>{say('rollback', 'cum se anulează')} · </span>{t.rollback.description}</div>
            {t.rollback.limitations && <div style={{ color: 'var(--amber)', marginTop: 2 }}>{t.rollback.limitations}</div>}
          </div>}
          {preview && preview.id === t.id && (
            <div style={{ margin: '4px 0 8px 12px', fontSize: 'var(--n-fs-meta)' }}>
              {preview.data === null ? <span style={{ color: 'var(--ink-2)' }}>{say('previewing…', 'se pregătește…')}</span>
                : preview.data.error ? <span style={{ color: 'var(--amber)' }}>{preview.data.error}</span>
                : (
                  <>
                    <div style={{ color: 'var(--ink-2)' }}>{preview.data.summary || preview.data.title || 'dry run'}</div>
                    {preview.data.prompt && (preview.data.prompt.available === true
                      ? <div style={{ maxHeight: 320, overflow: 'auto', marginTop: 6 }}>
                        <div role="note" aria-label="Complete pending question" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                          {preview.data.prompt.text}
                        </div>
                        <ol>{(preview.data.prompt.choices || []).map((choice, k) =>
                          <li key={k} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{choice}</li>)}</ol>
                      </div>
                      : <div style={{ color: 'var(--amber)', marginTop: 6 }}>
                        {say('This question has expired or its live delivery is unavailable.', 'Întrebarea a expirat sau nu mai poate fi livrată.')}
                      </div>)}
                    <div style={{ display: 'flex', gap: 5, marginTop: 3, flexWrap: 'wrap', alignItems: 'center' }}>
                      {preview.data.kept_copy
                        ? <Tag>{preview.data.kept_copy.restorable ? say('restorable', 'se poate reface') : say('copy kept', 'copie păstrată')}</Tag>
                        : preview.data.irreversible && <Tag c="var(--red)">{say('irreversible', 'nu se poate anula')}</Tag>}
                      <Tag c={preview.data.would_execute ? 'var(--green)' : 'var(--ink-2)'}>{preview.data.would_execute ? say('would execute', 'ar rula') : say('would queue', 'ar intra în coadă')}</Tag>
                      {['toolrpc.terminal_run', 'toolrpc.file_patch', 'toolrpc.file_write', 'toolrpc.file_delete', 'toolrpc.channel_send', 'toolrpc.text_to_speech', 'toolrpc.skill_run', 'toolrpc.outside_agent', 'toolrpc.execute_code_run', 'toolrpc.vision_analyze_cloud', 'toolrpc.browser_run', 'channel.reply', 'writeback.github.review_pull', 'media.present', 'media.restore', 'skills.publish', 'skills.publish_target', 'ui_plugins.install', 'git.action', 'extensions.install', 'extensions.source_add'].includes(t.kind)
                        ? (preview.data.effects || []).map((ef, k) => (
                          <div key={k} style={{ width: '100%', overflowWrap: 'anywhere' }}>
                            {ef.field} <code style={{ whiteSpace: 'pre-wrap' }}>{String(ef.value)}</code>
                          </div>
                        ))
                        : (preview.data.effects || []).slice(0, 4).map((ef, k) => (
                          <Tag key={k}>{typeof ef === 'string' ? ef : (ef.field || ef.summary || 'effect')}</Tag>
                        ))}
                    </div>
                  </>
                )}
            </div>
          )}
          {editing === t.id && t.kind !== 'memory.forget' && (
            <div style={{ margin: '6px 0' }}>
              <textarea value={draft} onChange={(ev) => setDraft(ev.target.value)} style={{ ...codeS, minHeight: 80 }} />
              {!draftPayload && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>{say('the payload is not a JSON object yet', 'datele nu sunt încă un obiect JSON')}</div>}
              <div style={{ display: 'flex', gap: 6, marginTop: 4, flexWrap: 'wrap', alignItems: 'center' }}>
                <ConfirmAction tier={acceptTier(t)} className="tool-btn" label={say('save & approve', 'salvează și aprobă')}
                  phrase={acceptPhrase(t, draftPayload ?? t.payload)} enterConfirms={false} repeatConfirms={false}
                  armedLabel={say('confirm save & approve', 'confirmă: salvează și aprobă')}
                  inputLabel={say(`type ${acceptPhrase(t, draftPayload ?? t.payload)} to save and approve ${t.title || t.kind || ('task ' + t.id)}`, `scrie ${acceptPhrase(t, draftPayload ?? t.payload)} ca să salvezi și să aprobi ${t.title || t.kind || ('task ' + t.id)}`)}
                  disabled={demo || !draftPayload} onConfirm={() => saveEdit(t.id)} />
                <button className="tool-btn" onClick={() => setEditing(null)}>{say('cancel', 'renunță')}</button>
              </div>
            </div>
          )}
        </div>
      ))}
      {cards.length > 10 && <button type="button" className="tool-btn"
        disabled={shownCards >= cards.length} onClick={() => setShownCards(count => count + 10)}>
        {shownCards >= cards.length ? say(`All ${cards.length} decisions shown`, `Sunt arătate toate cele ${cards.length} cereri`)
          : say(`Show more decisions (${cards.length - shownCards} remaining)`, `Arată mai multe cereri (au rămas ${cards.length - shownCards})`)}
      </button>}
      {pending.length === 0 && !toolCards(cardFeed.d).length && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--green)', marginTop: 6 }}>{say('all clear · no decisions waiting', 'totul e în ordine · nicio cerere nu așteaptă')}</div>}
      <ToolCardsInbox reply={cardFeed.d} error={cardFeed.e} onDecided={cardFeed.reload} demo={demo} />
      <SkillChangesInbox reply={changes.d} error={changes.e} onDecided={changes.reload} demo={demo} />
      <SkillBatchesInbox reply={batches.d} error={batches.e} onDecided={() => { batches.reload(); umbrellas.reload(); }} demo={demo} />
      <SkillBatchEditor onApplied={batches.reload} />
      <SkillConsolidation onProposed={batches.reload} />
      <SkillConsolidations reply={umbrellas.d} error={umbrellas.e} demo={demo}
        onChanged={() => { batches.reload(); umbrellas.reload(); }} />
      <PlansInFlight reply={plans.d} error={plans.e} />
    </Card></div>
  );
}

/* HUD-v3 C1 — Missions board. The 0.32 Mission Workspaces backend (long-horizon
   governed work) + its data-layer fetch existed, but no control surface did. Surfaces
   the board with contextual governed-action controls (start/pause/resume/complete/
   cancel) wired to the real user-guarded /api/missions/{id}/{action} routes. */
export function MissionsPanel() {
  const { d, e, loading, reload } = useApi('/api/missions');
  const missions = arr(d, 'missions');
  const statusColor = (s) => s === 'active' ? 'var(--green)' : s === 'paused' ? 'var(--amber)' : s === 'failed' ? 'var(--red)' : s === 'done' ? 'var(--accent-light)' : 'var(--ink-2)';
  // contextual transitions, matching the missions state machine (planned→active→paused→done)
  const actionsFor = (s) => s === 'planned' ? ['start'] : s === 'active' ? ['pause', 'complete', 'cancel'] : s === 'paused' ? ['resume', 'cancel'] : [];
  return (
    <Card title="MISSIONS" live={asLive(d)} sub={d ? `${missions.length} workspaces` : null} onReload={reload}>
      <State e={e} loading={loading} n={missions.length} />
      {missions.slice(0, 12).map((m, i) => (
        <Row key={m.id ?? i}>
          <span style={{ ...noteS, color: 'var(--ink-2)' }}>{m.title || '(untitled)'}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={statusColor(m.status)}>{m.status}</Tag>
            <Tag>{m.steps_used ?? 0}/{m.max_steps ?? '—'}</Tag>
            {actionsFor(m.status).map((a) => (
              <button key={a} className="tool-btn" onClick={() => act('/api/missions/' + m.id + '/' + a, {}, reload)}>{a}</button>
            ))}
          </span>
        </Row>
      ))}
    </Card>
  );
}

/* HUD-v3 C2 (per-agent half) — the per-agent autonomy dial. PR 0 (#418) made
   AutonomyPolicy.agent_modes enforceable (one agent AUTO/ASK/OFF while the rest follow
   the global mode) but there was no control surface. This is it: GET /autonomy/policy
   shows the global mode + each per-agent override; POST sets one; mode=default clears it
   (falls back to global). Admin-guarded. Complements the global AutonomyMode in modes2.
   Phase B (PHASE_B_PLAN.md §4.2, §0.5): an agent made to ask less — a looser override, or a cleared
   one that falls back to a looser global mode — takes two steps (ConfirmAction tier 1), decided on
   the policy asked again at the press, never on the last read; a stricter one is one click, as in
   the running head and Work › Autonomy. While the demo sample is on nothing here changes a mode. */
const AGENT_MODES = ['auto', 'ask', 'off'] as const;
type AgentMode = typeof AGENT_MODES[number];
const agentModeKnown = (m: unknown): m is AgentMode => typeof m === 'string' && (AGENT_MODES as readonly string[]).includes(m);
const AGENT_MODE_RANK: Record<AgentMode, number> = { auto: 0, ask: 1, off: 2 };

/** Whether giving `agent` the override `target` ('default' clears it) makes it ask less than it does
 *  now, read from a policy answer ({global, agents}); unknown counts as looser, except a move to Off. */
export function agentOverrideLoosens(policy: unknown, agent: string, target: string): boolean {
  if (target === 'off') return false;
  const p = (policy && typeof policy === 'object' ? policy : {}) as { global?: unknown; agents?: Record<string, unknown> };
  const global = agentModeKnown(p.global) ? p.global : null;
  const own = p.agents && typeof p.agents === 'object' ? p.agents[agent] : undefined;
  const from = own === undefined ? global : agentModeKnown(own) ? own : null;
  const to = target === 'default' ? global : agentModeKnown(target) ? target : null;
  if (!from || !to) return true;
  return AGENT_MODE_RANK[to] < AGENT_MODE_RANK[from];
}

export function AgentAutonomyPanel() {
  const { d, e, loading, reload } = useApi('/autonomy/policy', true, true);  // admin-guarded
  const demo = demoActive();
  const globalMode = (d && d.global) || '—';
  const agents = (d && d.agents) || {};
  const entries = Object.keys(agents).map((k) => [k, agents[k]]);
  const [agent, setAgent] = useState('');
  const [mode, setMode] = useState('ask');
  // H484: a refused override write (422 invalid agent, 503 not saved / not in force) is
  // shown with what the agent actually runs — it used to be ignored.
  const [refusal, setRefusal] = useState(null);
  // a looser override waiting for its second step, with the policy it was decided on
  const [confirming, setConfirming] = useState<{ agent: string; mode: string; to: string } | null>(null);
  const [checking, setChecking] = useState(false);
  const setPolicy = (ag, m) => {
    setRefusal(null);
    return setAgentAutonomyMode(ag, m)
      .then((r) => { setRefusal(agentModeRefusalNote(ag, m, r)); reload(); })
      .catch(() => { setRefusal(`${ag}: ${m} was not applied (the hub refused the request)`); });
  };
  const request = async (ag: string, m: string) => {
    if (demo || checking) return;
    setChecking(true);
    setRefusal(null);
    setConfirming(null);
    let policy: unknown = null;
    try { policy = await apiGet('/autonomy/policy', { admin: true }); } catch { /* unknown: asks twice */ }
    setChecking(false);
    if (agentOverrideLoosens(policy, ag, m)) {
      const global = policy && typeof policy === 'object' ? (policy as { global?: unknown }).global : null;
      setConfirming({ agent: ag, mode: m, to: m === 'default' ? (agentModeKnown(global) ? global : 'the global mode') : m });
      return;
    }
    await setPolicy(ag, m);
  };
  const modeColor = (m) => m === 'auto' ? 'var(--green)' : m === 'ask' ? 'var(--amber)' : m === 'off' ? 'var(--red)' : 'var(--ink-2)';
  const loosenPrompt = (ag: string, to: string) => to === 'auto'
    ? `${ag} on Auto: its reversible actions run without asking.`
    : to === 'ask' ? `${ag} on Ask: work approved earlier can run; anything with a side effect still waits for you.`
      : `${ag} follows ${to}, which may ask less than it does now.`;
  return (
    <Card title="PER-AGENT AUTONOMY" live={asLive(d)} sub={d ? `global: ${globalMode}` : null} onReload={reload}>
      <State e={e} loading={loading} n={entries.length} />
      {demo && <p role="note" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '4px 0' }}>The demo sample is on: no agent's approval mode is changed here. Exit the demo to change one.</p>}
      {entries.map(([ag, m]) => (
        <Row key={ag}>
          <span style={{ ...mono, color: 'var(--ink-2)' }}>{ag}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag c={modeColor(m)}>{m}</Tag>
            <button className="tool-btn" title="clear (follow global)" aria-label={`clear ${ag}'s override (follow the global mode)`}
              disabled={demo || checking} onClick={() => { void request(ag, 'default'); }}>✕</button>
          </span>
        </Row>
      ))}
      {entries.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>no overrides · every agent follows the global mode ({globalMode})</div>}
      {(d?.floor?.mode === 'ask' || d?.floor?.mode === 'off') && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        this hub never asks less than {d.floor.mode} ({d.floor.source === 'managed' ? "your administrator's policy" : 'the floor in Settings, autonomy.mode_floor'})</div>}
      {globalMode === 'off' && entries.length > 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>the global mode is off: no override applies</div>}
      {refusal && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{refusal}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
        <input value={agent} onChange={(ev) => setAgent(ev.target.value)} placeholder="agent" aria-label="Agent id"
          disabled={demo} style={{ ...inpS, flex: 1 }} />
        <select value={mode} onChange={(ev) => setMode(ev.target.value)} aria-label="Approval mode for that agent"
          disabled={demo} style={{ ...inpS }}>
          <option value="auto">auto</option><option value="ask">ask</option><option value="off">off</option>
        </select>
        <button className="tool-btn" disabled={demo || checking}
          onClick={() => { if (agent.trim()) { void request(agent.trim(), mode); setAgent(''); } }}>set</button>
      </div>
      {confirming && <div style={{ marginTop: 6 }}>
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} armed block repeatConfirms={false}
          label={`${confirming.agent} on ${confirming.to}`} groupLabel="Confirm the looser approval mode"
          prompt={loosenPrompt(confirming.agent, confirming.to)}
          armedLabel={confirming.mode === 'default' ? `Clear ${confirming.agent}'s override` : `Switch ${confirming.agent} to ${confirming.mode}`}
          cancelLabel="cancel" onCancel={() => setConfirming(null)}
          onConfirm={() => setPolicy(confirming.agent, confirming.mode).then(() => setConfirming(null))} />
      </div>}
    </Card>
  );
}

/* HUD-v3 C9 (data controls) — Backup & Export. The 0.14/H23.8 backup + H23.9 export
   backend (consistent SQLite snapshots, restore-drill, portable JSON takeout) had no
   control surface. This is the data-sovereignty front door: list snapshots, back up
   now, restore-drill verify, export-my-data. All admin-guarded. */
export function BackupPanel() {
  const { d, e, loading, reload } = useApi('/api/admin/backup', true, true);  // admin-guarded
  const backups = arr(d, 'backups');
  const [msg, setMsg] = useState(null);
  const sz = (b) => typeof b === 'number' ? (b >= 1e6 ? (b / 1e6).toFixed(1) + 'MB' : Math.max(1, Math.round(b / 1024)) + 'KB') : '—';
  const create = () => apiPost('/api/admin/backup', {}, { admin: true })
    .then((r: any) => { setMsg(backupMadeNote(r, sz(r?.bytes))); reload(); })
    .catch((x) => setMsg(backupNotMadeNote(x)));
  const exportMe = () => actA('/api/admin/export', {}, (r) => setMsg(r && r.bytes ? 'export written · ' + sz(r.bytes) : 'export written'));
  // forget-me (C9, destructive) — the backend requires {"confirm":"FORGET"}; the UI mirrors
  // that hard-to-fat-finger acknowledgement with the tier-3 typed confirmation (H168).
  // Backup-first.
  const forget = () => {
    actA('/api/admin/forget', { confirm: 'FORGET' }, (r) => {
      setMsg(r && r.ok !== false ? 'forgotten · backup-first purge complete' : (r?.warning || 'forget failed'));
      reload();
    }, (x) => setMsg(notDone('forget failed', x)));
  };
  return (
    <Card title="BACKUP · EXPORT · FORGET" live={asLive(d)} sub={d ? `${backups.length} snapshots` : null} onReload={reload}>
      <State e={e} loading={loading} n={backups.length} />
      <StagedRestore staged={d && d.pending_restore} onDone={(s) => { setMsg(s); reload(); }} />
      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
        <button className="tool-btn" onClick={create}>back up now</button>
        <button className="tool-btn" onClick={exportMe}>export my data</button>
        <BackupUpload onDone={(s) => { setMsg(s); reload(); }} />
      </div>
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6, overflowWrap: 'anywhere' }}>{msg}</div>}
      {d && typeof d.key_note === 'string' && d.key_note !== '' && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6, overflowWrap: 'anywhere' }}>{d.key_note}</div>
      )}
      {[d?.not_included, d?.last_restore_note && `Last restore of ${d?.last_restore?.name}: ${d.last_restore_note}.`]
        .filter((line) => typeof line === 'string' && line !== '').map((line) => (
          <div key={line} style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6, overflowWrap: 'anywhere' }}>{line}</div>
        ))}
      {backups.map((b, i) => (
        <div className="n-row" key={JSON.stringify([b.name ?? i, b.modified_at, b.bytes])} style={{ flexWrap: 'wrap' }}>
          <span style={{ ...mono, color: 'var(--ink-2)', flex: '1 1 240px', minWidth: 0, overflowWrap: 'anywhere' }}>{b.name}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap', maxWidth: '100%' }}>
            <Tag>{b.quick ? 'quick' : 'full'}</Tag>
            {b.nightly && <Tag>nightly</Tag>}
            <Tag c={b.encrypted ? 'var(--green)' : 'var(--amber)'}>{b.encrypted ? 'encrypted' : 'unencrypted'}</Tag>
            <Tag>{sz(b.bytes)}</Tag>
            {b.name && <BackupRowActions name={b.name} uploaded={!!b.uploaded} plain={b.encrypted === false} quick={!!b.quick} onRestore={reload} />}
          </span>
        </div>
      ))}
      <CheckpointList />
      <div style={{ marginTop: 8 }}>
        <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label="forget me…" phrase="FORGET" armedLabel="confirm erase"
          prompt="type FORGET to erase all content (backup-first):" style={{ color: 'var(--red)' }} onConfirm={forget} />
      </div>
    </Card>
  );
}

const TODAY_TAGS = { action: ['did', 'var(--green)'], learning: ['learned', 'var(--accent-light)'], followup: ['follow-up', 'var(--amber)'] };

/* H046 review — a learned entry is kept in one of three stores, and what forgetting it
   costs differs: a note or profile fact keeps an undo (the Long-Term Memory panel), a skill
   is archived (recoverable), a stored fact is gone for good (a typed confirmation). */
const TODAY_FORGET = {
  memory: { tier: RISK_TIER.REVERSIBLE, label: 'forget', prompt: (n) => `forget ${n}? (an undo is kept in Long-Term Memory)` },
  user: { tier: RISK_TIER.REVERSIBLE, label: 'forget', prompt: (n) => `forget ${n}? (an undo is kept in Long-Term Memory)` },
  skill: { tier: RISK_TIER.REVERSIBLE, label: 'archive', prompt: (n) => `archive ${n}? (its folder is kept; it can be restored)` },
  // A skill still awaiting the owner's review is discarded, as the review's reject does.
  pending: { tier: RISK_TIER.REVERSIBLE, label: 'discard', prompt: (n) => `discard ${n}? (it awaits review; it is never loaded, its folder is kept)` },
  facts: { tier: RISK_TIER.IRREVERSIBLE_OR_MONEY, label: 'forget', prompt: (n) => `forget ${n} for good? type FORGET` },
};

function todayName(it) {
  if (it.store === 'skill') return `skill ${it.label || it.key}`;
  return String(it.label || it.key || it.entry_id || 'entry');
}

function todayText(it) {
  if (it.kind === 'action') return it.title || `#${it.id}`;
  if (it.kind === 'followup') return it.detail ? `${it.title}: ${it.detail}` : String(it.title || '');
  return it.value ? `${todayName(it)}: ${it.value}` : todayName(it);
}

export function TodayPanel() {
  // P1 G1 — "Today in Jarvis": what Jarvis *did* (autonomy) + *learned* (memory) in one feed.
  // H046 — each entry carries a stable id; a learned one is edited or forgotten by it (the
  // hub crosses kg.write: a halted kernel refuses, and the refusal is shown, not swallowed).
  // What it learned is its notes and the user profile (the curated rings), the skills it
  // learned and stored facts; changing one is an admin write. A skill's text is its whole
  // SKILL.md, edited with `nerva journey edit`, so here a skill is only archived.
  const { d, e, loading, reload } = useApi('/api/dashboard/today');
  const [editing, setEditing] = useState(null);
  const [text, setText] = useState('');
  const [msg, setMsg] = useState(null);
  // H330 — what still names a skill this card archived (a bundle, another skill's
  // related_skills, a job…): shown to the owner who archived it, never dropped.
  const [refs, setRefs] = useState([]);
  const items = (d && d.items) || [];
  const c = (d && d.counts) || {};
  const fmt = (ts) => {
    if (!ts) return '—';
    const t = new Date(String(ts).replace(' ', 'T'));
    return isNaN(t.getTime()) ? String(ts) : showHour(t);
  };
  const refused = (err) => { setRefs([]); setMsg(`refused · ${refusalReason(err)}`); return false; };
  const path = (it) => '/api/dashboard/today/entries/' + encodeURIComponent(it.entry_id);
  const save = (it) => {
    const value = text.trim();
    if (!value) { setMsg('refused · the new text is empty (forget removes an entry)'); return; }
    apiPatch(path(it), { value }, { admin: true })
      .then((r: any) => { setEditing(null); setMsg(r && r.changed === false ? `unchanged · ${todayName(it)}` : `saved · ${todayName(it)}`); reload(); })
      .catch(refused);
  };
  const forget = (it) => apiDelete(path(it), { admin: true })
    .then((r: any) => {
      if (editing === it.entry_id) setEditing(null);
      const done = r && r.discarded ? 'discarded' : it.store === 'skill' ? 'archived' : 'forgot';
      setRefs(Array.isArray(r && r.references) ? r.references.filter((x: any) => arr(x, 'left').length) : []);
      setMsg(`${done} · ${todayName(it)}`); reload();
    })
    .catch(refused);
  return (
    <Card title="TODAY" live={asLive(d)} sub={d ? `${c.actions || 0} did · ${c.learnings || 0} learned` : null} onReload={reload}>
      <State e={e} loading={loading} n={items.length} />
      {items.slice(0, 12).map((it, i) => {
        const [tag, colour] = TODAY_TAGS[it.kind] || [String(it.kind || '?'), 'var(--ink-2)'];
        const changeable = it.kind === 'learning' && !!it.entry_id;
        const editable = changeable && it.store !== 'skill';
        const how = (it.store === 'skill' && it.pending_review ? TODAY_FORGET.pending : TODAY_FORGET[it.store]) || TODAY_FORGET.facts;
        const name = todayName(it);
        return (
          <React.Fragment key={it.entry_id || i}>
            <Row>
              <Tag c={colour}>{tag}</Tag>
              <span title={it.entry_id || undefined} style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {todayText(it)}
              </span>
              <span style={{ marginLeft: 'auto', ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{fmt(it.ts)}</span>
              {changeable && <span style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                {editable && <button className="tool-btn" aria-label={`edit ${name}`} title="change what was learned"
                  onClick={() => { setEditing(it.entry_id); setText(String(it.value ?? '')); setMsg(null); }}>edit</button>}
                <ConfirmAction tier={how.tier} label={how.label} armedLabel={`confirm ${how.label}`} ariaLabel={`${how.label} ${name}`}
                  phrase="FORGET" prompt={how.prompt(name)} onConfirm={() => forget(it)} />
              </span>}
            </Row>
            {editable && editing === it.entry_id && <div style={{ display: 'flex', gap: 6, margin: '4px 0' }}>
              <input aria-label={`new text for ${name}`} value={text} maxLength={it.store === 'facts' ? 2000 : 300}
                onChange={(ev) => setText(ev.target.value)} style={{ ...inpS, flex: 1 }} />
              <button className="tool-btn" onClick={() => save(it)}>save</button>
              <button className="tool-btn" onClick={() => setEditing(null)}>cancel</button>
            </div>}
          </React.Fragment>
        );
      })}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: opensWith(msg, 'refused') ? 'var(--red)' : 'var(--accent-light)', marginTop: 6 }}>{msg}</div>}
      {refs.length > 0 && <div data-testid="today-archive-references">
        <BatchReferences refs={refs} />
      </div>}
    </Card>
  );
}

/* 0.58 — the skill version-history read surface (GET /api/skills/marketplace/history,
   admin). Renders publish/install/uninstall events + per-action stats. Honesty contract:
   when JARVIS_SKILL_HISTORY is off the endpoint reports enabled:false and the panel says
   so plainly rather than implying history is being kept. H346: below it, the skill ledger —
   every change to an installed skill, always recorded, each one undoable. */
export function SkillHistoryPanel() {
  const { d, e, loading, reload } = useApi('/api/skills/marketplace/history', true, true);
  const enabled = !!(d && d.enabled);
  const events = arr(d && d.events);
  const byAction = (d && d.stats && d.stats.by_action) || {};
  return (
    <Card title="SKILL HISTORY" live={d ? (enabled ? 'live' : 'seed') : undefined} sub={d ? (enabled ? `${(d.stats && d.stats.total) || 0} events` : 'disabled') : null} onReload={reload}>
      <State e={e} loading={loading} n={events.length} />
      {d && !enabled && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>package events are empty until JARVIS_SKILL_HISTORY is on — rollback does not depend on this ledger; its control is in SKILLS MARKETPLACE</div>}
      {enabled && Object.keys(byAction).length > 0 && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>actions</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            {Object.entries(byAction).map(([a, n]) => <Tag key={a}>{String(n)} {a}</Tag>)}
          </span>
        </Row>
      )}
      {events.slice(0, 8).map((ev, i) => (
        <Row key={ev.id || i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{ev.name}</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{ev.action} · {ev.version}</span>
        </Row>
      ))}
      <SkillLedger />
    </Card>
  );
}

/* 0.46 — the generated-media catalog read surface (GET /api/media/catalog). Renders
   recent items + per-kind stats. Honesty contract: when JARVIS_MEDIA_CATALOG is off the
   endpoint reports enabled:false and the panel says so (prompts are sensitive, so nothing
   is recorded by default). */
export function MediaGalleryPanel() {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [exportError, setExportError] = useState('');
  const [exporting, setExporting] = useState(false);
  const { data: d, items, scanned, error: e, loading, reload, more, revision } = useMediaGallery(query, kind);
  useEffect(() => { setSelected([]); setExportError(''); }, [query, kind, revision]);
  useEffect(() => { setSelected(previous => previous.filter(key => items.some(it => galleryItemKey(it) === key && it.available))); }, [items]);
  const enabled = !!d?.enabled;
  const byKind = d?.stats?.by_kind || {};
  const available = items.filter(it => it.available);
  const hasMore = !!d?.page?.next_cursor;
  return (
    <Card title="MEDIA GALLERY" live={d ? (enabled ? 'live' : 'seed') : undefined}
      sub={d ? (enabled ? `${d.page ? `${d.page.catalog_total} retained · ` : ''}${items.length} matches loaded · ${scanned} scanned` : 'disabled') : null} onReload={reload}>
      <State e={e} loading={loading} n={items.length} />
      {d && !enabled && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>empty until JARVIS_MEDIA_CATALOG is on</div>}
      {!!d?.page?.invalid_count && <p>Some catalog records are invalid and could not be listed.</p>}
      {enabled && Object.keys(byKind).length > 0 && (
        <Row><span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>latest page kinds</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            {Object.entries(byKind).map(([k, n]) => <Tag key={k}>{String(n)} {k}</Tag>)}
          </span>
        </Row>
      )}
      <label>Search media <input aria-label="Search media" maxLength={256} style={inpS} value={query} onChange={e => setQuery(e.target.value)} /></label>
      <label>Media kind <select aria-label="Media kind" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="">All kinds</option>{['image', 'thumbnail', 'video', 'audio', 'application'].map(value => <option key={value}>{value}</option>)}
      </select></label>
      {hasMore && !items.length && <p>No matches in the scanned range. Continue search to check older media.</p>}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        <button className="tool-btn" disabled={!available.length || available.length > 200} onClick={() => setSelected(available.map(galleryItemKey))}>Select loaded media</button>
        <button className="tool-btn" disabled={!selected.length} onClick={() => setSelected([])}>Clear selection</button>
        <button className="tool-btn" disabled={exporting || !selected.length} onClick={async () => {
          const ids = available.filter(it => selected.includes(galleryItemKey(it))).map(it => it.id);
          if (!ids.length || ids.length > 200) return;
          setExporting(true); setExportError('');
          try { await downloadMediaBundle(ids); }
          catch (e) { setExportError(String(e)); }
          finally { setExporting(false); }
        }}>Export selected media ({selected.length})</button>
      </div>
      <small>Select up to 200 files per export (128 MiB total). Searches scan bounded ranges; refresh to include newer media.</small>
      {exportError && <p role="alert">{exportError}</p>}
      {items.map(it => <div key={galleryItemKey(it)}>
        <Row><input type="checkbox" aria-label={`Select ${it.id}`} checked={selected.includes(galleryItemKey(it))}
          disabled={!it.available || (selected.length >= 200 && !selected.includes(galleryItemKey(it)))}
          onChange={e => setSelected(previous => e.target.checked ? [...previous, galleryItemKey(it)] : previous.filter(key => key !== galleryItemKey(it)))} />
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{it.kind}</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)' }}>{it.prompt || it.id}</span></Row>
        {it.available && it.mime ? <BinaryCard item={{ ...it, mime: it.mime, size: it.size ?? 0, agent: it.agent ?? '', pinned: !!it.pinned }} refresh={reload} /> : it.available === false && <small>File missing or unsupported for delivery.</small>}
        {it.artifact_id && <ImageOriginDetails artifact={it.artifact_id} />}
      </div>)}
      {hasMore && <button className="tool-btn" disabled={loading} onClick={more}>{items.length ? 'Load more' : 'Continue search'}</button>}
      {e && <button className="tool-btn" disabled={loading} onClick={hasMore ? more : reload}>Retry gallery</button>}
    </Card>
  );
}

/** What a device that is asked says of itself; the hub's own record stands where a driver cannot ask. */
const liveWords = (live) => {
  const at = Number(live.position_seconds);
  if (live.state === 'unreachable') return 'does not answer';
  return at > 0 && live.state !== 'finished' ? `${live.state} at ${Math.floor(at / 60)}:${String(Math.floor(at % 60)).padStart(2, '0')}` : live.state;
};

/* H29 — governed presentation across owner-curated media devices. This panel is
   deliberately metadata-only: it lists registry/session state but never embeds
   remote media in the HUD. */
export function MediaDirectorPanel() {
  const devicesApi = useApi('/api/media/devices');
  const sessionsApi = useApi('/api/media/session');
  const devices = arr(devicesApi.d, 'devices');
  const sessions = arr(sessionsApi.d, 'sessions');
  const loaded = !!(devicesApi.d && sessionsApi.d);
  const enabled = loaded && !!devicesApi.d.enabled && !!sessionsApi.d.enabled;
  const [contentType, setContentType] = useState('url');
  const [contentValue, setContentValue] = useState('');
  const [target, setTarget] = useState('');
  const [mode, setMode] = useState('play');
  const [privacy, setPrivacy] = useState('household');
  const [urgency, setUrgency] = useState('normal');
  const [duration, setDuration] = useState('');
  const [outcome, setOutcome] = useState(null);
  const [deviceId, setDeviceId] = useState('');
  const [deviceName, setDeviceName] = useState('');
  const [deviceKind, setDeviceKind] = useState('local');
  const [deviceRoom, setDeviceRoom] = useState('');
  const [deviceSupports, setDeviceSupports] = useState('play');
  const [adminMessage, setAdminMessage] = useState('');
  const contentLimit = contentType === 'query' ? 256 : 2048;
  const allMediaModes = ['play', 'show', 'announce'];
  const selectedDevice = devices.find((device) => device.id === target);
  const availableModes = selectedDevice
    ? (Array.isArray(selectedDevice.supports) ? selectedDevice.supports : []).filter((value) => allMediaModes.includes(value))
    : allMediaModes;
  const present = (ev) => {
    ev.preventDefault();
    if (!contentValue.trim() || !target || !availableModes.includes(mode)) return;
    const body = {
      content: { type: contentType, value: contentValue.trim() },
      target,
      mode,
      privacy,
      urgency,
      ...(duration ? { duration_seconds: Number(duration) } : {}),
    };
    setOutcome({ status: 'sending' });
    apiPost('/api/media/present', body)
      .then((result) => { setOutcome(result); sessionsApi.reload(); })
      .catch((err) => setOutcome({ status: 'failed', reason: err?.message || 'request_failed' }));
  };
  const restore = (deviceId) => {
    setOutcome({ status: 'sending' });
    apiPost('/api/media/restore/' + encodeURIComponent(deviceId))
      .then((result) => { setOutcome(result); sessionsApi.reload(); })
      .catch((err) => setOutcome({ status: 'failed', reason: err?.message || 'request_failed' }));
  };
  const registerDevice = (ev) => {
    ev.preventDefault();
    if (!deviceId.trim() || !deviceName.trim()) return;
    const supports = deviceSupports.split(',').map((value) => value.trim()).filter(Boolean).slice(0, 16);
    if (!supports.length) return;
    apiPost('/api/media/devices', {
      id: deviceId.trim(), name: deviceName.trim(), kind: deviceKind,
      room: deviceRoom.trim(), supports,
    }, { admin: true })
      .then(() => { setAdminMessage('device registered'); devicesApi.reload(); })
      .catch((err) => setAdminMessage(err?.message || 'device registration failed'));
  };
  const removeDevice = (id) => apiDelete('/api/media/devices/' + encodeURIComponent(id), { admin: true })
    .then(() => { setAdminMessage(`removed ${id}`); devicesApi.reload(); })
    .catch((err) => setAdminMessage(err?.message || 'device removal failed'));

  return (
    <Card
      title="MEDIA DIRECTOR"
      live={loaded ? (enabled ? 'live' : 'seed') : undefined}
      sub={loaded ? (enabled ? `${devices.length} devices · ${sessions.length} sessions` : 'disabled') : null}
      onReload={() => { devicesApi.reload(); sessionsApi.reload(); }}
    >
      <State
        e={devicesApi.e || sessionsApi.e}
        loading={devicesApi.loading || sessionsApi.loading}
        n={loaded && !enabled ? undefined : devices.length + sessions.length}
      />
      {loaded && !enabled && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
          off by default · set JARVIS_MEDIA_DIRECTOR=1 to enable governed presentation
        </div>
      )}
      {enabled && <>
        <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '4px 0' }}>DEVICES</div>
        {devices.map((device, i) => (
          <Row key={device.id || i}>
            <span style={{ ...noteS, color: 'var(--accent-light)' }}>{device.name || device.id}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
              {device.room && <Tag>{device.room}</Tag>}
              <Tag>{device.kind}</Tag>
            </span>
          </Row>
        ))}
        <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '10px 0 4px' }}>SESSIONS</div>
        {sessions.map((session, i) => (
          <Row key={session.device_id || i}>
            <span style={{ ...mono, color: 'var(--ink-2)' }}>{session.device_id}</span>
            <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
              {(session.live ? liveWords(session.live) : session.state) || 'unknown'} · {session.privacy === 'private' && !session.content?.value
                ? 'private content' : <>{session.content?.type || 'content'}:{String(session.content?.value || '').slice(0, 80)}</>}
            </span>
            <button className="tool-btn" aria-label={`restore ${session.device_id}`} onClick={() => restore(session.device_id)}>restore</button>
          </Row>
        ))}
        <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '10px 0 4px' }}>USER · PRESENT</div>
        <form onSubmit={present} style={{ display: 'grid', gap: 6 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '110px 1fr', gap: 6 }}>
            <select aria-label="content type" value={contentType} onChange={(ev) => { setContentType(ev.target.value); setContentValue(''); }} style={inpS}>
              {['url', 'local', 'catalog', 'query'].map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
            <input aria-label="content reference" value={contentValue} onChange={(ev) => setContentValue(ev.target.value)} maxLength={contentLimit} placeholder="URL, local path, catalog id, or query" style={inpS} />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 90px 110px', gap: 6 }}>
            <select aria-label="target device" value={target} onChange={(ev) => {
              const nextTarget = ev.target.value;
              const nextDevice = devices.find((device) => device.id === nextTarget);
              const nextModes = nextDevice && Array.isArray(nextDevice.supports)
                ? nextDevice.supports.filter((value) => allMediaModes.includes(value)) : allMediaModes;
              setTarget(nextTarget);
              if (!nextModes.includes(mode)) setMode(nextModes[0] || '');
            }} style={inpS}>
              <option value="">choose device</option>
              {devices.map((device) => <option key={device.id} value={device.id}>{device.name || device.id}</option>)}
            </select>
            <select aria-label="mode" value={mode} onChange={(ev) => setMode(ev.target.value)} style={inpS}>
              {availableModes.map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
            <select aria-label="privacy" value={privacy} onChange={(ev) => setPrivacy(ev.target.value)} style={inpS}>
              {['ambient', 'household', 'private'].map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '110px 1fr auto', gap: 6 }}>
            <select aria-label="urgency" value={urgency} onChange={(ev) => setUrgency(ev.target.value)} style={inpS}>
              {['low', 'normal', 'high'].map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
            <input aria-label="duration seconds" type="number" min="1" max="86400" step="1" value={duration} onChange={(ev) => setDuration(ev.target.value)} placeholder="duration (optional)" style={inpS} />
            <button className="tool-btn" type="submit" disabled={!contentValue.trim() || !target || !availableModes.includes(mode)}>present</button>
          </div>
        </form>
        <MediaOutcome value={outcome} />
        <section aria-label="media admin controls">
          <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '12px 0 4px' }}>ADMIN · DEVICE REGISTRY</div>
          {devices.map((device, i) => (
            <Row key={`admin:${device.id || i}`}>
              <span style={{ ...mono, color: 'var(--ink-2)' }}>{device.id}</span>
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{device.name}</span>
              <button className="tool-btn" aria-label={`remove ${device.id}`} onClick={() => removeDevice(device.id)}>remove</button>
            </Row>
          ))}
          <form onSubmit={registerDevice} style={{ display: 'grid', gap: 6 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.4fr 120px', gap: 6 }}>
              <input aria-label="admin device id" value={deviceId} onChange={(ev) => setDeviceId(ev.target.value)} maxLength={64} placeholder="device id" style={{ ...inpS, ...MONO }} />
              <input aria-label="admin device name" value={deviceName} onChange={(ev) => setDeviceName(ev.target.value)} maxLength={120} placeholder="display name" style={inpS} />
              <select aria-label="admin device kind" value={deviceKind} onChange={(ev) => setDeviceKind(ev.target.value)} style={inpS}>
                {['chromecast', 'spotify_connect', 'browser_tab', 'local', 'speaker', 'tv'].map((value) => <option key={value} value={value}>{value}</option>)}
              </select>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 6 }}>
              <input aria-label="admin device room" value={deviceRoom} onChange={(ev) => setDeviceRoom(ev.target.value)} maxLength={64} placeholder="room (optional)" style={inpS} />
              <input aria-label="admin device supports" value={deviceSupports} onChange={(ev) => setDeviceSupports(ev.target.value)} maxLength={128} placeholder="play,show,announce" style={inpS} />
              <button className="tool-btn" type="submit" disabled={!deviceId.trim() || !deviceName.trim()}>register device</button>
            </div>
          </form>
          {adminMessage && <div role="status" style={{ ...noteS, color: 'var(--ink-2)', marginTop: 6 }}>{adminMessage}</div>}
        </section>
        <MediaScreens />
      </>}
    </Card>
  );
}

/* H33.6 — owner transparency over the real ambient runtime. The endpoint is a
   deliberately redacted projection: no predicates, subjects, event ids, raw
   attributes, recipients, or delivery ids are rendered here. */
export function AmbientWatchPanel() {
  const ambient = useApi('/api/ambient/monitors');
  const data = ambient.d || {};
  const loaded = !!ambient.d;
  const enabled = loaded && !!data.enabled;
  const live = enabled && data.status === 'live';
  const monitors = arr(data, 'monitors').slice(0, 200);
  const sources = arr(data, 'sources').slice(0, 3);
  const attention = data.attention || {};
  const rungCounts = data.rung_counts || {};
  const last = data.last_decision || null;

  return (
    <Card
      title="AMBIENT WATCH"
      live={asLive(loaded, live)}
      sub={loaded ? `${data.status || 'unknown'} · ${monitors.length} monitors` : null}
      onReload={ambient.reload}
    >
      <State e={ambient.e} loading={ambient.loading} n={loaded && !enabled ? undefined : monitors.length} />
      {loaded && !enabled && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: data.status === 'degraded' ? 'var(--amber)' : 'var(--ink-2)', marginTop: 6 }}>
          {data.status === 'degraded' ? 'Ambient runtime degraded' : 'Ambient intelligence is off'} · {data.reason || 'owner opt-in required'}
        </div>
      )}
      {enabled && <>
        <div style={{ ...LABEL, textTransform: 'none', color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '4px 0 8px' }}>
          REDACTED TRANSPARENCY · subjects and event content stay private
        </div>
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>GLOBAL ATTENTION</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
            <Tag c={attention.status === 'ready' ? 'var(--green)' : 'var(--amber)'}>{attention.status || 'degraded'}</Tag>
            <Tag>{Number(attention.remaining || 0)} / {Number(attention.limit || 0)} left</Tag>
          </span>
        </Row>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, margin: '8px 0' }}>
          {['ignore', 'remember', 'monitor', 'act_silently', 'ask', 'interrupt'].map((rung) => (
            <Tag key={rung}>{rung} · {Number(rungCounts[rung] || 0)}</Tag>
          ))}
        </div>
        {sources.map((source) => (
          <Row key={source.source}>
            <span style={{ ...mono, color: 'var(--ink-2)' }}>{source.source}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
              <Tag c={source.status === 'live' ? 'var(--green)' : 'var(--amber)'}>{source.status || 'waiting'}</Tag>
              {Number(source.queued || 0) > 0 && <Tag>{source.queued} queued</Tag>}
            </span>
          </Row>
        ))}
        {monitors.map((monitor) => {
          const decision = monitor.last_decision || null;
          return (
            <Row key={monitor.monitor_id}>
              <div style={{ minWidth: 0 }}>
                <div style={{ ...mono, color: 'var(--accent-light)' }}>{monitor.monitor_id}</div>
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 3 }}>
                  {monitor.source} · {monitor.schema} · v{monitor.version} · {monitor.state || 'waiting'}
                </div>
                {decision && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
                  last · {decision.transition} → {decision.rung} · {String(decision.policy_reason || '').split('_').join(' ')}
                </div>}
              </div>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
                <Tag>{monitor.alert_rung}</Tag>
                {!monitor.enabled && <Tag c="var(--amber)">paused</Tag>}
              </span>
            </Row>
          );
        })}
        {!monitors.length && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>No owner-defined monitors yet.</div>}
        {last && <div style={{ ...mono, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', marginTop: 8 }}>
          LAST DECISION · {last.monitor_id} · {last.rung} · {last.attention_mode}
        </div>}
      </>}
    </Card>
  );
}

/* The phrase the acquisition ledger purge takes, typed (H168), and sent to the hub. */
const PURGE_PHRASE = 'PURGE ACQUISITION DETAIL';
/* H32.6 — owner-visible acquisition lifecycle and hash-only audit projection.
   Raw goals, research extracts, package paths, and receipt bodies never reach the HUD. */
export function AcquisitionPanel() {
  let hasAdmin = false;
  try { hasAdmin = !!localStorage.getItem('hud.admin_token') || ownerSignedIn(); } catch { /* unavailable */ }
  const status = useApi('/api/acquisition/status');
  const audit = useApi('/api/acquisition/events?limit=100');
  // The drive control below needs a real request_id, and this list is the ONLY place
  // the product ever hands one out — the ledger exposes hashes, the status snapshot
  // per-state counts. So it is read unconditionally (with the admin header when a token
  // is stored): admin routes are localhost-exempt, and gating the read on a locally
  // stored token hid the whole control on the default posture where it works. On a
  // token-configured install without the token the read simply degrades to a visible
  // "offline · GET … -> 401", like every sibling admin panel.
  const requests = useApi('/api/acquisition/requests', true, true);
  const data = status.d || {};
  const loaded = !!status.d;
  const enabled = loaded && !!data.enabled;
  const packages = arr(data, 'packages').slice(0, 256);
  const events = arr(audit.d, 'events').slice(0, 100);
  const states = data.states || {};
  const reuse = data.reuse || {};
  const reuseRate = Math.round(Math.max(0, Math.min(1, Number(reuse.reuse_rate) || 0)) * 100);
  const [outcome, setOutcome] = useState('');
  const [entrypoint, setEntrypoint] = useState('run');
  const [cases, setCases] = useState('[{"input": {}, "expected": null}]');
  const gaps = arr(requests.d, 'requests').slice(0, 50);
  const [drives, setDrives] = useState(0);     // the proposals below are read again after a drive

  const reload = () => { status.reload(); audit.reload(); };
  const lifecycle = (name, action) => {
    setOutcome('sending…');
    apiPost(`/api/acquisition/${encodeURIComponent(name)}/${action}`, {}, { admin: true })
      .then((result: any) => {
        setOutcome(`${result.status || action} · ${result.name || name}`);
        reload();
      })
      .catch((error) => setOutcome(`refused · ${error?.body?.needs?.[0] || error?.message || `${action}_failed`}`));
  };
  const exportLedger = () => {
    setOutcome('exporting…');
    apiGet('/api/acquisition/ledger/export', { admin: true })
      .then((result: any) => setOutcome(`export ready · ${Number(result.summary?.count || 0)} summarized events`))
      .catch((error) => setOutcome(`refused · ${error?.message || 'export_failed'}`));
  };
  // H168: the tier-3 typed confirmation guards it; the hub checks the phrase again.
  const purgeLedger = () => {
    apiPost('/api/acquisition/ledger/purge', { confirm: PURGE_PHRASE }, { admin: true })
      .then((result: any) => {
        setOutcome(`purged · ${Number(result.purged || 0)} detailed events`);
        reload();
      })
      .catch((error) => setOutcome(`refused · ${error?.message || 'purge_failed'}`));
  };
  // The goal stays system-owned (it comes from the captured request); only the
  // entrypoint and the contract cases are caller-supplied, exactly as the route
  // accepts them. Every missing precondition comes back as an explicit 409.
  const drive = (requestId) => {
    let parsed;
    try { parsed = JSON.parse(cases); } catch { setOutcome('refused · cases must be valid JSON'); return; }
    if (!Array.isArray(parsed) || parsed.length < 1 || parsed.length > 16) {
      setOutcome('refused · 1–16 contract cases required');
      return;
    }
    setOutcome('driving…');
    apiPost(`/api/acquisition/${encodeURIComponent(requestId)}/drive`, { entrypoint, cases: parsed }, { admin: true })
      .then((result: any) => {
        setOutcome(`${result.status || 'driven'} · ${result.name || result.reason || requestId.slice(0, 8)}`);
        setDrives((n) => n + 1);
        reload();
        requests.reload();
      })
      // The route answers with its OWN reason (reuse_available, acquisition_disabled,
      // promotion_unavailable, local_llm_required, searxng_backend_required,
      // synthesis_failed, …). Print that verbatim — naming one fixed precondition list
      // for every refusal told the operator a cause the server never gave.
      .catch((error) => {
        const body = error?.body || {};
        const reason = body.reason || error?.message || 'drive_failed';
        const needs = arr(body._degraded?.needs);
        setOutcome(`refused · ${error?.status ? `${error.status} · ` : ''}${reason}${needs.length ? ` · needs ${needs.join(', ')}` : ''}`);
      });
  };

  return (
    <Card
      title="CAPABILITY ACQUISITION"
      live={asLive(loaded, enabled && data.status === 'ready')}
      sub={loaded ? `${data.status || 'unknown'} · reuse ${reuseRate}%` : null}
      onReload={reload}
    >
      <State e={status.e || audit.e} loading={status.loading || audit.loading} n={loaded && !enabled ? undefined : packages.length + events.length} />
      {loaded && !enabled && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
          Capability Acquisition is off · {data.reason || 'owner enablement is required'}
        </div>
      )}
      {enabled && <>
        {data.status !== 'ready' && (
          <div role="alert" style={{ ...noteS, color: 'var(--amber)', marginBottom: 7 }}>
            {data.status} · {data.reason || 'acquisition is not ready'}
          </div>
        )}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginBottom: 8 }}>
          {Object.entries(states).map(([name, count]) => <Tag key={name}>{name} · {Number(count)}</Tag>)}
          <Tag>reused · {Number(reuse.reused || 0)}</Tag>
          <Tag>generated · {Number(reuse.generated || 0)}</Tag>
          <Tag c={data.audit?.chain_valid ? 'var(--green)' : 'var(--red)'}>
            {data.audit?.chain_valid ? 'chain verified' : 'chain degraded'}
          </Tag>
        </div>
        <AcquisitionProposals key={drives} onChanged={() => { reload(); requests.reload(); }} />
        <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '4px 0' }}>SIGNED · SANDBOX-ONLY PACKAGES</div>
        {packages.map((item) => (
          <Row key={item.name}>
            <span style={{ ...mono, color: 'var(--accent-light)' }}>{item.name}</span>
            <span style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginLeft: 'auto', alignItems: 'center' }}>
              <Tag>{item.version}</Tag><Tag>{item.status}</Tag><Tag>{Math.round(Number(item.confidence || 0) * 100)}% evidence</Tag>
              {hasAdmin && <>
                <button className="tool-btn" type="button" onClick={() => lifecycle(item.name, 'revoke')} aria-label={`Revoke ${item.name}`}>revoke</button>
                <button className="tool-btn" type="button" onClick={() => lifecycle(item.name, 'rollback')} aria-label={`Rollback ${item.name}`}>rollback</button>
              </>}
            </span>
          </Row>
        ))}
        <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '10px 0 4px' }}>HASH-ONLY AUDIT · LATEST</div>
        {events.map((item) => (
          <Row key={`${item.sequence}:${item.event_hash || item.event_type}`}>
            <span style={{ ...mono, color: 'var(--ink-2)' }}>#{Number(item.sequence || 0)} · {item.event_type}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}><Tag>{item.status || 'recorded'}</Tag><Tag>{item.actor || 'system'}</Tag></span>
          </Row>
        ))}
        <section aria-label="admin acquisition lifecycle" style={{ marginTop: 10 }}>
          <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
            <button className="tool-btn" type="button" onClick={exportLedger} aria-label="Export ledger · export acquisition ledger">export ledger</button>
          </div>
          <div style={{ ...LABEL, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', margin: '10px 0 4px' }}>OPEN CAPABILITY GAPS</div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr', gap: 6, marginBottom: 6 }}>
            <input
              aria-label="acquisition drive entrypoint"
              value={entrypoint}
              onChange={(event) => setEntrypoint(event.target.value)}
              maxLength={64}
              placeholder="entrypoint"
              style={{ ...inpS, ...MONO }}
            />
            <textarea
              aria-label="acquisition drive contract cases"
              value={cases}
              onChange={(event) => setCases(event.target.value)}
              style={{ ...codeS, minHeight: 50 }}
            />
          </div>
          {requests.e
            ? <div role="alert" style={{ ...noteS, color: 'var(--red)', fontSize: 'var(--n-fs-meta)' }}>offline · {requests.e}</div>
            : gaps.length === 0
            ? <div style={{ ...noteS, color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)' }}>no open capability gaps</div>
            : gaps.map((item) => (
              <Row key={item.request_id}>
                <span style={{ ...mono, color: 'var(--accent-light)' }}>{String(item.request_id || '').slice(0, 8)}</span>
                <span style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginLeft: 'auto', alignItems: 'center' }}>
                  <Tag>{item.status}</Tag><Tag>{item.agent_id}</Tag><Tag>{item.reason}</Tag><Tag>×{Number(item.occurrences || 1)}</Tag>
                  <button
                    className="tool-btn"
                    type="button"
                    aria-label={`Drive ${item.request_id}`}
                    onClick={() => drive(item.request_id)}
                  >drive</button>
                </span>
              </Row>
            ))}
          <div style={{ marginTop: 10 }}>
            <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label="purge detail" ariaLabel="Purge acquisition detail"
              phrase={PURGE_PHRASE} armedLabel="purge detail" onConfirm={purgeLedger} />
          </div>
        </section>
        {outcome && <div role="status" style={{ ...noteS, color: opensWith(outcome, 'refused') ? 'var(--red)' : 'var(--amber)', marginTop: 7 }}>{outcome}</div>}
      </>}
    </Card>
  );
}

/* 0.37 — the ingestion-provenance read surface (GET /api/ingestion/provenance, admin).
   Renders recent provenance records + by-source stats. Honesty contract: when
   JARVIS_PROVENANCE is off the endpoint reports enabled:false and the panel says so
   (records carry conversation ids, so nothing is recorded by default). What the last import
   read, how much of it is the owner's and any warning show with the ledger on or off. */
export function ProvenancePanel() {
  const { d, e, loading, reload } = useApi('/api/ingestion/provenance', true, true);
  const enabled = !!(d && d.enabled);
  const records = arr(d && d.records);
  const bySource = (d && d.stats && d.stats.by_source) || {};
  const last = d && d.last_import;
  const warnings = arr(last && last.warnings);
  return (
    <Card title="PROVENANCE" live={d ? (enabled ? 'live' : 'seed') : undefined} sub={d ? (enabled ? `${(d.stats && d.stats.total) || 0} recs · ${(d.stats && d.stats.runs) || 0} runs` : 'disabled') : null} onReload={reload}>
      <State e={e} loading={loading} n={records.length} />
      {d && !enabled && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>empty until JARVIS_PROVENANCE is on</div>}
      {last && <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>last import</span>
        <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{last.total_messages || 0} messages · {last.my_messages || 0} yours</span>
      </Row>}
      {warnings.map((w) => <div key={w} role="status" style={{ ...noteS, color: 'var(--amber)', marginTop: 6 }}>{w}</div>)}
      {warnings.length > 0 && arr(last.senders).length > 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        senders read: {arr(last.senders).map((s) => `${s.name} (${s.messages})`).join(' · ')}</div>}
      {enabled && Object.keys(bySource).length > 0 && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>sources</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            {Object.entries(bySource).map(([s, n]) => <Tag key={s}>{String(n)} {s}</Tag>)}
          </span>
        </Row>
      )}
      {records.slice(0, 8).map((r, i) => (
        <Row key={r.id || i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{r.source}</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{r.phase} · {(r.content_hash || '').slice(0, 8)}</span>
        </Row>
      ))}
    </Card>
  );
}

/* 0.44 — the per-channel OUTBOUND send rate-limiter status (GET /api/channels/send-rate-limit,
   admin). Renders configured caps + current in-window usage. Honesty contract: when no cap is
   set (the default) the endpoint reports enabled:false and the panel says so (sends are
   unlimited and nothing is recorded until an operator opts in). Sibling of the egress monitor. */
export function CommsRatePanel() {
  const { d, e, loading, reload } = useApi('/api/channels/send-rate-limit', true, true);
  const enabled = !!(d && d.enabled);
  const channels = arr(d && d.channels);
  return (
    <Card title="SEND RATE LIMITS" live={d ? (enabled ? 'live' : 'seed') : undefined} sub={d ? (enabled ? `cap ${(d && d.global_cap) || 0}/${(d && d.window_seconds) || 60}s` : 'unlimited') : null} onReload={reload}>
      <State e={e} loading={loading} n={channels.length} />
      {d && !enabled && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>unlimited until JARVIS_CHANNEL_SEND_RATE(S) is set</div>}
      {channels.slice(0, 10).map((c, i) => (
        <Row key={c.channel || i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{c.channel}</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{c.used}/{c.cap > 0 ? c.cap : '∞'}</span>
        </Row>
      ))}
    </Card>
  );
}

/* 0.44 — draft-before-send UI for governed social writes. This is deliberately
   a queue/preview surface over /api/integrations/social; actual per-channel inbox
   reply transport remains a separate plugin/channel bridge. */
export function SafeCommsDraftPanel() {
  const { d, e, loading, reload } = useApi('/api/integrations/social');
  const targets = arr(d, 'targets');
  const [choice, setChoice] = useState('');
  const [text, setText] = useState('');
  const [dest, setDest] = useState('');
  const [agent, setAgent] = useState('pepper');
  const [out, setOut] = useState(null);
  const selectedKey = choice || (targets[0] ? `${targets[0].platform}:${targets[0].action}` : '');
  const selected = targets.find((t) => `${t.platform}:${t.action}` === selectedKey) || targets[0];
  const queue = () => {
    if (!selected || !text.trim()) return;
    const fields: Record<string, any> = { text: text.trim() };
    if (selected.required?.includes?.('reply_to')) fields.reply_to = dest.trim();
    if (selected.required?.includes?.('recipient')) fields.recipient = dest.trim();
    apiPost('/api/integrations/social', {
      platform: selected.platform,
      action: selected.action,
      fields,
      agent: agent.trim() || 'pepper',
      source: 'hud.safe_comms_draft',
    }).then((r: any) => {
      setOut(r);
      if (r && r.ok !== false) { setText(''); setDest(''); }
      reload();
    }).catch((err) => setOut({ ok: false, reason: err?.message || 'request failed' }));
  };
  const note = out
    ? out.ok === false
      ? `held: ${out.reason || 'validation failed'}`
      : out.task_id
        ? `queued for approval · ${out.task_id}`
        : (out.status || 'preview ready')
    : null;
  return (
    <Card title="SAFE COMMS DRAFTS" live={asLive(d)} sub={d ? `${targets.length} actions` : null} onReload={reload}>
      <State e={e} loading={loading} n={targets.length} />
      {targets.slice(0, 6).map((t, i) => (
        <Row key={t.kind || i}>
          <span style={{ ...noteS, color: 'var(--accent-light)' }}>{t.label || `${t.platform}.${t.action}`}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            <Tag>{t.kind || `${t.platform}.${t.action}`}</Tag>
            {t.credential && <Tag c="var(--ink-2)">{t.credential}</Tag>}
          </span>
        </Row>
      ))}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(120px,1fr) minmax(100px,1fr) minmax(70px,.6fr)', gap: 6, marginTop: 8 }}>
        <select aria-label="social action" value={selectedKey} onChange={(ev) => setChoice(ev.target.value)} style={inpS}>
          {targets.map((t) => <option key={t.kind || `${t.platform}:${t.action}`} value={`${t.platform}:${t.action}`}>{t.label || `${t.platform}.${t.action}`}</option>)}
        </select>
        <input value={dest} onChange={(ev) => setDest(ev.target.value)} placeholder="reply_to / recipient" style={inpS} />
        <input value={agent} onChange={(ev) => setAgent(ev.target.value)} placeholder="agent" style={inpS} />
      </div>
      <textarea value={text} onChange={(ev) => setText(ev.target.value)} placeholder="draft text" style={{ ...taS, marginTop: 6, minHeight: 58 }} />
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6 }}>
        <button className="tool-btn" disabled={!selected || !text.trim()} onClick={queue}>queue draft</button>
        <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>approval queue · no direct send</span>
      </div>
      {note && <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: out?.ok === false ? 'var(--amber)' : 'var(--green)', marginTop: 6 }}>{note}</div>}
    </Card>
  );
}

/* H23.2 — recorded model fingerprints (GET /api/models/info, admin): the {id, version,
   quant, sha256} of each model build seen, so a run is reproducible to the exact model.
   Honesty contract: when JARVIS_MODEL_INFO is off the endpoint reports enabled:false and
   the panel says so (nothing is recorded by default). */
export function ModelInfoPanel() {
  const { d, e, loading, reload } = useApi('/api/models/info', true, true);
  const roles = useApi('/api/llm/roles');
  const enabled = !!(d && d.enabled);
  const models = arr(d && d.models);
  return (<>
    <Card title="MODEL FINGERPRINTS" live={asLive(d, enabled)} sub={d ? (enabled ? `${(d.stats && d.stats.total) || 0} models` : 'disabled') : null} onReload={reload}>
      <State e={e} loading={loading} n={models.length} />
      {d && !enabled && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>empty until JARVIS_MODEL_INFO is on</div>}
      {models.slice(0, 10).map((m, i) => (
        <Row key={m.id || i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{m.id}</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{[m.quant, (m.sha256 || '').slice(0, 8)].filter(Boolean).join(' · ')}</span>
        </Row>
      ))}
    </Card>
    <Card title="MODEL ROLES" live={asLive(roles.d)} sub="Configuration only" onReload={roles.reload}>
      <State e={roles.e} loading={roles.loading} n={arr(roles.d, 'roles').length} />
      {roles.d && <p>Connectivity has not been checked.</p>}
      {arr(roles.d, 'roles').map(role => <div key={role.role} style={{ marginBottom: 8 }}>
        <Row>
          <span style={mono}>{role.role}</span>
          <span>{role.configured
            ? `${role.provider || 'router'} · ${role.model || 'router selected'} · ${role.local === true ? 'local' : role.local === false ? 'remote' : 'locality unknown'}`
            : `Not configured: ${role.reason || 'unset'}`}</span>
        </Row>
        {role.note && <div>{role.note}</div>}
        {role.error && <div>{role.detail || role.reason}</div>}
      </div>)}
    </Card>
  </>
  );
}

/* T-0.53 — the design-system manifest (GET /api/design-manifest, open like the
   sibling meters): tokens + component-class inventory parsed live from the
   stylesheets in frontend/src, so drift is visible instead of only inspectable by
   reading them. The look an install starts with is shown in full: every token with
   its dark and light value, and the kit's classes. */
export function DesignManifestPanel() {
  const { d, e, loading, reload } = useApi('/api/design-manifest');
  const ok = !!(d && !d.error);
  const counts = (ok && d.counts) || {};
  const tokens = (ok && d.tokens) || {};
  const variants = Object.keys(tokens.variants || {});
  const look = (ok && d.default_look) || '';
  const schemes = ['dark', 'light'].map((scheme) => (tokens.variants || {})[`data-look=${look} data-scheme=${scheme}`]);
  const [dark, light] = schemes.map((own) => ({ ...tokens.base, ...own }));
  const kits = Object.entries<string[]>((ok && d.component_sources) || {}).filter(([sheet]) => sheet.endsWith('kit.css'));
  return (
    <Card title="DESIGN MANIFEST" live={asLive(d, ok)} sub={ok ? `${counts.base_tokens || 0} tokens · ${counts.components || 0} components` : null} onReload={reload}>
      <State e={e || (d && d.error) || null} loading={loading} n={ok ? 1 : 0} />
      {ok && (
        <>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>source</span>
            <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{d.source}</span>
          </Row>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>variants</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
              {variants.length ? variants.map((v) => <Tag key={v}>{v}</Tag>) : <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>none</span>}
            </span>
          </Row>
          {schemes.every(Boolean) && (
            <details>
              <summary>{`${look} (default look): ${Object.keys(dark).length} tokens, dark and light`}</summary>
              <div role="region" aria-label="Default look tokens" tabIndex={0} style={{ maxHeight: 360, overflow: 'auto', marginTop: 6 }}>
                <table style={{ width: '100%', fontSize: 'var(--n-fs-meta)', textAlign: 'left', overflowWrap: 'anywhere' }}>
                  <thead><tr><th scope="col">token</th><th scope="col">dark</th><th scope="col">light</th></tr></thead>
                  <tbody>
                    {Object.keys(dark).sort().map((name) => (
                      <tr key={name}><th scope="row" style={{ ...mono, fontWeight: 'inherit' }}>{name}</th><td>{dark[name]}</td><td>{light[name]}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
          {kits.map(([sheet, classes]) => (
            <details key={sheet}>
              <summary>{`${sheet}: component classes (${classes.length})`}</summary>
              <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginTop: 6 }}>{classes.map((c) => <Tag key={c}>{`.${c}`}</Tag>)}</div>
            </details>
          ))}
        </>
      )}
    </Card>
  );
}

/* T-0.50 — publish readiness for a finished asset (POST /api/creative/publish/*,
   user-guarded). This surface NEVER publishes: it shows the automatic checks and
   the manual confirmations an owner must tick, and the release payload stays
   withheld until all of them pass. There is no uploader behind it; the owner
   publishes the file by hand — the panel says so. */
const NO_FILE = { artifact_id: '', filename: '', media_type: '', bytes: '', duration_seconds: '' };
const NO_TICKS = { disclosure: false, rights: false, preview: false };
const FILE_FIELDS = [
  ['artifact_id', 'artifact id', 'how you find this file again'],
  ['filename', 'file name', 'finished-cut.mp4'],
  ['media_type', 'media type', 'video/mp4 or image/png'],
  ['bytes', 'size in bytes', ''],
  ['duration_seconds', 'length in seconds', 'blank for an image'],
];
/* Blank is missing (null). What is not a plain number goes out as typed, so the server names
   what is wrong with it; read as null here it would be reported as missing. */
const numberOrTyped = (text) => {
  const t = text.trim();
  if (!t) return null;
  const n = Number(t);
  return /^\d+(\.\d+)?$/.test(t) && Number.isFinite(n) ? n : t;
};
export function PublishReadinessPanel() {
  const [platform, setPlatform] = useState('youtube');
  const [meta, setMeta] = useState('{\n  "title": "",\n  "description": "",\n  "thumbnail": ""\n}');
  const [file, setFile] = useState(NO_FILE);
  const [fileNote, setFileNote] = useState('');
  const [confirm, setConfirm] = useState(NO_TICKS);
  const [out, setOut] = useState(null);
  const asked = useRef(0);   // the request whose answer still describes what is on screen
  const picked = useRef(0);  // the chosen file whose length is still wanted
  // An answer belongs to the details it was asked about: any change drops it, also one in flight.
  const changed = () => { asked.current += 1; setOut(null); };
  const run = (path) => {
    changed();
    let parsed = null;
    try { parsed = JSON.parse(meta); } catch { setOut({ error: 'metadata is not valid JSON' }); return; }
    const mine = asked.current;
    const asset = { ...file, bytes: numberOrTyped(file.bytes), duration_seconds: numberOrTyped(file.duration_seconds) };
    act(path, { platform, meta: parsed, asset, confirmations: confirm },
      (answer) => { if (asked.current === mine) setOut(answer); },
      (err) => { if (asked.current === mine) setOut({ error: notDone('not checked', err, { read: true }) }); });
  };
  const toggle = (k) => { changed(); setConfirm((c) => ({ ...c, [k]: !c[k] })); };
  const edit = (k, value) => { changed(); setFile((f) => ({ ...f, [k]: value })); };
  /* Reads the details off a local file. Nothing is uploaded. Another file starts clean: the id
     and the confirmations given for the previous one do not carry over to it. */
  const choose = (chosen) => {
    if (!chosen) return;
    changed();
    const mine = ++picked.current;
    setFile({ ...NO_FILE, filename: chosen.name, media_type: chosen.type, bytes: String(chosen.size) });
    setConfirm(NO_TICKS);
    if (!chosen.type.startsWith('video/')) { setFileNote('read on this device, not uploaded'); return; }
    setFileNote('reading its length…');
    const url = URL.createObjectURL(chosen);
    const video = document.createElement('video');
    const settle = () => {
      URL.revokeObjectURL(url);
      if (picked.current !== mine) return;
      const known = Number.isFinite(video.duration);
      setFileNote(known ? 'read on this device, not uploaded' : 'this browser could not read its length, type it below');
      if (!known) return;
      changed();
      setFile((f) => ({ ...f, duration_seconds: f.duration_seconds || String(video.duration) }));
    };
    video.preload = 'metadata';
    video.addEventListener('loadedmetadata', settle, { once: true });
    video.addEventListener('error', settle, { once: true });
    video.src = url;
  };
  const checks = arr(out, 'checklist');
  const small = { ...noteS, fontSize: 'var(--n-fs-meta)' };
  return (
    <Card title="PUBLISH READINESS" live={'live'}>
      <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
        {['youtube', 'instagram', 'readme'].map((p) => (
          <button key={p} className={'tool-btn' + (platform === p ? ' on' : '')} aria-pressed={platform === p} onClick={() => { changed(); setPlatform(p); }}>{p}</button>
        ))}
      </div>
      <input type="file" aria-label="finished file" accept="video/*,image/*" onChange={(ev) => choose(ev.target.files && ev.target.files[0])} style={{ ...inpS, width: '100%' }} />
      <div role="status" style={{ ...small, color: 'var(--ink-2)', marginTop: 4 }}>{fileNote || 'pick the finished file to fill these in, or type them'}</div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 6, margin: '6px 0' }}>
        {FILE_FIELDS.map(([k, label, hint]) => (
          <label key={k} style={{ ...small, display: 'grid', gap: 2 }}>{label}
            <input value={file[k]} placeholder={hint} onChange={(ev) => edit(k, ev.target.value)} style={{ ...inpS, width: '100%', minWidth: 0 }} />
          </label>
        ))}
      </div>
      <textarea value={meta} onChange={(ev) => { changed(); setMeta(ev.target.value); }} placeholder="metadata JSON" style={{ ...codeS, minHeight: 70 }} />
      <div style={{ display: 'flex', gap: 8, marginTop: 6, flexWrap: 'wrap' }}>
        {['disclosure', 'rights', 'preview'].map((k) => (
          <label key={k} style={{ ...small, display: 'flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={confirm[k]} onChange={() => toggle(k)} />{inWords(k)}
          </label>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" onClick={() => run('/api/creative/publish/checklist')}>check</button>
        <button className="tool-btn" onClick={() => run('/api/creative/publish/package')}>package</button>
      </div>
      {out && out.error && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{out.error}</div>}
      {checks.map((c, i) => (
        <Row key={i}>
          <span style={mono}>{c.id}</span>
          {c.status === 'manual' && c.detail && <span style={{ ...small, color: 'var(--ink-2)' }}>{c.detail}</span>}
          <span style={{ marginLeft: 'auto', color: c.ok ? 'var(--green)' : 'var(--amber)' }}>{c.ok ? 'ok' : 'pending'}</span>
        </Row>
      ))}
      {out && arr(out, 'violations').length > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{arr(out, 'violations').join(' · ')}</div>
      )}
      {out && arr(out, 'warnings').length > 0 && (
        <div style={{ ...small, color: 'var(--ink-2)', marginTop: 6 }}>{arr(out, 'warnings').join(' · ')}</div>
      )}
      {out && out.ready_for_approval != null && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6, color: out.ready_for_approval ? 'var(--green)' : 'var(--ink-2)' }}>
          {out.ready_for_approval
            ? 'ready to REQUEST approval — still not published'
            : 'not ready · release payload withheld'}
        </div>
      )}
      {out && out.ready_for_approval && (
        <Json v={{ package_id: out.package_id, asset: out.asset, metadata: out.metadata, release_payload: out.release_payload }} />
      )}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>nothing has been published · this panel never uploads, you publish the file by hand</div>
    </Card>
  );
}

/* T-0.58 — the typed Pack Manager inventory (GET /api/packs, user-guarded).
   Unifies skill packs (marketplace) and knowledge packs (manifested drop
   folders) under one view, and shows unsupported types honestly rather than
   hiding them — `model` reads as unsupported with its reason, not as absent. */
export function PacksPanel() {
  const { d, e, loading, reload } = useApi('/api/packs');
  const packs = arr(d, 'packs');
  const types = arr(d, 'types');
  const counts = (d && d.counts) || {};
  const unmanifested = arr(d, 'unmanifested');
  const [check, setCheck] = useState(null);
  const verify = (key) => {
    setCheck({ key, loading: true });
    apiGet('/api/packs/' + encodeURIComponent(key) + '/verify')
      .then((r: any) => setCheck({ key, loading: false, ok: !!(r && r.ok), reason: r && r.reason, v: (r && r.verify) || {} }))
      .catch(() => setCheck({ key, loading: false, ok: false, reason: 'request failed' }));
  };
  return (
    <Card title="PACKS" live={asLive(d, d && d.available)} sub={d ? `${counts.total || 0} packs` : null} onReload={reload}>
      <State e={e} loading={loading} n={packs.length} />
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>types</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          {types.map((t) => (
            <Tag key={t.type} c={t.supported ? 'var(--accent-light)' : undefined}>
              {t.type}{t.supported ? '' : ' · n/a'}
            </Tag>
          ))}
        </span>
      </Row>
      {types.filter((t) => !t.supported && t.reason).map((t) => (
        <div key={t.type} style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{t.type}: {t.reason}</div>
      ))}
      {packs.slice(0, 12).map((p, i) => (
        <Row key={i}>
          <Tag>{p.pack_type}</Tag>
          <span style={{ color: 'var(--accent-light)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p.name}</span>
          {p.version && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>v{p.version}</span>}
          {p.pack_type === 'knowledge' && <button className="tool-btn" onClick={() => verify(p.key)}>verify</button>}
        </Row>
      ))}
      {check && (
        <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6, color: check.loading ? 'var(--ink-2)' : check.ok ? 'var(--green)' : 'var(--amber)' }}>
          {check.loading ? `verifying ${check.key}…`
            : check.ok ? `${check.key}: intact (${check.v.checked} file(s) checked)`
            : `${check.key}: ${check.reason || 'discrepancies'} — ${[
                (check.v?.missing || []).length + ' missing',
                (check.v?.modified || []).length + ' modified',
                (check.v?.unexpected || []).length + ' unexpected',
              ].join(' · ')}`}
        </div>
      )}
      {unmanifested.length > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
          {unmanifested.length} configured folder(s) without a manifest — drop-folders, not packs
        </div>
      )}
    </Card>
  );
}

/* 0.39 — the curated market watchlist (GET/POST/DELETE /api/market/watchlist/saved,
   user-guarded). The owner curates a small {symbol, low, high, note} list once;
   routers/market.py's alert/brief evaluators run against it. Read/write, but pure
   storage — no quotes are fetched and no trade is ever proposed here (acting on a
   signal stays a kernel-gated, approval-held action). */
export function WatchlistPanel() {
  const { d, e, loading, reload } = useApi('/api/market/watchlist/saved');
  const watches = arr(d, 'watches');
  const stats = (d && d.stats) || {};
  const [symbol, setSymbol] = useState('');
  const [low, setLow] = useState('');
  const [high, setHigh] = useState('');
  const [note, setNote] = useState('');
  const add = () => {
    if (!symbol.trim()) return;
    const body = {
      symbol: symbol.trim(),
      low: low.trim() === '' ? null : Number(low),
      high: high.trim() === '' ? null : Number(high),
      note: note.trim(),
    };
    act('/api/market/watchlist/saved', body, () => { setSymbol(''); setLow(''); setHigh(''); setNote(''); reload(); });
  };
  const del = (sym) => apiDelete('/api/market/watchlist/saved/' + encodeURIComponent(sym)).then(reload).catch(() => {});
  return (
    <Card title="MARKET WATCHLIST" live={d ? 'live' : undefined} sub={d ? `${stats.total || 0} watched` : null} onReload={reload}>
      <State e={e} loading={loading} n={watches.length} />
      {watches.length > 0 && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>bands</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            <Tag>{stats.with_low || 0} low</Tag>
            <Tag>{stats.with_high || 0} high</Tag>
          </span>
        </Row>
      )}
      {watches.slice(0, 12).map((w, i) => (
        <Row key={w.symbol || i}>
          <span style={{ ...mono, color: 'var(--accent-light)' }}>{w.symbol}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {(w.low != null || w.high != null) && <Tag>{w.low ?? '−∞'}–{w.high ?? '+∞'}</Tag>}
            {w.note && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{String(w.note).slice(0, 24)}</span>}
            <button className="tool-btn" title="remove" onClick={() => del(w.symbol)}>✕</button>
          </span>
        </Row>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
        <input value={symbol} onChange={(ev) => setSymbol(ev.target.value)} placeholder="symbol" style={{ ...inpS, flex: '0 0 70px' }} />
        <input value={low} onChange={(ev) => setLow(ev.target.value)} placeholder="low" style={{ ...inpS, width: 72 }} />
        <input value={high} onChange={(ev) => setHigh(ev.target.value)} placeholder="high" style={{ ...inpS, width: 72 }} />
        <input value={note} onChange={(ev) => setNote(ev.target.value)} placeholder="note (optional)" style={{ ...inpS, flex: 1, minWidth: 90 }} />
        <button className="tool-btn" onClick={add}>watch</button>
      </div>
    </Card>
  );
}

/* 0.62 — the usage-mode system profile (GET /api/system/profiles): which posture is
   active (balanced/gaming/ai/multimedia/admin) and each profile's knobs. The active
   profile actually bites now — heavy_features gates media-gen, model_tier governs
   cloud escalation. Read-only (selected via JARVIS_SYSTEM_PROFILE). */
export function SystemProfilePanel() {
  const { d, e, loading, reload } = useApi('/api/system/profiles');
  /* DRA-44 — the hardware leg. `/api/system/profiles` is an env-only read (support
     bundles consume it too), so the nvidia-smi/psutil probe lives on its own route
     and this panel joins them: what the box scores, what that suggests, and what is
     actually selected. A component the probe never measured prints `not measured` —
     never 0 and never a dash, which would both read as a measured number. */
  const hwq = useApi('/api/system/hardware');
  const hw = hwq.d && hwq.d.score ? hwq.d : null;
  const detected = (hw && hw.detected) || {};
  const comps = (hw && hw.score && hw.score.components) || {};
  const gpu = detected.gpu || {};
  const active = d && d.active;
  const profiles = (d && d.profiles) || {};
  const names = Object.keys(profiles);
  const part = (label, measured, value) => (
    <Tag c={measured ? 'var(--ink-2)' : 'var(--amber)'}>{label} · {measured ? value : 'not measured'}</Tag>
  );
  return (
    <Card title="SYSTEM PROFILE" live={asLive(d)} sub={d ? `${active || '—'}${active === (d && d.default) ? ' (default)' : ''}` : null} onReload={reload}>
      <State e={e} loading={loading} n={names.length} />
      {hw && (
        <div style={{ marginBottom: 8 }}>
          <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            score {hw.score.score}/100 · {hw.score.tier} · recommended · {hw.recommended_profile} · active · {hw.active_profile}
          </div>
          <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginTop: 4 }}>
            {part('gpu', comps.gpu === 'measured', `${gpu.name || 'gpu'} · ${gpu.vram_total_mb} MB`)}
            {part('cpu', comps.cpu === 'measured', `${detected.cpu_threads} threads`)}
            {part('ram', comps.ram === 'measured', `${detected.ram_total_gb} GB`)}
          </div>
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
            spec-based score (VRAM/threads/RAM as reported) — not a throughput benchmark · the recommendation is advisory, selection stays JARVIS_SYSTEM_PROFILE
          </div>
        </div>
      )}
      {names.map((name) => {
        const p = profiles[name] || {};
        const isActive = name === active;
        return (
          <Row key={name}>
            <span style={{ ...mono, color: isActive ? 'var(--accent-light)' : 'var(--ink-2)' }}>{isActive ? '▸ ' : ''}{name}</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, flexWrap: 'wrap' }}>
              <Tag>{p.model_tier}</Tag>
              {!p.heavy_features && <Tag>no-heavy</Tag>}
              {!p.background_autonomy && <Tag>no-bg</Tag>}
            </span>
          </Row>
        );
      })}
    </Card>
  );
}

/* 0.19 — the FIRST-RUN COMMAND CENTER: install health + model + first actions in ONE
   surface (GET /api/onboarding/command-center — the screen's single fetch). Honesty
   contract: every first action carries a backend-derived `ready` flag with the reason
   when held — nothing is presented runnable that can't actually run. "Say hello" drives
   a real /chat turn and records the wizard's test_chat funnel step: `start` when it is
   pressed, `complete` on success. The one harmless action to say yes or no to is
   panels/first-yes.tsx (GAP-0). Until the first run is over the card also has its steps in it:
   the model, the first task, how much is on and the optional integrations
   (panels/first-run-steps.tsx, H630). The other open steps link to where they are done;
   `onOpenStep` lets the first-run gate step aside. */
export function CommandCenterPanel({ onOpenStep = undefined }: { onOpenStep?: () => void } = {}) {
  const { d, e, loading, reload } = useApi('/api/onboarding/command-center');
  const install = (d && d.install) || {};
  const model = (d && d.model) || {};
  const wizard = (d && d.wizard) || {};
  const firstYes = arr(d && d.first_actions).find((a) => a.key === 'first_yes');
  const task = arr(d && d.first_actions).find((a) => a.key === 'first_task');
  const actions = arr(d && d.first_actions).filter((a) => a.key !== 'first_yes' && a.key !== 'first_task'
    // The task's own message loads the model: beside it "model not loaded" would read as a fault.
    && !(a.key === 'say_hello' && !a.ready && task && task.ready));
  const outcomes = arr(d && d.starter_outcomes);
  const safeModelId = (value) => {
    const modelId = typeof value === 'string' ? value.trim() : '';
    return modelId.toLowerCase() === 'none' ? '' : modelId;
  };
  const providerKey = (value) => (
    typeof value === 'string' ? value.trim().toLowerCase().replace(/[^a-z0-9]/g, '') : ''
  );
  const activeModel = safeModelId(model.active_model);
  const configuredModel = safeModelId(model.configured_model);
  const activeProvider = typeof model.active_provider === 'string'
    && model.active_provider.trim().toLowerCase() !== 'none'
    ? model.active_provider.trim()
    : '';
  const backendLabel = typeof model.backend === 'string' ? model.backend.trim() : '';
  const routedProviderKey = providerKey(activeProvider || backendLabel);
  const residentModels = arr(model.resident_models).slice(0, 64).filter((entry) => (
    entry && safeModelId(entry.id) && providerKey(entry.provider)
  ));
  const residencyUnknown = model.residency_state === 'unknown' || model.ready === null;
  const route = typeof model.route === 'string' ? model.route.trim().toLowerCase() : '';
  const cloudRoute = (routedProviderKey === 'gemini'
      && ['cloud', 'cloud-fallback', 'cloud-flash', 'cloud-pro'].includes(route))
    || (routedProviderKey === 'claude' && route === 'claude');
  const localRoute = ['local', 'local-deep', 'local-fallback'].includes(route);
  const exactResident = residentModels.some((entry) => (
    providerKey(entry.provider) === routedProviderKey && safeModelId(entry.id) === activeModel
  ));
  const modelRouteReady = model.ready === true
    && Boolean(activeModel)
    && (cloudRoute || (localRoute && exactResident));
  const candidateModel = configuredModel || activeModel;
  const modelLabel = modelRouteReady
    ? `${activeModel} · ${cloudRoute ? 'cloud ready' : 'loaded'}`
    : candidateModel
      ? `${candidateModel} · ${residencyUnknown ? 'residency unknown' : model.loads_on_use ? 'loads with your message' : 'configured, not loaded'}`
      : (model.ready === null ? 'model readiness unknown' : 'no runnable model');
  const modelSource = activeProvider
    || (backendLabel && backendLabel.toLowerCase() !== 'none' ? backendLabel : 'no route');
  const [hello, setHello] = useState(null);
  const sayHello = () => {
    setHello('…');
    recordStep('test_chat', 'start');
    apiPost('/chat', { message: 'Hello Nerva — first-run check.' })
      .then((r: any) => {
        const reply = (r && r.reply) ? String(r.reply) : '';
        // A degraded reply (⚠ / ⚠️ prefix from the local-backend-down path) is a
        // FAILED hello, not a completed step — show it, but don't tick test_chat,
        // or the wizard would claim "Say hello ✓" on a hello that never reached a
        // model (real-world 2026-07-08: model 400s while the server is reachable).
        const degraded = reply.trim().startsWith('⚠');
        setHello(reply ? reply.slice(0, 140) : 'ok');
        if (!degraded) {
          recordStep('test_chat', 'complete', reload, () => setHello('no model answered — choose one first'), r && r.session_id ? { session_id: r.session_id } : {});
        }
      })
      .catch(() => setHello('chat failed — is a model running?'));
  };
  const done = new Set((wizard.completed) || []);
  const steps = wizard.steps || [];
  // The step that ends the first run keeps its answer or receipt on the screen until the card is closed.
  const begun = useRef(false);
  if (task && !wizard.complete) begun.current = true;
  const firstRun = begun.current || !wizard.complete;
  return (
    <Card title="COMMAND CENTER" live={asLive(d)}
      sub={d ? `${install.ready ? 'ready' : 'starting'} · ${modelSource}${wizard.complete ? ' · onboarded ✓' : ''}` : null}
      onReload={reload}>
      <State e={e} loading={loading} n={actions.length} />
      <Row><span>Usage</span><a className="console-link" style={{ marginLeft: 'auto' }} href={routeHref('/v2/console/usage')}>view usage and estimated cost →</a></Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>install</span>
        <span style={{ marginLeft: 'auto', color: install.ready ? 'var(--green)' : 'var(--amber)' }}>
          {install.ready ? '✓ ready' : '○ starting'}{install.version ? ` · v${install.version}` : ''}
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>model</span>
        <span style={{ marginLeft: 'auto', color: modelRouteReady ? 'var(--green)' : 'var(--amber)' }}>
          {modelLabel}
        </span>
      </Row>
      {d && wizard.hint && !model.loads_on_use && <Row><span style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>⚠ {wizard.hint}</span></Row>}
      {task && firstRun && <ModelChoice done={done.has('model')} onChosen={reload} onLeave={onOpenStep} />}
      {task && firstRun && <FirstTask action={task} done={done.has('test_chat')} onDone={reload} />}
      {task && firstRun && <PostureChoice onChosen={reload} />}
      {firstRun && <OptionalIntegrations rows={arr(d && d.optional_integrations)} onLeave={onOpenStep} />}
      {firstYes && <FirstYes entry={firstYes} onLeave={onOpenStep} />}
      {steps.length > 0 && (
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>onboarding</span>
          <span style={{ marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            {steps.map((s) => (done.has(s.key) ? '●' : '○')).join(' ')} {done.size}/{steps.length}
          </span>
        </Row>
      )}
      {steps.filter((s) => !done.has(s.key) && s.key !== 'test_chat'
        && !(task && ['model', 'product_posture'].includes(s.key))).map((s) => (
        <Row key={`step-${s.key}`}>
          <span style={{ color: 'var(--ink-2)' }}>○ {s.title}</span>
          <span style={{ marginLeft: 'auto' }}><OpenStep step={s} onOpen={onOpenStep} /></span>
        </Row>
      ))}
      {outcomes.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 3 }}>
            WHAT NERVA CAN DO FOR YOU
          </div>
          {outcomes.map((o) => {
            const live = o.status === 'live';
            const privacy = {
              local_only: 'stays local',
              local_storage_cloud_model: 'stored locally · cloud model may receive context',
              third_party_account: 'connected account',
              third_party_account_cloud_model: 'connected account · cloud model may receive context',
              public_web: 'external websites',
            }[o.privacy] || o.privacy;
            const changes = {
              none: 'read-only',
            }[o.changes] || o.changes;
            return (
              <div key={o.key} style={{ padding: '7px 0', borderBottom: '1px solid var(--panel-line)' }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <span style={{ color: live ? 'var(--ink)' : 'var(--ink-2)' }}>{o.title}</span>
                  <Tag c={live ? 'var(--green)' : 'var(--amber)'}>{live ? 'READY NOW' : 'NEEDS SETUP'}</Tag>
                </div>
                <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginTop: 4 }}>
                  <Tag>{privacy}</Tag>
                  <Tag>{changes}</Tag>
                </div>
                {!live && o.setup && (
                  <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{o.setup}</div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {actions.map((a) => (
        <Row key={a.key}>
          <span style={{ color: a.ready ? 'var(--ink)' : 'var(--ink-2)' }}>{a.title}</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
            {a.ready && a.key === 'say_hello'
              && <button className="tool-btn" onClick={sayHello}>run</button>}
            {!a.ready && a.reason
              && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{a.reason}</span>}
            {a.key === 'connect_telegram' && <a className="console-link" href={pageHref('/v2/console/channels-config')} aria-label="open Channels"
              onClick={(ev) => {
                if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
                ev.preventDefault();
                navigatePage('/v2/console/channels-config');
                if (onOpenStep) onOpenStep();
              }}>{a.ready ? 'connected' : 'open'} →</a>}
          </span>
        </Row>
      ))}
      {hello && <Row><span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)' }}>↳ {hello}</span></Row>}
    </Card>
  );
}

/* Owner B0 finding: onboarding you have to FIND is not onboarding. The gate makes
   the Command Center the LANDING surface on first run — shown whenever the install
   isn't usable yet (no reachable model, or the wizard incomplete) and not yet
   dismissed. Dismiss persists; a data error never blocks the cockpit. */
export { FIRST_RUN_DISMISS_KEY, shouldShowFirstRun } from './onboarding-state';
export function FirstRunGate({ onClose, scope = null }) {
  const dismiss = () => {
    try { localStorage.setItem(FIRST_RUN_DISMISS_KEY, '1'); } catch { /* ignore */ }
    onClose();
  };
  return (
    <div className="pal-scrim" style={{ alignItems: 'flex-start', paddingTop: '8vh' }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: 'min(560px,95vw)', maxHeight: '84vh', overflow: 'auto', background: 'var(--void-2)', border: '1px solid var(--border-active, var(--panel-line))', borderRadius: 'var(--radius)', padding: 18 }}>
        <div style={{ display: 'flex', alignItems: 'center', marginBottom: 12, gap: 12 }}>
          <span style={{ ...LABEL, color: 'var(--accent-light)' }}>FIRST RUN</span>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>let's get you to a working assistant</span>
        </div>
        {scope}
        {/* Opening a step closes the gate for now, not for good: it is back at the next start. */}
        <CommandCenterPanel onOpenStep={onClose} />
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 10 }}>
          <button className="tool-btn" onClick={dismiss}>continue to cockpit →</button>
        </div>
      </div>
    </div>
  );
}

/* H190 — the Command Center page: the panels that own each section (panels/command-center.tsx).
   CommandCenterPanel above stays the card that the first-run gate shows by itself. */
const SessionUsageCard = () => <Card title="SESSION USAGE" live="live"><SessionUsage /></Card>;
const COMMAND_CENTER: Contents = {
  sessions: { first: [SessionsPanel], more: [
    { name: { en: 'How full a conversation is', ro: 'Cât de plină e o conversație' }, page: 'context-meter', Panel: ContextMeterPanel },
  ] },
  system: { first: [CommandCenterPanel, SystemProfilePanel], more: [
    { name: { en: 'Restart and update', ro: 'Repornire și actualizare' }, page: 'restart-update', Panel: SystemUpdatePanel },
    { name: { en: 'Host readiness', ro: 'Pregătirea gazdei' }, page: 'host-readiness', Panel: HostReadinessPanel },
    { name: { en: 'Logs', ro: 'Jurnale' }, page: 'logs', Panel: LogsPanel },
    { name: { en: 'Action Kernel decisions', ro: 'Deciziile nucleului de acțiuni' }, page: 'kernel-metrics', Panel: KernelMetricsPanel },
    { name: { en: 'Cognition', ro: 'Cogniție' }, page: 'cognition', Panel: CognitionPanel },
    { name: { en: 'Model files', ro: 'Fișierele modelelor' }, page: 'model-info', Panel: ModelInfoPanel },
  ] },
  usage: { first: [UsagePage], more: [
    { name: { en: 'One conversation', ro: 'O conversație' }, page: 'apm', Panel: SessionUsageCard },
    { name: { en: 'Provider quota and daily spend', ro: 'Cota furnizorilor și cheltuiala zilei' }, page: 'provider-quota', Panel: ProviderQuotaPanel },
  ] },
  tools: { support: SupportBundleCard, backup: BackupPanel, curator: SkillCuratorPanel, hygiene: MemoryHygienePanel, memory: LongTermMemoryPanel },
};
function CommandCenterPage() { return <CommandCenterSections contents={COMMAND_CENTER} />; }

const PANEL_COMPONENTS = {
  CommandCenterPage,
  UsagePage,
  TodayReceiptPanel,
  ModelSetupPanel,
  IntegrationsPanel,
  DocsPanel,
  ExecutionTargetsPanel,
  ProcessesPanel,
  TerminalPanel,
  WebhooksPanel,
  McpPanel,
  LogsPanel,
  PresenceInboxPanel,
  AmbientWatchPanel,
  DataSpacesPanel,
  LocalDocsPanel,
  NotesPanel,
  NoteDocsPanel,
  VaultPanel,
  KgPanel,
  MemoryWritePanel,
  LongTermMemoryPanel,
  SkillSwitchesPanel,
  SkillCuratorPanel,
  ProviderCheckPanel,
  ProviderQuotaPanel,
  CustomEndpointsPanel,
  ProviderPackagesPanel,
  MoaPresetsPanel,
  ModelPanel,
  BrowserBrokerPanel,
  CodeReviewPanel,
  OutsideAgentsPanel,
  DeviceSyncPanel,
  GatewaysPanel,
  PetsPanel,
  InspectorPanel,
  MemoryHygienePanel,
  MemoryConsolidatePanel,
  MemoryEvalPanel,
  CapturePanel,
  ReflectionPanel,
  ProvenancePanel,
  SecuritySkillsMapPanel,
  PaymentsPanel,
  TrustOpsPanel,
  KillSwitchPanel,
  KernelMetricsPanel,
  ReadinessPanel,
  LoopBreakerPanel,
  GovernancePanel,
  PosturePanel,
  AuditAnchorsPanel,
  SecuritySkillsPanel,
  NetworkMonitorPanel,
  CommsRatePanel,
  SafeCommsDraftPanel,
  SecretsPanel,
  CapabilitiesPanel,
  PairingPanel,
  InjectionScanPanel,
  PermissionsPanel,
  MarketplaceAdminPanel,
  SkillManagerPanel,
  SkillsImportPanel,
  MigrationPanel,
  ProfilesPanel,
  WritebackDigestPanel,
  A2AInboxPanel,
  MeshPeersPanel,
  SatellitesPanel,
  OraclePanel,
  MarketplacePanel,
  SkillHistoryPanel,
  PacksPanel,
  WatchlistPanel,
  OnboardingPanel,
  CodeIntelPanel,
  CoachPanel,
  ReviewQualityPanel,
  AgentsArenaPanel,
  EvalPanel,
  ReviewPanel,
  ArenaPanel,
  QualityPanel,
  APMPanel,
  ModelInfoPanel,
  DesignManifestPanel,
  FeedbackPanel,
  SelfImprovementPanel,
  PendingSkillsPanel,
  CognitionPanel,
  SwarmPanel,
  SubAgentsPanel,
  SystemMapPanel,
  HostReadinessPanel,
  ImagesPanel,
  CreativePanel,
  DesktopAllowlistPanel,
  WorkflowTracesPanel,
  WorkflowsPanel,
  WorkflowBuilderPanel,
  SandboxPanel,
  TemplatesPanel,
  AcquisitionPanel,
  ExtensionInspectionPanel: ExtensionsPage,   // the inspection, below what the owner can do with each one
  UiPluginsPanel,
  MediaDirectorPanel,
  MediaGalleryPanel,
  PublishReadinessPanel,
  OperatorPanel,
  ScreenReflexPanel,
  CompanyRoomPanel,
  QuickbarPanel,
  AutonomyControlPanel,
  MissionCanvasPanel,
  DecisionInboxPanel,
  MissionsPanel,
  AgentAutonomyPanel,
  TodayPanel,
  SchedulePanel,
  JobsPanel,
  LearningPanel,
  SessionsPanel,
  ContextMeterPanel,
  HeartbeatPanel,
  TranscriptPanel,
  EscalationPanel,
  LlmRoutingPanel,
  SupportVoicePanel,
  BackupPanel,
  FilesPanel,
  ProfileBundlesPanel,
  RoomPeersPanel,
  HooksPanel,
  ChannelsConfigPanel,
  SystemUpdatePanel,
  OAuthPanel,
  SettingsPanel,
  AppearancePanel,
  PromptsPanel,
  RoomsPanel,
  LMStudioPanel,
  VlmDescribePanel,
  AuthProfilesPanel,
  SystemProfilePanel
};

/* Renders the failed-mutation sink from api/client.ts. This is the one place that makes
   a swallowed admin action visible: the HUD has 27 `.catch(() => {})` sites, so a fix at
   any single call site would leave the rest silent. Empty (renders nothing) until a
   mutation actually fails, so it costs nothing on the happy path. */
export function ActionFailureBanner() {
  const [fails, setFails] = useState(actionFailures());
  useEffect(() => onActionFailure(setFails), []);
  if (!fails.length) return null;
  return (
    <div role="alert" style={{ border: '1px solid var(--red)', borderRadius: 4, padding: '8px 10px', marginBottom: 12, background: 'var(--n-bad-wash)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: fails.length ? 6 : 0 }}>
        <span style={{ ...noteS, color: 'var(--red)' }}>
          {fails.length} action{fails.length > 1 ? 's' : ''} FAILED — {fails.every(surelyRefused) ? 'the change did not happen' : 'check whether the change happened'}
        </span>
        <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => { clearActionFailures(); setFails([]); }}>dismiss</button>
      </div>
      {fails.slice(0, 5).map((f, i) => (
        <div key={i} style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          {f.method} {f.path} → <span style={{ color: 'var(--red)' }}>{f.status || 'no answer'}</span> · {failureWords(f, document.documentElement.lang)}
        </div>
      ))}
    </div>
  );
}

/* One Console panel as a page inside its area's frame (PHASE_B_PLAN.md §2.3; frame/PanelPage.tsx
   lazy-loads this): the failed-mutation banner, then the panel the registry lookup
   PANEL_COMPONENTS[selected.component] chooses. The page head (title, source label) and moving
   focus to it on navigation belong to PanelPage, so this renders no heading. Pass
   showFailures={false} where the frame's notices already show ActionFailureBanner on that page.
   An id CONSOLE_PANELS does not have renders only the banner. (/v2/console itself is All pages,
   nav/AllPages.tsx: the Console overlay that listed and hosted the panels was retired in Phase B.) */
export function ConsolePanel({ panelId, showFailures = true }: { panelId: string; showFailures?: boolean }) {
  const selected = CONSOLE_PANEL_MAP.get(panelId) || null;
  const Panel = selected ? PANEL_COMPONENTS[selected.component] : null;
  return (
    <>
      {showFailures && <ActionFailureBanner />}
      {selected && Panel ? <Panel key={selected.id} /> : null}
    </>
  );
}
