/* HUD v2 · NETWORK BRAIN — signature visualizer
   nodes orbit a core; collab edges; live packets; click=focus */
import React, { useState, useEffect, useRef, useMemo } from 'react';
import { modelNow } from './agent-readiness';
import { V2 } from './data';

// Bolt Optimization: Pre-generate constant hexagon path at module level
// to avoid function closure allocations and useMemo recalculation on every 60ms animation tick.
function buildHexPath(r: number): string {
  let p = '';
  for (let i = 0; i < 6; i++) {
    const a = (i * 60 - 90) * Math.PI / 180;
    p += (i ? 'L' : 'M') + Math.cos(a) * r + ',' + Math.sin(a) * r;
  }
  return p + 'Z';
}
const HEX_PATH_15 = buildHexPath(15);

function NetworkBrain({ agents, tasks = [], activeId, onSelect, focusId, setFocusId, motion, t }) {
  const W = 640, H = 460, CX = W/2, CY = H/2;
  const R_TASK = 250; // outer ring where per-agent task nodes sit (V1's task-fan)
  const [hover, setHover] = useState(null);
  const [tip, setTip] = useState(null);
  const [tick, setTick] = useState(0);

  // layout: 4 tiers on concentric rings
  const layout = useMemo(() => {
    const tiers: Record<string, any[]> = { CNS:[], BIZ:[], SEC:[], FND:[] };
    // v2 fix: the orchestrator (jarvis) IS the core — exclude it from the orbiting ring
    // so it isn't rendered twice (core + CNS node). Spokes/nodes skip ids absent from layout.
    // Bolt Optimization: Single-pass indexed loop avoids intermediate array allocations from .filter()
    for (let i = 0; i < agents.length; i++) {
      const a = agents[i];
      if (a.id !== 'jarvis') {
        (tiers[a.tier] || tiers.FND).push(a);
      }
    }
    const rings = { CNS:84, BIZ:150, SEC:150, FND:210 };
    const pos = {};
    // Bolt Optimization: Use indexed for-loops over tier arrays to avoid function closure allocations
    const cns = tiers.CNS, cnsLen = cns.length;
    for (let i = 0; i < cnsLen; i++) {
      const a = cns[i];
      const ang = (i * (360 / cnsLen) - 90) * Math.PI / 180;
      pos[a.id] = { x: CX + Math.cos(ang) * rings.CNS, y: CY + Math.sin(ang) * rings.CNS, a };
    }
    const biz = tiers.BIZ, bizLen = biz.length;
    for (let i = 0; i < bizLen; i++) {
      const a = biz[i];
      const ang = (150 + i * (120 / Math.max(1, bizLen - 1))) * Math.PI / 180;
      pos[a.id] = { x: CX + Math.cos(ang) * rings.BIZ, y: CY + Math.sin(ang) * rings.BIZ, a };
    }
    const sec = tiers.SEC, secLen = sec.length;
    for (let i = 0; i < secLen; i++) {
      const a = sec[i];
      const ang = (-30 + i * (120 / Math.max(1, secLen - 1))) * Math.PI / 180;
      pos[a.id] = { x: CX + Math.cos(ang) * rings.SEC, y: CY + Math.sin(ang) * rings.SEC, a };
    }
    const fnd = tiers.FND, fndLen = fnd.length;
    for (let i = 0; i < fndLen; i++) {
      const a = fnd[i];
      const ang = (60 + i * (360 / fndLen)) * Math.PI / 180;
      pos[a.id] = { x: CX + Math.cos(ang) * rings.FND, y: CY + Math.sin(ang) * rings.FND, a };
    }
    return pos;
  }, [agents]);

  // Bolt Optimization: Precompute control points (cx, cy) and endpoints (px, py, qx, qy) on links
  // so the 60ms animation loop avoids recalculating quadratic bezier control points every frame.
  const COLLAB = (V2 && V2.COLLAB) || [];
  const links = useMemo(() => {
    // Bolt Optimization: Single pass filtering + mapping without intermediate array allocations
    const res = [];
    for (let i = 0; i < COLLAB.length; i++) {
      const [a, b] = COLLAB[i];
      const p = layout[a], q = layout[b];
      if (p && q) {
        const mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2;
        const cx = mx + (CX - mx) * 0.32, cy = my + (CY - my) * 0.32;
        res.push({ a, b, px: p.x, py: p.y, qx: q.x, qy: q.y, cx, cy, d: `M${p.x},${p.y} Q${cx},${cy} ${q.x},${q.y}` });
      }
    }
    return res;
  }, [layout]);

  // packet animation tick
  useEffect(() => {
    if (motion === 'calm') return;
    const i = setInterval(() => setTick(x => x+1), 60);
    return () => clearInterval(i);
  }, [motion]);

  // Bolt Optimization: Single pass activeSet construction avoids intermediate array allocations from .filter().map()
  const livePackets = useMemo(() => {
    const activeSet = new Set<string>();
    for (let i = 0; i < agents.length; i++) {
      const st = agents[i].status;
      if (st === 'active' || st === 'busy') activeSet.add(agents[i].id);
    }
    const res = [];
    for (let i = 0; i < links.length; i++) {
      const l = links[i];
      if (activeSet.has(l.a) || activeSet.has(l.b)) {
        res.push(l);
        if (res.length === 6) break;
      }
    }
    return res;
  }, [links, agents]);

  const focused = focusId;
  const neighbors = useMemo(() => {
    if (!focused) return null;
    const set = new Set([focused]);
    for (let i = 0; i < links.length; i++) {
      const l = links[i];
      if (l.a === focused) set.add(l.b);
      else if (l.b === focused) set.add(l.a);
    }
    return set;
  }, [focused, links]);

  const dimNode = id => focused && neighbors && !neighbors.has(id);
  const dimLink = l => focused && !(l.a===focused || l.b===focused);

  // ── Task-fan (V1 parity) — real autonomy tasks from /tasks, grouped by owner.
  // Each task gets an outer-ring node near its owning agent; on focus they fan out
  // around the focused agent. Owners absent from the layout (or 'jarvis' → core) are
  // skipped so we never draw a node off the ring. Empty /tasks → no fan (honest).
  const positionedTasks = useMemo(() => {
    const byOwner: Record<string, any[]> = {};
    const taskList = tasks || [];
    for (let i = 0; i < taskList.length; i++) {
      const tk = taskList[i];
      const o = tk.owner || tk.agent_id || 'jarvis';
      (byOwner[o] ||= []).push(tk);
    }
    const out = [];
    const owners = Object.keys(byOwner);
    for (let k = 0; k < owners.length; k++) {
      const owner = owners[k];
      const p = layout[owner];
      if (!p) continue; // owner not on the ring (e.g. jarvis core) → skip
      const list = byOwner[owner];
      const n = list.length;
      const base = Math.atan2(p.y - CY, p.x - CX);
      for (let i = 0; i < n; i++) {
        const tk = list[i];
        const offset = n === 1 ? 0 : (i - (n - 1) / 2) * 0.18;
        const ang = base + offset;
        out.push({
          ...tk, owner, idx: i,
          x: CX + Math.cos(ang) * R_TASK, y: CY + Math.sin(ang) * R_TASK,
          ox: p.x, oy: p.y,
        });
      }
    }
    return out;
  }, [tasks, layout]);

  // When an agent is focused, fan its tasks around it (closer arc) for legibility.
  // Bolt Optimization: Single-pass indexed loop avoids intermediate array allocations from .filter().map()
  const focusedTaskPos = useMemo(() => {
    if (!focused || !layout[focused]) return [];
    const p = layout[focused];
    const dir = Math.atan2(p.y - CY, p.x - CX);
    let n = 0;
    const numTasks = positionedTasks.length;
    for (let i = 0; i < numTasks; i++) {
      if (positionedTasks[i].owner === focused) n++;
    }
    if (n === 0) return [];
    const span = Math.PI * 0.55; const R = 84;
    const res = [];
    let idx = 0;
    for (let i = 0; i < numTasks; i++) {
      const tk = positionedTasks[i];
      if (tk.owner === focused) {
        const frac = n === 1 ? 0.5 : idx / (n - 1);
        const a = dir + (frac - 0.5) * span;
        res.push({ ...tk, x: p.x + Math.cos(a) * R, y: p.y + Math.sin(a) * R });
        idx++;
      }
    }
    return res;
  }, [focused, positionedTasks, layout]);
  const drawTasks = focused ? focusedTaskPos : positionedTasks;
  const taskColor = s => (s==='running'||s==='active') ? 'var(--accent)' : (s==='blocked'||s==='held'||s==='pending') ? 'var(--amber)' : (s==='error'||s==='failed'||s==='denied') ? 'var(--red)' : 'var(--ink-3)';

  // Bolt Optimization: Memoize agent status counts to avoid scanning agents array twice on every frame
  const { activeCount, busyCount } = useMemo(() => {
    let active = 0, busy = 0;
    for (let i = 0; i < agents.length; i++) {
      if (agents[i].status === 'active') active++;
      else if (agents[i].status === 'busy') busy++;
    }
    return { activeCount: active, busyCount: busy };
  }, [agents]);

  return (
    <div className="net-wrap">
      <svg className="net-svg" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet"
        onMouseLeave={()=>{setHover(null);setTip(null);}}>
        <defs>
          <radialGradient id="coreglow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity=".55"/>
            <stop offset="60%" stopColor="var(--accent)" stopOpacity=".08"/>
            <stop offset="100%" stopColor="var(--accent)" stopOpacity="0"/>
          </radialGradient>
        </defs>

        {/* rings */}
        {[84,150,210].map(r=>(
          <circle key={r} cx={CX} cy={CY} r={r} fill="none" stroke="var(--panel-line)" strokeWidth=".6" strokeDasharray="1 5"/>
        ))}

        {/* collab links */}
        <g>
          {links.map((l,i)=>(
            <path key={i} d={l.d} className={'net-collab'+(dimLink(l)?' net-dim':'')}/>
          ))}
        </g>

        {/* core glow */}
        <circle cx={CX} cy={CY} r="70" fill="url(#coreglow)" className={focused?'net-dim':''}/>

        {/* spokes from core to CNS + active */}
        <g>
          {agents.map(a=>{
            const p=layout[a.id]; if(!p) return null;
            const isActive = a.status==='active'||a.status==='busy';
            if(a.tier!=='CNS' && !isActive) return null;
            return <line key={a.id} x1={CX} y1={CY} x2={p.x} y2={p.y}
              className={'net-edge'+(isActive&&motion!=='calm'?' flow-edge':'')+(dimNode(a.id)?' net-dim':'')}
              strokeWidth={a.tier==='CNS'?.9:.6} opacity={a.tier==='CNS'?.5:.32}/>;
          })}
        </g>

        {/* live packets */}
        {motion!=='calm' && livePackets.map((l,i)=>{
          const prog = ((tick*1.4 + i*22) % 100)/100;
          // approximate point on quadratic bezier using precalculated control point & endpoints
          const u=1-prog;
          const x=u*u*l.px+2*u*prog*l.cx+prog*prog*l.qx;
          const y=u*u*l.py+2*u*prog*l.cy+prog*prog*l.qy;
          return <circle key={i} className={'pkt'+(dimLink(l)?' net-dim':'')} cx={x} cy={y} r="1.8" opacity={Math.sin(prog*Math.PI)}/>;
        })}

        {/* TASK-FAN — real /tasks per owner (V1 parity). Spoke from owner → task node. */}
        {drawTasks.length>0 && (
          <g className={focused?'':''}>
            {drawTasks.map((tk,i)=>{
              const dim = focused && tk.owner!==focused;
              const ox = focused ? layout[focused].x : tk.ox;
              const oy = focused ? layout[focused].y : tk.oy;
              return (
                <g key={'task'+i} className={dim?'net-dim':''}>
                  <line x1={ox} y1={oy} x2={tk.x} y2={tk.y} stroke="var(--panel-line)" strokeWidth=".5" opacity=".5"/>
                  <circle cx={tk.x} cy={tk.y} r={focused?4:2.6} fill="var(--void-2)" stroke={taskColor(tk.state||tk.status)} strokeWidth="1.1"/>
                  {focused && <text x={tk.x} y={tk.y-7} textAnchor="middle" className="net-label" style={{fontSize:'var(--n-fs-meta)'}}>{String(tk.label||tk.title||tk.kind||'task').slice(0,18)}</text>}
                </g>
              );
            })}
          </g>
        )}

        {/* CORE */}
        <g className="net-core" onClick={()=>setFocusId(null)} style={{cursor:focused?'pointer':'default'}}>
          <circle cx={CX} cy={CY} r="30" fill="var(--void-2)" stroke="var(--accent)" strokeWidth="1.4"/>
          <circle className="ambient-anim" cx={CX} cy={CY} r="30" fill="none" stroke="var(--accent)" strokeWidth=".6" opacity=".4"
            strokeDasharray="3 4" style={{transformOrigin:`${CX}px ${CY}px`, animation:motion==='calm'?'none':'spin 30s linear infinite'}}/>
          <path d={(V2.GLYPHS.jarvis)} transform={`translate(${CX},${CY}) scale(1.5)`} className="net-glyph" stroke="var(--accent-light)"/>
          <text className="net-core-label" x={CX} y={CY+46} textAnchor="middle" style={{fontSize:'var(--n-fs-meta)'}}>NERVA · CORE</text>
        </g>

        {/* NODES */}
        {agents.map(a=>{
          const p=layout[a.id]; if(!p) return null;
          const cls = ['net-node', a.status==='active'?'active':'', a.status==='busy'?'busy':'', dimNode(a.id)?'net-dim':''].join(' ');
          return (
            <g key={a.id} className={cls} transform={`translate(${p.x},${p.y})`}
              onClick={()=>{ onSelect(a.id); setFocusId(focused===a.id?null:a.id); }}
              onMouseEnter={()=>{ setHover(a.id); setTip({a, x:p.x, y:p.y}); }}>
              <path className="net-hex" d={HEX_PATH_15}/>
              <path className="net-glyph" d={V2.glyphFor(a.id)} transform="scale(.9)"
                stroke={a.status==='active'||activeId===a.id?'var(--accent-light)':a.status==='busy'?'var(--amber)':'var(--ink-3)'}/>
              {(a.status==='active') && <circle r="20" fill="none" stroke="var(--accent)" strokeWidth=".7" opacity=".4" className="ambient-anim" style={{animation:motion==='calm'?'none':'pulse-green 2.6s infinite'}}/>}
              <text className="net-label" y="26" textAnchor="middle">{a.name.toUpperCase()}</text>
            </g>
          );
        })}
      </svg>

      <div className="net-overlay">
        <div className="ol">{t.network} · <b>{agents.length}</b> {t.agents.toLowerCase()}</div>
        <div className="ol"><b>{activeCount}</b> active · <b>{busyCount}</b> busy{positionedTasks.length>0?<> · <b>{positionedTasks.length}</b> tasks</>:null}</div>
      </div>
      {tip && (
        <div className="net-tip" style={tipPos(tip)}>
          <div className="nt-name">{tip.a.name}</div>
          <div className="nt-role">{tip.a.role} · {tip.a.tier}</div>
          <div className="nt-task">{tip.a.status==='active'?'● processing':tip.a.status==='busy'?'◐ working':'○ idle'} · {modelNow(tip.a) || '—'}</div>
        </div>
      )}
      <div className="net-hint">{t.focusHint}</div>
    </div>
  );
}
function tipPos(tip){
  const W=640,H=460;
  const left = (tip.x/W)*100, top=(tip.y/H)*100;
  return { left:`calc(${left}% + 14px)`, top:`calc(${top}% - 10px)`, transform: left>60?'translateX(-110%)':'none' };
}
export { NetworkBrain };
