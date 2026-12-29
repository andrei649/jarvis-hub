import React, { useState as uS3, useEffect as uE3, useRef as uR3 } from 'react';
import { V2 } from './ui';
import { Icon as Ic3, ICONS as IK3, Glyph as Gl3, statusClass as sc3 } from './ui';
import { getChannelThread, queueChannelReply, togglePlugin, getEstopStatus, engageEstop, resumeEstop } from './api/actions';
import { RoomsPanel } from './gap';
import { ConfirmAction, RISK_TIER } from './confirm';
import { HermesRuntimePanel } from './hermes-runtime-panel';
import { LABEL } from './theme/type';
import { PageSection } from './pages/PageSection';
import { notDone } from './panel-kit';
import { show, showStamp } from './clock';

/* HUD v2 · MODES III — Comms, Admin. (Chat · distraction-free, ChatMode, was deleted at the Phase B
   cleanup: /v2/chat is home/ChatPage.tsx, the conversation register at full width.) */

function SubH3({ children, style }: { children?: any; style?: any }){ return <div className="sub-h" style={style}>{children}</div>; }

/* Honest empty state for ADMIN sections whose backend source did not answer
 * this cycle (keys/backups/channels/host have no seed fallback any more). */
function NotConnected({ what }: { what?: string }){
  return (
    <div style={{ fontSize:'var(--n-fs-meta)', color:'var(--ink-2)', padding:'3px 0' }}>
      not connected{what ? ` · ${what}` : ''}
    </div>
  );
}

/* ============ COMMS · unified inbox ============ */
/** The section body is a plain scroller, so the list and the reader get their own grid. */
function CommsGrid({ children }: { children: React.ReactNode }) {
  return <div className="comms-body">{children}</div>;
}

/** The characters of the last message the hub puts in its list (channel_inbox._PREVIEW). */
const PREVIEW_CHARS = 240;

/** What the owner's hook made of a message before Nerva took it (H080). */
const hookNote = (hook: { did: string; by: string; text: string }) => {
  const who = hook.by ? `Your hook “${hook.by}”` : 'A hook of yours';
  if (hook.did === 'rewritten') return `${who} changed this message. Nerva read: ${hook.text}`;
  return hook.did === 'dropped' ? `${who} dropped this message: Nerva did not read it.`
    : `${who} could not check this message, so Nerva did not read it.`;
};

/** One live thread: what was written to Nerva, what Nerva sent to the chat and the replies
    sent from this page, oldest first, with the newest message scrolled into view. `version`
    changes with every message stored, an answer included. */
function ThreadMessages({ threadId, version, from, preview }: { threadId: string; version: string; from: string; preview: string }){
  const [got,setGot]=uS3<any>(null);
  const [err,setErr]=uS3('');
  const [again,setAgain]=uS3(0);
  const box=uR3<HTMLDivElement>(null);
  uE3(()=>{
    let mine=true;                    // an answer that is no longer the one asked for is dropped
    getChannelThread(threadId).then((r)=>{
      if (!mine) return;
      if (!Array.isArray(r?.messages) || !r.messages.length) { setErr('the hub returned no messages'); return; }
      setErr('');
      setGot({ messages:r.messages, count:Number(r.thread?.count)||r.messages.length,
        group:String(r.thread?.reply?.chat_id ?? '').startsWith('-') });     // Telegram's group ids are negative
    }).catch((e)=>{ if (mine) setErr(notDone('the thread could not be read', e, { read:true })); });
    return ()=>{ mine=false; };
  },[threadId,version,again]);
  const messages = got?.messages || [];
  const last = messages[messages.length-1]?.id;
  uE3(()=>{
    const el=box.current, newest=el?.lastElementChild as HTMLElement | null;
    if (el && newest) el.scrollTop=newest.offsetTop-el.offsetTop;
  },[last]);
  return (<>
    {got ? (
      <div ref={box} role="region" aria-label={`conversation with ${from}`} tabIndex={0} style={{maxHeight:'50vh', overflowY:'auto', margin:'18px 0'}}>
        {messages.map((m)=>(
          <article key={m.id}>
            <div className="cr-from">{m.direction==='out' ? 'Nerva' : m.sender || from} · {show(m.ts*1000, { dateStyle:'medium', timeStyle:'short' })}</div>
            <div className="cr-body" style={{whiteSpace:'pre-wrap', overflowWrap:'anywhere', margin:'6px 0 18px'}}>{m.text}</div>
            {m.truncated && <div className="cr-from" style={{margin:'-12px 0 18px'}}>The end of this message was not kept: it is longer than the inbox stores.</div>}
            {m.hook && <div className="cr-from" style={{margin:'-12px 0 18px', whiteSpace:'pre-wrap', overflowWrap:'anywhere'}}>{hookNote(m.hook)}</div>}
            {m.unconfirmed && <div className="cr-from" style={{margin:'-12px 0 18px'}}>The channel did not confirm this answer: it may not have arrived, or not all of it.</div>}
          </article>
        ))}
      </div>
    ) : <div className="cr-body" style={{whiteSpace:'pre-wrap', overflowWrap:'anywhere'}}>{preview}</div>}
    {!got && !err && <div className="cr-from" role="status">reading the whole conversation…</div>}
    {err && (
      <div role="alert" className="cr-from" style={{color:'var(--red)', margin:'0 0 12px'}}>
        {got ? 'This conversation may be out of date' : preview.length>=PREVIEW_CHARS ? 'Only the start of the last message is shown' : 'Only the last message is shown'}: {err}.{' '}
        <button className="cr-btn" onClick={()=>setAgain(n=>n+1)}>Read again</button>
      </div>
    )}
    {got && (
      <div className="cr-from" style={{margin:'0 0 12px'}}>
        {got.count>messages.length && <>These are the last {messages.length} of {got.count} messages. </>}
        {messages.some((m)=>m.direction==='in' && m.answers_kept===false) && <>Some of these messages are from before Nerva's answers were kept here: an answer to them may be missing. </>}
        {got.group && <>This was written in a group: only what this sender wrote and the answers to it are listed. </>}
        <div>Not listed: approval requests with buttons, the reason asked for and given after a refusal,
          answers given by pressing a button, a picture, a place or a file sent without words that Nerva could not read,
          a /deny that was not accepted, a pairing link, an answer that was stopped while it was being written,
          and messages Nerva did not take because too many came at once. Nerva's short reply to some of these is
          listed on its own.</div>
      </div>
    )}
  </>);
}

function CommsMode({ t }){
  const C = V2.COMMS;
  const [filter,setFilter]=uS3('all');
  const [sel,setSel]=uS3(C.threads[0]?.id || '');
  const chIcon = ch => ch==='telegram'?'send':ch==='web'?'chat':'mic';
  const list = C.threads.filter(th=>filter==='all'||th.channel===filter);
  const active = C.threads.find(th=>th.id===sel) || list[0];
  const [reply,setReply]=uS3('');
  const [replyState,setReplyState]=uS3('');
  const activeAny = active as any;
  const activeThread = activeAny?.thread_id || activeAny?.id || '';
  const canReply = !!activeAny?.replyable && !!activeThread && ['telegram','web'].includes(activeAny.channel);
  uE3(()=>{ setReply(''); setReplyState(''); }, [activeThread]);
  const queueReply = () => {
    const text = reply.trim();
    if (!canReply || !text) return;
    setReplyState('queueing…');
    queueChannelReply(activeThread, text, active.agent || 'veronica')
      .then((r: any) => {
        setReply('');
        setReplyState(r?.queued ? 'queued for approval' : 'reply drafted');
      })
      .catch(() => setReplyState('queue failed'));
  };
  return (
    <PageSection title={t.inbox} meta={<>{C.threads.filter(x=>x.unread).length} unread</>}>
      <CommsGrid>
        <div className="comms-list">
          <div className="comms-filters">
            <button className={'cf'+(filter==='all'?' on':'')} onClick={()=>setFilter('all')}>{t.allChannels}</button>
            {C.channels.map(ch=>(
              <button key={ch.id} className={'cf'+(filter===ch.id?' on':'')} onClick={()=>setFilter(ch.id)}>{ch.label} · {ch.count}</button>
            ))}
          </div>
          {list.map(th=>(
            <div className={'comms-row'+(sel===th.id?' sel':'')+(th.unread?' unread':'')} key={th.id} onClick={()=>setSel(th.id)}>
              <span className="cm-ch"><Ic3 d={IK3[chIcon(th.channel)]} size={13}/></span>
              <div className="cm-mid">
                <div className="cm-top"><span className="cm-from">{th.from}</span><span className="cm-ts">{th.ts}</span></div>
                <div className="cm-subj">{th.subj}</div>
                <div className="cm-handled"><Gl3 id={th.agent} size={10}/>{th.agent}{(th as any).local&&<span className="cm-local">on-device</span>}{th.dir==='out'&&<span className="cm-out">outbound</span>}</div>
              </div>
              {th.unread && <span className="cm-dot"></span>}
            </div>
          ))}
        </div>
        <div className="comms-read">
          {active ? (<>
            <div className="cr-head"><span className="cr-ch"><Ic3 d={IK3[chIcon(active.channel)]} size={14}/>{active.channel}</span>
              <span className="cr-handled"><Gl3 id={active.agent} size={13}/>handled by {active.agent}</span></div>
            <div className="cr-subj">{active.subj}</div>
            <div className="cr-from">{active.from} · {active.ts}</div>
            {activeAny.thread_id
              ? <ThreadMessages key={activeAny.thread_id} threadId={activeAny.thread_id} version={activeAny.newest_id || active.ts} from={active.from} preview={active.preview}/>
              : <div className="cr-body">{active.preview}</div>}
            {canReply ? (
              <div className="cr-actions" style={{alignItems:'stretch', flexDirection:'column'}}>
                <textarea
                  value={reply}
                  onChange={e=>setReply(e.target.value)}
                  placeholder="Write a governed reply"
                  rows={3}
                  style={{width:'100%', resize:'vertical', background:'var(--surface)', color:'var(--ink)', border:'1px solid var(--panel-line)', borderRadius:4, padding:8, fontFamily:'var(--font-ui)', fontSize:'var(--n-fs-label)'}}
                />
                <div style={{display:'flex', gap:8, alignItems:'center'}}>
                  <button className="cr-btn primary" disabled={!reply.trim()} onClick={queueReply}>Queue reply</button>
                  {replyState && <span className="cr-from">{replyState}</span>}
                </div>
              </div>
            ) : (
              <div className="cr-actions">
                <button className="cr-btn primary" disabled title="not connected — no live channel thread id" style={{opacity:.5,cursor:'not-allowed'}}>Reply via {active.channel}</button>
              </div>
            )}
            <div className="cr-actions">
              <button className="cr-btn" disabled title="not available — a channel thread cannot be handed to another agent yet" style={{opacity:.5,cursor:'not-allowed'}}>Hand to agent</button>
              <button className="cr-btn" disabled title="not available — a channel thread cannot be archived yet" style={{opacity:.5,cursor:'not-allowed'}}>Archive</button>
            </div>
            <div style={{marginTop:'var(--gap)'}}>
              <div className="sub-h" style={{marginBottom:8}}>LIVE ROOMS · multi-agent messaging (real backend)</div>
              <RoomsPanel />
            </div>
          </>) : <div className="empty-note" style={{padding:16}}>No live comms threads yet</div>}
        </div>
      </CommsGrid>
    </PageSection>
  );
}

/* ============ ADMIN ============ */
/* Honesty badge (tranche 3b) — renders the backend /plugins `honesty` verdict so a
   mock/degraded plugin can't read as live in the registry. Green LIVE = real data /
   real actions now; amber NEEDS SETUP = running on a mock or not-connected fallback
   until the owner supplies the config named in the tooltip. Rows without a verdict
   (seeded demo plugins) stay unbadged. */
type Honesty = { status?: string; reason?: string; needs?: string[] } | null;
const HONESTY_CHIP: Record<string, { label: string; colour: string }> = {
  live:         { label: 'LIVE',        colour: 'var(--green)' },
  needs_config: { label: 'NEEDS SETUP', colour: 'var(--amber)' },
  // It could not start with this hub: nothing of it is offered, and the reason is in the tooltip.
  failed:       { label: 'FAILED',      colour: 'var(--red)' },
  // A plugin that exposes no configuration contract and declares no required config.
  // Deliberately NOT green: "I don't know" and "this returns real data" are different
  // claims, and the adversarial audit found the second being made on behalf of the first.
  unknown:      { label: 'UNKNOWN',     colour: 'var(--ink-2)' },
};
function HonestyBadge({ h }: { h?: Honesty }){
  const status = (h && h.status) || '';
  const chip = HONESTY_CHIP[status];
  if (!chip) return null;
  const needs = (h && h.needs) || [];
  const title = status === 'needs_config'
    ? 'mock/degraded until configured' + (needs.length ? ' — needs: ' + needs.join(', ') : '')
    : (h && h.reason) || chip.label.toLowerCase();
  return (
    <span
      title={title}
      style={{ ...LABEL, display:'inline-flex', alignItems:'center', gap:4, marginLeft:6,
        fontSize:'var(--n-fs-meta)', color:chip.colour,
        border:`1px solid ${chip.colour}`, borderRadius:3, padding:'0 4px', verticalAlign:'middle' }}
    >
      <span style={{ width:5, height:5, borderRadius:'50%', background:chip.colour }} />
      {chip.label}
    </span>
  );
}

/* Global emergency stop (ESTOP) — Admin control over GET/POST /api/ops/estop.
   NOT the Trust kill-switch: this pauses NEW autonomous work (heartbeats +
   autonomy ticks); owner chat keeps working and in-flight work is not killed.
   Engage is a two-step confirm (no window.confirm anywhere in the HUD); resume
   is single-click. State re-syncs from every server response — never optimistic,
   a pause control must not lie about whether it is holding. */
function EstopCard(){
  const [st,setSt]=uS3<{engaged:boolean; state:{reason:string|null; engaged_at:string|null}|null; other_stop?:string|null}|null>(null);
  const [err,setErr]=uS3(false);
  const [busy,setBusy]=uS3(false);
  const [reason,setReason]=uS3('');
  uE3(()=>{ let alive=true;
    getEstopStatus().then(r=>{
      if (!alive) return;
      if (r && typeof r.engaged === 'boolean') setSt(r);
      else setErr(true);
    }).catch(()=>{ if(alive) setErr(true); });
    return ()=>{ alive=false; };
  },[]);
  const engaged = !!st?.engaged;
  // This reports only the EstopCard request, not all Admin data refreshed by live.ts.
  const readiness = busy || (!err && st==null) ? 'pending' : err ? 'unavailable' : 'ready';
  // H168: the pause is the tier-1 two-step ConfirmAction; it stays open until the hub answers.
  const doEngage = () => {
    if (busy) return false;
    setBusy(true);
    return engageEstop(reason.trim()||undefined)
      .then(r=>{ setSt(r); setReason(''); })
      .catch(()=>{ setErr(true); return false; })
      .finally(()=>setBusy(false));
  };
  const doResume = () => {
    if (busy) return;
    setBusy(true);
    resumeEstop()
      .then(r=>setSt({engaged:r.engaged, state:null, other_stop:r.other_stop}))
      .catch(()=>setErr(true))
      .finally(()=>setBusy(false));
  };
  return (
    <div data-testid="estop-card" data-estop-readiness={readiness} aria-busy={readiness==='pending'} style={{border:'1px solid '+(engaged?'var(--red)':'var(--panel-line)'),borderRadius:4,padding:10,marginTop:8,background:'var(--surface-2)'}}>
      {err ? <NotConnected what="estop state unavailable"/> : st==null ? <NotConnected what="checking estop…"/> : engaged ? (<>
        <div style={{...LABEL,textTransform:'none',fontSize:'var(--n-fs-meta)',color:'var(--red)'}}>PAUSED · new autonomous work held</div>
        <div className="mdl-meta" style={{margin:'6px 0'}}>
          {st.state?.reason ? `reason: ${st.state.reason}` : 'no reason recorded'}
          {st.state?.engaged_at ? ` · since ${showStamp(st.state.engaged_at)}` : ''}
        </div>
        <button className="cr-btn primary" disabled={busy} onClick={doResume} title="lift the pause — autonomous dispatch resumes on the next tick">{busy?'resuming…':'Resume autonomy'}</button>
      </>) : (<>
        <div style={{...LABEL,textTransform:'none',fontSize:'var(--n-fs-meta)',color:'var(--green)'}}>RELEASED · autonomy running</div>
        <div className="mdl-meta" style={{margin:'6px 0'}}>pauses NEW heartbeats + autonomy ticks (resumable)</div>
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} block className="cr-btn" confirmClassName="cr-btn primary"
          label="Pause new autonomous work…" title="two-step: confirm on the next click"
          prompt={<div style={{...LABEL,textTransform:'none',fontSize:'var(--n-fs-meta)',color:'var(--amber)'}}>CONFIRM PAUSE — owner chat keeps working; in-flight work is not killed</div>}
          extra={<input value={reason} onChange={e=>setReason(e.target.value)} placeholder="reason (optional)"
            style={{width:'100%',margin:'6px 0',background:'var(--surface)',color:'var(--ink)',border:'1px solid var(--panel-line)',borderRadius:4,padding:6,fontFamily:'var(--font-ui)',fontSize:'var(--n-fs-meta)'}}/>}
          armedLabel={busy?'engaging…':'Confirm pause'} cancelLabel="Cancel" busy={busy} onConfirm={doEngage}/>
      </>)}
      {!err && st?.other_stop && <div className="mdl-meta" role="note" style={{marginTop:6,color:'var(--red)'}}>{st.other_stop}</div>}
    </div>
  );
}

function AdminMode({ t }){
  const A = V2.ADMIN;
  const [plugins,setPlugins]=uS3<Array<{ name: string; scope: string; net: string; on: boolean; id?: string; honesty?: Honesty; degraded?: boolean; degradedReason?: string; degradedNeeds?: string[]; waits?: boolean }>>(A.plugins);
  // Keep local plugin list in sync if live.ts swaps in the real registry after mount.
  uE3(() => { setPlugins(A.plugins); }, [A.plugins]);
  // REAL toggle: PUT /plugins/{id}/toggle flips enabled on the backend. The seeded
  // DEMO plugins carry no `id`, so those flip locally only (preview); real plugins
  // (id present) post and reconcile to the server's returned `enabled` (revert on fail).
  const onToggle = i => {
    const p = plugins[i];
    const next = !p.on;
    setPlugins(ps=>ps.map((x,j)=>j===i?{...x,on:next}:x)); // optimistic
    if (!p.id) return; // demo/seed row — no backend id, preview only
    togglePlugin(p.id)
      .then((r: any) => { if (r && typeof r.enabled === 'boolean') setPlugins(ps=>ps.map((x,j)=>j===i?{...x,on:r.enabled}:x)); })
      .catch(() => setPlugins(ps=>ps.map((x,j)=>j===i?{...x,on:!next}:x))); // revert on failure
  };
  return (
    <PageSection title={<>{t.admin} · Settings</>} meta={A.system ? `${A.system.host} · up ${A.system.uptime}` : 'not connected'}>
      <>
        <div className="admin-grid">
          <div>
            <SubH3>MODELS &amp; BACKENDS</SubH3>
            {A.models.map((m,i)=>(
              <div className="mdl-row" key={i}>
                <div><div className="mdl-name">{m.name}<span className={'mdl-type '+m.type}>{m.type}</span></div><div className="mdl-meta">{m.backend} · ctx {m.ctx} · {m.use}</div></div>
                <span className={'mdl-status '+(m.status==='loaded'?'on':'')}>{m.status}</span>
              </div>
            ))}
            <SubH3 style={{marginTop:16}}>API KEYS &amp; SECRETS</SubH3>
            {A.keys.length ? A.keys.map((k,i)=>(
              <div className="key-row" key={i}>
                <div>
                  <div className="key-name">
                    {k.name}
                    {k.deprecated && (
                      <span
                        className="plg-net"
                        data-deprecated-env={k.preferred || k.name}
                        style={{color:'var(--amber)',borderColor:'var(--amber)',marginLeft:6}}
                        title={k.preferred ? `Deprecated JARVIS_* spelling — rename to ${k.preferred}` : 'Deprecated JARVIS_* spelling'}
                      >
                        DEPRECATED → {k.preferred || 'NERVA_*'}
                      </span>
                    )}
                  </div>
                  <div className="key-mask">{k.masked}{'source' in k && k.source ? ` · ${String(k.source)}` : ''}</div>
                </div>
                <div className="key-right"><span className={'key-status '+(k.status==='valid'?'ok':'warn')}>{k.status}</span><span className="key-rot">{k.rotated}</span></div>
              </div>
            )) : <NotConnected what="no keys in env"/>}
            <SubH3 style={{marginTop:16}}>BACKUPS</SubH3>
            {A.backups.length ? A.backups.map((b,i)=>(
              <div className="cap-row" key={i}><div><div className="cn" style={{fontFamily:'var(--font-ui)'}}>{showStamp(b.ts)}</div><div className="cd">{b.size} · {b.target}</div></div><span className="cap-tag allow">✓ {b.status}</span></div>
            )) : <NotConnected what="no backup feed"/>}
            <SubH3 style={{marginTop:16}}>AUTONOMY PAUSE (ESTOP)</SubH3>
            <EstopCard/>
            <HermesRuntimePanel/>
          </div>
          <div>
            <SubH3>PLUGIN REGISTRY{plugins.length ? ` · ${plugins.filter(p=>p.on).length}/${plugins.length} enabled` : ''}{plugins.some(p=>p.honesty) ? ' · '+plugins.filter(p=>p.honesty && p.honesty.status==='live').length+' live' : ''}</SubH3>
            {plugins.length ? plugins.map((p,i)=>(
              <div className="plg-row" key={i}>
                <div><div className="plg-name">{p.name}
                  {p.degraded && <span className="plg-net" style={{color:'var(--amber)',borderColor:'var(--amber)',marginLeft:6}} title={(p.degradedReason||'returns mock data')+((p.degradedNeeds&&p.degradedNeeds.length)?' — needs: '+p.degradedNeeds.join(', '):'')}>MOCK</span>}
                  {p.waits && <a className="plg-net" href="/v2/console/extensions" style={{color:'var(--amber)',borderColor:'var(--amber)',marginLeft:6}} title="an update gave it permissions that you have not reviewed">REVIEW</a>}
                  <HonestyBadge h={p.honesty}/>
                </div><div className="plg-scope">{p.scope}<span className={'plg-net '+p.net}>{p.net}</span></div></div>
                <button className={'twk-mini '+(p.on?'on':'')} onClick={()=>onToggle(i)} title={p.id?(p.on?'disable plugin':'enable plugin'):'demo plugin — preview only'}><i></i></button>
              </div>
            )) : <NotConnected what="no plugin registry"/>}
            <SubH3 style={{marginTop:16}}>CHANNELS</SubH3>
            {A.channels.length ? A.channels.map((c,i)=>(
              <div className="cap-row" key={i}><div className="cn" style={{fontFamily:'var(--font-ui)'}}>{c.name}</div><span className="cap-tag allow">{c.status}</span></div>
            )) : <NotConnected what="no channel feed"/>}
            <SubH3 style={{marginTop:16}}>HOST</SubH3>
            {A.system ? (
              <div className="host-grid">
                {[['CPU',A.system.cpu],['RAM',A.system.ram],['GPU',A.system.gpu],['UPTIME',A.system.uptime]].map(([k,v])=>(
                  <div className="host-cell" key={k}><div className="hk">{k}</div><div className="hv">{v}</div></div>
                ))}
              </div>
            ) : <NotConnected what="host telemetry"/>}
          </div>
        </div>
      </>
    </PageSection>
  );
}

export { CommsMode, AdminMode };
