/* Whether an agent can answer now, on its card (D12). The hub works it out from what it already
   holds (agents/core/agent_readiness.py): a state, one sentence that names the machine, the key or
   the model, and the page that fixes it. A state this page does not know reads "Not known". */
import React from 'react';
import { navigatePage, pageHref, parseHudRoute } from './hud-routing';
import type { AgentReadiness } from './api/types';

const WORDS: Record<string, string> = {
  ready: 'Ready',
  machine_unreachable: 'Machine unreachable',
  credential_missing: 'Credential missing',
  engine_missing: 'Engine or model missing',
  last_turn_failed: 'Last turn failed',
  blocked: 'Stopped by a setting',
};

/** False only when the hub says the agent cannot answer, or cannot tell. */
export const mayAnswer = (readiness?: AgentReadiness | null): boolean => !readiness || readiness.state === 'ready';

/** The model that would answer this agent's next new conversation, as the hub says it: "" when none can. A
    row without that fact (a sample, an older hub) shows the model it is listed with. */
export function modelNow(agent: { model?: unknown; answers?: { model?: unknown; local?: unknown } | null }): string {
  if (agent.answers === undefined) return String(agent.model || '');
  return agent.answers ? String(agent.answers.model || '') : '';
}

/** The dot of a card: red for a known problem, grey for an unknown state, else *shown*. */
export function readinessDot(readiness: AgentReadiness | null | undefined, shown: string): string {
  if (mayAnswer(readiness)) return shown;
  return WORDS[readiness!.state] ? 'err' : 'idle';
}

export function AgentReadinessLine({ readiness }: { readiness?: AgentReadiness | null }) {
  if (!readiness) return null;
  const ready = readiness.state === 'ready';
  const fix = readiness.fix && parseHudRoute(readiness.fix.path).valid ? readiness.fix : null;
  return (
    <div style={{ marginTop: 8, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflowWrap: 'anywhere' }}>
      <b style={{ color: ready ? 'var(--ink-2)' : 'var(--amber)', fontWeight: 600 }}>{WORDS[readiness.state] || 'Not known'}</b>
      {!ready && readiness.detail ? ` · ${readiness.detail}` : ''}
      {!ready && fix && <>{' '}<a href={pageHref(fix.path)} style={{ color: 'var(--ink)' }}
        onClick={(e) => {
          e.stopPropagation();                         // the card behind it opens the Dossier
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          navigatePage(fix.path);
        }}>Open {fix.label}</a></>}
    </div>
  );
}
