// @ts-nocheck
import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const root = process.cwd();
const hudDoc = readFileSync(join(root, '..', 'docs', 'design', 'HUD_V2_REMAINING.md'), 'utf8');
const gap = readFileSync(join(root, 'src', 'gap.tsx'), 'utf8');
const app = readFileSync(join(root, 'src', 'app.tsx'), 'utf8');
const cockpit = readFileSync(join(root, 'src', 'cockpit.tsx'), 'utf8');
// The trust readings the HUD v2 top bar drew as badges (shell.tsx, deleted with the classic shell)
// are the running head's Egress and Microphone items now: read fail-closed into the hub snapshot,
// worded by the trust signals.
const hubTypes = readFileSync(join(root, 'src', 'frame', 'types.ts'), 'utf8');
const trustSignals = readFileSync(join(root, 'src', 'signals', 'trust-signals.ts'), 'utf8');

describe('O26-P3.2 HUD remaining-work reconciliation', () => {
  it('does not list shipped cockpit voice/cognition/trust controls as missing', () => {
    expect(hudDoc).not.toMatch(/Per.message TTS[\s\S]*dropped in the port/i);
    expect(hudDoc).not.toMatch(/Streaming cognition[\s\S]*upgrade to a real\s+\*\*SSE\*\* stream/i);
    expect(hudDoc).not.toMatch(/Strict.local \/ mic trust badge[\s\S]*topbar edit deferred/i);
  });

  it('does not list shipped console controls inside the missing-controls paragraph', () => {
    const missingControls = hudDoc.match(/Still missing interactive controls[\s\S]*?\n\n/)?.[0] || '';

    expect(missingControls).not.toMatch(/prompt rollback\/commit/i);
    expect(missingControls).not.toMatch(/secrets store form/i);
    expect(missingControls).not.toMatch(/LM Studio model controls/i);
    expect(missingControls).not.toMatch(/heartbeat start\/stop\/run/i);
    expect(missingControls).not.toMatch(/sandbox\s+execute/i);
    expect(missingControls).not.toMatch(/Data Spaces assign\/unassign/i);
  });

  it('names nothing as open that is done or ruled out, and pins what makes that true', () => {
    const read = (...path: string[]) => readFileSync(join(root, ...path), 'utf8');
    const section = (from: string, to: string) => {
      const start = hudDoc.indexOf(from);
      expect(start, from).toBeGreaterThan(0);
      return hudDoc.slice(start, hudDoc.indexOf(to, start));
    };
    const depth = section('## 3. Per', '\n## 4.');
    const cutover = section('## 8. Cutover', '\n## 9.');
    const tail = section('**Still open (the tail of TASK', '\n### ');
    const controls = section('- A2A approval inbox (H16.2', '**Conclusion:**');

    // The meter of local answers: the Trust page counts them.
    expect(depth).toMatch(/- ✅ \*\*Trust\*\*/);
    expect(hudDoc).not.toMatch(/needs a locality\/cost summary endpoint/);
    expect(read('src', 'pages', 'TrustOverview.tsx')).toContain('hub.locality');
    expect(app).toContain("apiGet<any>('/api/analytics/locality')");

    // The policy of each agent.
    expect(depth).toMatch(/- ✅ \*\*Autonomy\*\*/);
    expect(gap).toContain('export function AgentAutonomyPanel()');
    expect(gap).toContain('setAgentAutonomyMode(');

    // The past view of the memory map, and the ranking that stood beside it.
    expect(depth).not.toMatch(/remain open\. Relationships/);
    expect(depth).not.toMatch(/(as-of|decay ranking)[^.]*\bopen\b/i);
    expect(read('src', 'panels', 'memory-graph.tsx')).toContain('aria-label="Timeline scrubber"');
    expect(read('src', 'panels', 'memory-neighborhood.tsx')).toContain("from './memory-graph'");
    expect(read('src', 'api', 'memory-graph.ts')).toContain('/api/kg/facts/as-of?axis=');
    expect(gap).toContain('/api/memory/decay/ranking?limit=');

    // The suggestions of preference learning.
    expect(hudDoc).not.toMatch(/still missing[^.]*preference/i);
    expect(controls).toContain('frontend/src/panels/autonomy-legacy.tsx');
    expect(read('src', 'panels', 'autonomy-legacy.tsx')).toContain("'/autonomy/preferences/suggestions'");

    // v2 is the page at the root address unless the owner asks for the first one.
    expect(cutover).not.toMatch(/flip the default|Once verified/i);
    const index = read('..', 'agents', 'web.py').split('@app.get("/", response_class=HTMLResponse)')[1].split('@app.get(')[0];
    expect(index).toMatch(/if os\.environ\.get\("JARVIS_HUD", ""\)\.lower\(\) != "v1":\s+v2_html = HERE \/ "v2" \/ "index\.html"/);

    // WhatsApp and further inbox channels: ruled out, so never in the list of what remains.
    const [remaining, ruledOut] = tail.split('Ruled out on 2026-11-25');
    expect(remaining).not.toMatch(/WhatsApp|non-v0|inbox channels/i);
    expect(ruledOut).toContain('WhatsApp');
    expect(read('..', 'docs', 'decisions', '2026-11-25-nerva-finish-line.md')).toMatch(/Messaging platforms other than Telegram \|[^\n]*removed\. Telegram stays/);
  });

  it('pins the source wiring that makes those doc closures true', () => {
    expect(cockpit).toContain("playTts(text, lang || 'en')");
    expect(cockpit).toContain('voice settings');
    // Phase B retired the cockpit's cognition trace and its live scoring stream (PHASE_B_PLAN.md
    // §2.4, honesty defects D11 and D15): the HUD neither subscribes to it nor asks the snapshot
    // for a trace; the Observe › Cognition panel keeps its own reads.
    expect(app).not.toContain('/api/cognition');
    expect(app).not.toContain('EventSource');
    expect(gap).toContain("useApi('/api/cognition/status')");
    expect(hubTypes).toContain('strictLocal: t.strict_local === true');
    expect(hubTypes).toContain("t.mic === 'off'");
    expect(trustSignals).toContain('hub.trust.strictLocal');
    expect(trustSignals).toContain("mic === 'on' ? s.micOn : s.micMuted");

    expect(gap).toContain("apiPut('/api/admin/settings/' + cat");
    expect(gap).toContain("apiPost(`${base}/rollback`");
    expect(gap).toContain("apiPost(`${base}/commit`");
    expect(gap).toContain("apiPost('/api/secrets/broker'");
    expect(gap).toContain("apiPost('/api/memory/spaces/assign'");
    expect(gap).toContain("apiPost('/api/memory/spaces/unassign'");
    expect(gap).toContain("apiPost('/sandbox/execute'");
    // DRA-28 — the v2 Console can create AND edit a workflow, not just read one.
    expect(gap).toContain("apiPost('/api/workflows'");
    expect(gap).toContain("apiPut('/api/workflows/'");
    expect(gap).toContain("actA('/heartbeat/' + encodeURIComponent(id) + '/' + op");
    expect(gap).toContain("runAction('load', '/api/llm/load'");
    expect(gap).toContain("runAction('unload', '/api/llm/unload'");
  });
});
