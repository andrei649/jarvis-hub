import { appUrl } from './base-path';
import React, { useState as uS2, useEffect as uE2, useMemo } from 'react';
import { V2, Conversation, InputBar } from './ui';
import { Icon as Ic, ICONS as IK, Glyph as Gl } from './ui';
import { installSkill, getAutonomyMode, setAutonomyMode, modeRefusalNote, getNorthStar } from './api/actions';
import { getToken } from './api/client';
import { PageSection } from './pages/PageSection';
import { SiteWidgets } from './panels/site-widgets';
import { ConfirmAction, RISK_TIER } from './confirm';
import { isLooser } from './frame/RunningHead';
import { RUNHEAD_STRINGS } from './frame/frame-strings';
import { fmt, pick } from './frame/strings';
/* HUD v2 · MODES II — Autonomy, Build, Observe, Interop */

function SubH({ children, style }: { children?: any; style?: any }){ return <div className="sub-h" style={style}>{children}</div>; }

/* ============ AUTONOMY ============ */
/* The global approval mode here follows the running head's rule (PHASE_B_PLAN.md §4.2, owner
   question 3; the reasoning §0.5 applies to the Decision Inbox): a stricter mode is one click, a
   looser one (Off → Ask, Off → Auto, Ask → Auto) takes two steps through ConfirmAction tier 1 with
   the running head's words, and which of the two is decided on the mode in force asked again at the
   press, never on the last read. While the demo sample is on (§1.4) the mode is neither read nor
   changed here. */
const AUTONOMY_MODES = ['auto', 'ask', 'off'] as const;
type AutonomyModeValue = typeof AUTONOMY_MODES[number];
const autonomyModeOf = (v: unknown): AutonomyModeValue | null => {
  const m = typeof v === 'string' ? v.toLowerCase() : '';
  return (AUTONOMY_MODES as readonly string[]).includes(m) ? m as AutonomyModeValue : null;
};

function AutonomyMode({ t, demo = false, lang = 'en' }: { t: any; demo?: boolean; lang?: string }){
  const A = V2.AUTONOMY;
  const policies = A.policies;
  const rs = pick(RUNHEAD_STRINGS, lang);
  const modeWord = (m: AutonomyModeValue) => m === 'auto' ? rs.auto : m === 'ask' ? rs.ask : rs.off;
  // LIVE global autonomy mode (AUTO/ASK/OFF) ↔ GET/POST /autonomy/mode. AUTO =
  // balanced; ASK = side-effects wait for approval; OFF = nothing auto-runs +
  // the proactive loop is paused. Per-agent rows below are informational.
  const [mode, setMode] = uS2<AutonomyModeValue | null>(null);     // null until loaded
  const [busy, setBusy] = uS2(false);
  const [modeNote, setModeNote] = uS2(null);   // H484: why a write did not take effect
  const [pending, setPending] = uS2<AutonomyModeValue | null>(null);   // a looser mode awaiting its second step
  uE2(()=>{
    setPending(null);
    if (demo) { setMode(null); return undefined; }
    let ok=true; getAutonomyMode().then(r=>{ const m = autonomyModeOf(r && r.mode); if(ok&&m) setMode(m); }).catch(()=>{}); return ()=>{ok=false;};
  }, [demo]);
  const write = async (m: AutonomyModeValue, prev: AutonomyModeValue | null)=>{
    setMode(m); setBusy(true); setModeNote(null);
    try {
      const r = await setAutonomyMode(m) as { mode?: string } | null;
      // H484: a refused write shows the mode IN FORCE (the hub's `live`, or what it
      // reports when asked) and why — never the clicked mode, never a silent revert.
      const refused = modeRefusalNote(m, r);
      if (refused) {
        let live = autonomyModeOf(refused.live);
        if (!live) { try { const now = await getAutonomyMode(); live = autonomyModeOf(now && now.mode); } catch { /* keep prev */ } }
        setMode(live || prev);
        setModeNote(refused.text);
      } else { const now = autonomyModeOf(r && r.mode); if (now) setMode(now); }
    }
    catch { setMode(prev); setModeNote(m.toUpperCase()+' was not applied (the hub refused the request).'); }
    finally { setBusy(false); setPending(null); }
  };
  const choose = async (m: AutonomyModeValue)=>{
    if(demo||busy||mode==null||m===mode) return;
    setBusy(true); setModeNote(null); setPending(null);
    // the friction is decided on the mode in force now, asked again, not on the last read
    let from: AutonomyModeValue | null = null;
    try { const now = await getAutonomyMode(); from = autonomyModeOf(now && now.mode); } catch { /* unknown */ }
    if (!from) { setBusy(false); setModeNote(`${m.toUpperCase()} was not applied: the mode in force could not be read.`); return; }
    setMode(from);
    if (m === from) { setBusy(false); return; }
    if (isLooser(from, m)) { setBusy(false); setPending(m); return; }
    await write(m, from);
  };
  const MODES = AUTONOMY_MODES;
  // "Speak brief" — read the morning brief aloud: server /tts (cloned-voice
  // chain) with the fully-local speechSynthesis fallback, mirroring the voice
  // loop's honest degradation. Never fakes playback: server down + no local
  // synth = silent no-op with the button re-enabled.
  const [speaking, setSpeaking] = uS2(false);
  const speakBrief = async () => {
    if (speaking || !A.brief.length) return;
    setSpeaking(true);
    const text = A.brief.map(b => `${b.title}. ${b.detail}`.trim()).filter(Boolean).join(' ');
    try {
      const h: Record<string, string> = { 'Content-Type': 'application/json' };
      const tk = getToken(); if (tk) h['X-User-Token'] = tk;
      const res = await fetch(appUrl('/tts'), { method: 'POST', headers: h, body: JSON.stringify({ text }) });
      if (res.ok) {
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        await new Promise(done => { const a = new Audio(url); a.onended = () => done(null); a.onerror = () => done(null); a.play().catch(() => done(null)); });
        URL.revokeObjectURL(url);
      } else if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        await new Promise(done => { const u = new SpeechSynthesisUtterance(text); u.onend = () => done(null); u.onerror = () => done(null); window.speechSynthesis.speak(u); });
      }
    } catch { /* server unreachable — no fake playback */ }
    finally { setSpeaking(false); }
  };
  return (
    <PageSection title={t.autonomy} meta="observer running">
      <div className="auto-grid">
        <div>
          <SubH style={{display:'flex',alignItems:'center',gap:8}}>MORNING BRIEF · {A.brief.length} items
            <button className="pmode" style={{marginLeft:'auto'}} aria-label="speak brief" disabled={speaking||!A.brief.length}
              title="Read the brief aloud — server TTS (cloned voice), local speechSynthesis fallback" onClick={speakBrief}>
              {speaking?'SPEAKING…':'🔊 SPEAK'}</button>
          </SubH>
          {A.brief.map((b,i)=>(
            <div className="brief-row" key={i}>
              <span className="brank">{b.rank}</span>
              <div><div className="bt">{b.title}</div><div className="bd">{b.detail}</div></div>
              <span className="bag"><Gl id={b.agent.toLowerCase()} size={12}/>{b.agent}</span>
            </div>
          ))}
          <SubH style={{marginTop:16}}>OBSERVER LOG</SubH>
          {A.observer.map((o,i)=>(
            <div className="hbrow" key={i}><div className={'sev '+(o.result==='denied'?'alert':o.result==='held'?'warn':'ok')}></div>
              <div><div className="ht"><span className="ag">{o.agent}</span><span>{o.ts}</span><span style={{marginLeft:'auto'}}>{o.result}</span></div><div className="hx">{o.action}</div></div></div>
          ))}
        </div>
        <div>
          <SubH>AUTONOMY MODE · global · {demo ? 'DEMO SAMPLE' : mode==null?'…':mode.toUpperCase()}</SubH>
          <div className="amode-row" role="group" aria-label="autonomy mode" style={{display:'flex',gap:6,marginBottom:6}}>
            {MODES.map(m=>(
              <button key={m} className={'pmode '+m+(mode===m?' on':'')} aria-pressed={mode===m}
                disabled={demo||busy||mode==null} onClick={()=>{ void choose(m); }}
                title={m==='auto'?'balanced — low-risk acts, risky asks; a payment inside your money caps runs':m==='ask'?'everything with a side-effect waits for approval':'nothing a machine approved runs; proactive loop paused; no per-agent override loosens it'}
                style={mode===m?{}:{color:'var(--ink-2)'}}>{m.toUpperCase()}</button>
            ))}
          </div>
          {pending && <div className="pol-note" data-autonomy="confirm">
            <ConfirmAction tier={RISK_TIER.REVERSIBLE} armed block repeatConfirms={false} label={modeWord(pending)}
              ariaLabel={rs.confirming} groupLabel={rs.confirming}
              prompt={pending === 'auto' ? rs.toAuto : rs.toAsk}
              armedLabel={fmt(rs.switchTo, { mode: modeWord(pending) })} cancelLabel={rs.cancel}
              onCancel={() => setPending(null)} onConfirm={() => write(pending, mode)} />
          </div>}
          {demo && <div role="note" className="pol-note">Demo sample: the approval mode is not read or changed here. Exit the demo to change it.</div>}
          {modeNote && <div role="alert" className="pol-note" style={{color:'var(--amber)'}}>{modeNote}</div>}
          <div className="pol-note">Global <b>AUTO / ASK / OFF</b> (live). A stricter mode is one click; a looser one asks you to confirm. Per-task approvals are signed on Home's docket and on Work › Decisions (accept / edit / reject / defer).</div>
          <SubH style={{marginTop:14}}>PER-AGENT SCOPE · reference</SubH>
          {policies.map((p,i)=>(
            <div className="pol-row" key={i}>
              <span className="pag"><Gl id={p.agent} size={14}/>{p.agent}</span>
              <div className="pscope"><div>{p.scope}</div><div className="pbud">{p.budget} · {p.used}</div></div>
              <span className={'pmode '+p.mode} style={{color:'var(--ink-2)'}}>{p.mode.toUpperCase()}</span>
            </div>
          ))}
        </div>
      </div>
    </PageSection>
  );
}

/* ============ BUILD ============ */
function BuildMode({ t }){
  const B = V2.BUILD;
  const W = B.workflow;
  // Bolt Optimization: Pre-build an O(1) Map lookup for workflow nodes to avoid linear O(N) array scans per edge during render
  const nodeMap = useMemo(() => new Map((W.nodes || []).map((n: any) => [n.id, n])), [W.nodes]);
  const [skills,setSkills]=uS2(B.skills);
  const [pending,setPending]=uS2(null); // index currently installing
  // INSTALL is REAL: POST /api/skills/marketplace/install {name} (admin, signed +
  // moderated, H12.12). On success we flip the row to INSTALLED; on failure (404 not
  // in registry / 403 blocked by moderation) we revert and surface an honest tag so
  // the seeded demo skill names that aren't in the live registry don't fake success.
  // H332: a package the hub holds for review, or its package check refuses, says so.
  const [errIdx,setErrIdx]=uS2(null);
  const [errText,setErrText]=uS2('');
  const install = i => {
    const s = skills[i];
    if (s.installed || pending != null) return;
    setPending(i); setErrIdx(null);
    installSkill(s.name)
      .then((answer: any) => {
        if (answer?.quarantined === true) { setErrText('held for review'); setErrIdx(i); }
        else setSkills(ss=>ss.map((x,j)=>j===i?{...x,installed:true}:x));
      })
      .catch((err: any) => { setErrText(err?.body?.reason === 'scan_dangerous' ? 'refused by the package check' : 'not in registry'); setErrIdx(i); })
      .finally(() => setPending(null));
  };
  const kindColor = k => k==='trigger'?'var(--amber)':k==='plugin'?'var(--accent-light)':k==='agent'?'var(--accent)':'var(--green)';
  return (
    <PageSection title={t.build} meta="workflow canvas">
      <SubH>WORKFLOW · {W.name} <span className="wf-status">{W.status}</span></SubH>
      <div className="wf-canvas">
        <svg viewBox="0 0 860 240" preserveAspectRatio="xMidYMid meet" style={{width:'100%',height:240}}>
          {W.edges.map((e,i)=>{ const a=nodeMap.get(e[0]), b=nodeMap.get(e[1]); if (!a || !b) return null;
            return <path key={i} className="wf-edge flow-edge" d={`M${a.x+58},${a.y+16} C${a.x+110},${a.y+16} ${b.x-50},${b.y+16} ${b.x},${b.y+16}`} fill="none"/>; })}
          {W.nodes.map(n=>(
            <g key={n.id} transform={`translate(${n.x},${n.y})`}>
              <rect width="116" height="32" rx="5" fill="var(--surface-2)" stroke={kindColor(n.kind)} strokeWidth="1.2"/>
              <circle cx="13" cy="16" r="3" fill={kindColor(n.kind)}/>
              <text x="26" y="20" className="wf-label">{n.label}</text>
            </g>
          ))}
        </svg>
      </div>
      <div className="build-grid">
        <div>
          <SubH>SKILLS · {skills.filter(s=>s.installed).length} installed</SubH>
          {skills.map((s,i)=>(
            <div className="skill-row" key={i}>
              <div><div className="skn">{s.name}</div><div className="skd">{s.desc}</div>
                <div className="skmeta"><span className="skby"><Gl id={s.author} size={11}/>{s.author}</span>{s.installed&&<span className="skruns">{s.runs} runs</span>}{errIdx===i&&<span className="skruns" style={{color:'var(--amber)'}}>{errText}</span>}</div></div>
              <button className={'skbtn '+(s.installed?'on':'')} disabled={s.installed||pending!=null} onClick={()=>install(i)} title={s.installed?'installed':'install via signed marketplace'}>{s.installed?'INSTALLED':pending===i?'…':'INSTALL'}</button>
            </div>
          ))}
        </div>
        <div>
          <SubH>SANDBOX · dry-run the router</SubH>
          <div className="sandbox">
            {B.sandbox.map((s,i)=>(
              <div key={i} className="sb-line"><div className="sb-in"><span className="sb-pre">›</span> {s.in}</div><div className="sb-out">{s.out}</div></div>
            ))}
            <div className="sb-line"><div className="sb-in"><span className="sb-pre" style={{animation:'blink 1.4s infinite'}}>›</span> <span style={{color:'var(--ink-2)'}}>type a call to simulate…</span></div></div>
          </div>
        </div>
      </div>
    </PageSection>
  );
}

/* ============ OBSERVE ============ */
/* MOONSHOT §6 north-star meter — the 1.0-gating metric, live from
   /api/metrics/north-star. Single-user honesty: null sources render as "—",
   never a fabricated 0; the interrupt counter flags when it breaches the ≤4/day
   budget. This was the missing HUD consumer — the endpoint existed, nothing
   surfaced it. */
// GAP-0: installation to the first action a person accepted, or how long it has been without one.
function howLong(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86_400) return `${(seconds / 3600).toFixed(1)} h`;
  return `${(seconds / 86_400).toFixed(1)} days`;
}
function ActivationLine({ a }: { a: any }){
  if (!a || a.installed !== true || a.migration_required) return null;
  const seconds = a.activated ? a.seconds : a.waiting_seconds;
  if (typeof seconds !== 'number') return null;
  const since = a.inferred_start ? 'the first start on record (the installation may have been earlier)' : 'installation';
  return <div className="pol-note">{a.activated
    ? `The first action you accepted came ${howLong(seconds)} after ${since}.`
    : `No action accepted yet, ${howLong(seconds)} after ${since}.`}</div>;
}

function NorthStarMeter(){
  const [d,setD] = uS2(null);
  const [st,setSt] = uS2('loading');
  uE2(()=>{
    let alive = true;
    getNorthStar(7)
      .then(r=>{ if(alive){ setD(r||null); setSt(r ? 'live' : 'empty'); } })
      .catch(()=>{ if(alive) setSt('error'); });
    return ()=>{ alive = false; };
  },[]);
  const ns = (d && d.north_star) || {};
  const cm = (d && d.counter_metrics) || {};
  const nsh = (d && d.night_shift) || {};        // P1 — "works while you sleep"
  const pf = (d && d.proposal_funnel) || {};     // P1 — where proposals drop off
  const has = v => v !== null && v !== undefined;
  const n  = (v,suf='') => has(v) ? (v+suf) : '—';            // plain number
  const p1 = v => has(v) ? (Math.round(v)+'%') : '—';          // already 0–100
  const p100 = v => has(v) ? (Math.round(v*100)+'%') : '—';    // ratio 0–1 → %
  const budget = cm.interrupt_rate_per_day;
  const overBudget = has(budget) && budget > 4;                // MOONSHOT budget ≤4/day
  const statusLabel = st==='live' ? '7-day · live'
                     : st==='loading' ? 'loading…'
                     : st==='error' ? 'unavailable' : 'no data';
  return (
    <div style={{marginBottom:'var(--gap)'}}>
      <SubH>NORTH-STAR · weekly accepted actions / active user
        <span className="st" style={{marginLeft:8,color:'var(--ink-2)'}}>{statusLabel}</span></SubH>
      <div className="mem-grid">
        <div className="stat-card"><div className="sv">{n(ns.accepted_per_active_user)}</div><div className="sl">accepted / user · wk</div></div>
        <div className="stat-card"><div className="sv">{n(ns.total_accepted)}</div><div className="sl">total accepted</div></div>
        <div className="stat-card"><div className="sv">{n(ns.active_users)}</div><div className="sl">active users</div></div>
        <div className="stat-card"><div className="sv" style={overBudget?{color:'var(--red)'}:undefined}>{n(budget)}</div><div className="sl">interrupts / day {overBudget?'⚠':''}</div></div>
      </div>
      <div className="mem-grid" style={{marginTop:'var(--gap)'}}>
        <div className="stat-card"><div className="sv">{p100(cm.reject_rate)}</div><div className="sl">reject rate</div></div>
        <div className="stat-card"><div className="sv">{p1(cm.local_pct)}</div><div className="sl">% served local</div></div>
        <div className="stat-card"><div className="sv">{n(cm.p95_latency_ms,'ms')}</div><div className="sl">p95 turn latency</div></div>
        <div className="stat-card"><div className="sv">{has(ns.active_users)&&ns.active_users===0?'idle':n((d&&d.raw)?d.raw.decisions:undefined)}</div><div className="sl">decisions · window</div></div>
      </div>
      <SubH>PROACTIVE · works-while-you-sleep + proposal funnel</SubH>
      <div className="mem-grid">
        <div className="stat-card"><div className="sv">{n(nsh.done)}</div><div className="sl">done overnight</div></div>
        <div className="stat-card"><div className="sv">{p100(nsh.pct)}</div><div className="sl">night share</div></div>
        <div className="stat-card"><div className="sv">{p100(pf.surface_rate)}</div><div className="sl">surfaced / proposed</div></div>
        <div className="stat-card"><div className="sv">{p100(pf.accept_rate)}</div><div className="sl">accept rate</div></div>
      </div>
      <ActivationLine a={d && d.activation} />
      {has(d?.guardian) && (d.guardian.approved > 0 || d.guardian.denied > 0) && <div className="pol-note">
        The guardian model, not you, approved {n(d.guardian.approved)} of these actions and denied {n(d.guardian.denied)} more. Its denials are not in the reject rate.
      </div>}
    </div>
  );
}

// A metric the backend did not supply arrives as null. Render it "—", never as a
// number: OBSERVE's seed is a complete, plausible picture (91% success, 847
// interactions, 99.97% uptime, 0 errors), and every un-hydrated field used to fall
// back to it — under a green LIVE badge. `Math.round(null*100)` is 0, so a missing
// success rate would otherwise read as a confident 0%.
function _obs(v: any, suffix = ''){ return (v === null || v === undefined) ? '—' : `${v}${suffix}`; }
function _pct(v: any){ return (v === null || v === undefined) ? '—' : `${Math.round(v * 100)}%`; }

// List-shaped sections (traces/arena/by_agent) start each live cycle empty; a
// silent endpoint renders this, never the demo corpus rows.
function ObsEmpty({ what }: { what?: string }){
  return <div style={{ fontSize:'var(--n-fs-meta)', color:'var(--ink-2)', padding:'3px 0' }}>not connected{what ? ` · ${what}` : ''}</div>;
}

function ObserveMode({ t }){
  const O = V2.OBSERVE;
  const maxLat = O.by_agent.length ? Math.max(...O.by_agent.map(a=>a.v)) : 0;
  return (
    <PageSection title={t.observe} meta="north-star · traces · eval">
      <NorthStarMeter />
      <div className="mem-grid" style={{marginBottom:'var(--gap)'}}>
        <div className="stat-card"><div className="sv">{_pct(O.quality.success_rate)}</div><div className="sl">success rate</div></div>
        <div className="stat-card"><div className="sv">{_obs(O.quality.interactions)}</div><div className="sl">interactions</div></div>
        <div className="stat-card"><div className="sv">{_obs(O.bench.p50, 's')}</div><div className="sl">latency p50</div></div>
        <div className="stat-card"><div className="sv">{_obs(O.resilience.uptime)}</div><div className="sl">uptime</div></div>
      </div>
      <div className="obs-grid">
        <div>
          <SubH>RECENT TRACES</SubH>
          {O.traces.length ? O.traces.map((tr,i)=>(
            <div className="trace-row" key={i}>
              <div className="tr-top"><span className="tr-id">{tr.id}</span><span className="tr-q">{tr.query}</span><span className={'tr-status '+tr.status}>{tr.status}</span><span className="tr-tot">{tr.total}ms</span></div>
              <div className="tr-bar">
                {tr.stages.map((s,j)=><span key={j} className={'tr-seg seg-'+s.s} style={{flex:s.ms}} title={s.s+' '+s.ms+'ms'}></span>)}
              </div>
              <div className="tr-agents">{tr.agents.map(a=><span key={a} className="topic-pill"><Gl id={a} size={10}/>{a}</span>)}</div>
            </div>
          )) : <ObsEmpty what="no traces yet"/>}
          <SubH style={{marginTop:16}}>MODEL ARENA</SubH>
          {O.arena.length ? O.arena.map((m,i)=>(
            <div className={'arena-row'+(m.pick?' pick':'')} key={i}>
              <span className="arn">{m.model}{m.pick&&<span className="arpick">DEFAULT</span>}</span>
              <span className="arw">{m.wins}% wins</span><span className="arl">{m.latency}</span><span className="arc">{m.cost}</span>
            </div>
          )) : <ObsEmpty what="no arena runs"/>}
        </div>
        <div>
          <SubH>LATENCY BY AGENT</SubH>
          {O.by_agent.length ? O.by_agent.map((a,i)=>(
            <div className="meter" key={i}>
              <div className="ml"><span style={{display:'flex',gap:6,alignItems:'center'}}><Gl id={a.id} size={11}/>{a.id}</span><span>{a.v}s</span></div>
              <div className="mt"><div className="mf" style={{width:(a.v/maxLat*100)+'%'}}></div></div>
            </div>
          )) : <ObsEmpty what="no agent stats"/>}
          <SubH style={{marginTop:16}}>RESILIENCE</SubH>
          <div className="cap-row"><div className="cn">Network guard</div><span className="cap-tag allow">{_obs(O.resilience.ssrf_blocked)}</span></div>
          <div className="cap-row"><div className="cn">Errors · 24h</div><span className="cap-tag allow">{_obs(O.resilience.errors_24h)}</span></div>
          {/* DRA-47 residual — the counter behind this number is `guardrails.stats().redactions`,
              which increments once per redaction EVENT across every scanner: secrets and PII
              together. Labelling it "PII redactions" attributed a mixed total to one category,
              which is a smaller number claiming to be a different one. The label now says what
              is counted; `title` says what it is not (an all-time total — it is process-lifetime
              and resets on restart, as the payload's own note records). */}
          <div className="cap-row"><div className="cn" title="redaction events since this process started — secrets and PII together; resets on restart">Redactions · secrets + PII</div><span className="cap-tag gated">{_obs(O.resilience.redactions)}</span></div>
          <div className="cap-row"><div className="cn">Escalations</div><span className="cap-tag scoped">{_obs(O.quality.escalations)}</span></div>
        </div>
      </div>
    </PageSection>
  );
}

/* ============ INTEROP ============ */
/* H200 review — a live section whose source failed says so; an empty one says none. */
function Section({ off, n, children }: { off?: boolean; n: number; children?: any }){
  if (off) return <div className="iod" style={{padding:'6px 0'}}>not connected</div>;
  if (!n) return <div className="iod" style={{padding:'6px 0'}}>none</div>;
  return <>{children}</>;
}

function InteropMode({ t }){
  const N: any = V2.INTEROP;
  const off = N.unavailable || {};
  return (
    <PageSection title={t.interop} meta="A2A · MCP · widgets · webhooks">
      <div className="obs-grid">
        <div>
          <SubH>AGENT-TO-AGENT (A2A)</SubH>
          <Section off={off.a2a} n={N.a2a.length}>{N.a2a.map((a,i)=>(
            <div className="io-row" key={i}>
              <span className={'sdot '+(a.status==='connected'?'active':'idle')}></span>
              <div><div className="ion">{a.peer}</div><div className="iod">{a.protocol}</div></div>
              <div className="io-agents">{a.agents.map(x=><Gl key={x} id={x} size={12}/>)}</div>
              <span className={'io-status '+a.status}>{a.status}</span>
            </div>
          ))}</Section>
          {/* G9 — install from the catalog, sign in, connect: the console's MCP panel. */}
          <SubH style={{marginTop:16}}>MCP SERVERS <a href={appUrl('/v2/console/mcp')} aria-label="manage MCP servers" style={{marginLeft:8,fontSize:'var(--n-fs-meta)'}}>manage →</a></SubH>
          <Section off={off.mcp} n={N.mcp.length}>{N.mcp.map((m,i)=>(
            <div className="io-row" key={i}>
              <span className={'sdot '+(m.status==='up'?'active':m.status==='degraded'?'busy':'err')}></span>
              <div><div className="ion">{m.server}</div><div className="iod">{m.scope}</div></div>
              <span className="io-tools">{m.tools} tools</span>
              <span className={'io-status '+(m.status==='up'?'connected':'degraded')}>{m.status}</span>
            </div>
          ))}</Section>
        </div>
        <div>
          <SubH>WIDGETS</SubH>
          <Section off={off.widgets} n={N.widgets.length}>{N.widgets.map((w,i)=>(
            <div className="cap-row" key={i}><div><div className="cn">{w.name}</div><div className="cd">{w.surface}</div></div>
              <span className={'cap-tag '+(w.enabled?'allow':'scoped')}>{w.enabled?'LIVE':'OFF'}</span></div>
          ))}</Section>
          {N.unavailable && <SiteWidgets />}
          {/* H200 — create, switch and delete live in the console's Webhooks panel. */}
          <SubH style={{marginTop:16}}>WEBHOOKS <a href={appUrl('/v2/console/webhooks')} aria-label="manage webhooks" style={{marginLeft:8,fontSize:'var(--n-fs-meta)'}}>manage →</a></SubH>
          {!off.webhooks && N.receiver && N.receiver !== 'on' && (
            <div className="iod" data-testid="interop-receiver" style={{padding:'4px 0',color:'var(--amber)'}}>
              {N.receiver === 'off' ? 'receiver off: every delivery is refused' : 'receiver not read: deliveries may be refused'}
            </div>
          )}
          <Section off={off.webhooks} n={N.webhooks.length}>{N.webhooks.map((h,i)=>(
            <div className="io-row" key={i}>
              <span className={'io-dir '+h.dir}>{h.dir==='in'?'IN':'OUT'}</span>
              <div><div className="ion" style={{fontFamily:'var(--font-mono)',fontSize:'var(--n-fs-meta)'}}>{h.event}</div><div className="iod">{h.url}</div></div>
              <span className={'io-status '+(h.status==='active'?'connected':'degraded')}>{h.status}</span>
            </div>
          ))}</Section>
        </div>
      </div>
    </PageSection>
  );
}

export { AutonomyMode, BuildMode, ObserveMode, InteropMode };
