import React, { useState } from 'react';
import { inpS } from '../panel-kit';
import { inTwo } from '../page-lang';
import { defineCatalog, defineStrings, pick } from '../frame/strings';

const REASONING_EFFORTS = ['none','minimal','low','medium','high','xhigh','max','ultra'] as const;
export type JobOptions = { repeat?: number | null; deliver?: string[]; model?: string; provider?: string; script?: string; no_agent?: boolean; workdir?: string; enabled_toolsets?: string[] | null; reasoning_effort?: typeof REASONING_EFFORTS[number] };
export type JobToolset = {id:string;tools:string[];available:boolean};
export type JobTarget = {id:string;label:string;ready:boolean;reason?:string|null};
const MAX_TARGETS = 8;
/** The two routing words (H455). The hub names them in English, like every reason it gives. */
const ROUTES_RO: Record<string, [string, string]> = {
  origin: ['Conversația care a cerut', 'Conversația Telegram din care ai programat jobul. Dacă jobul a fost creat în altă parte sau conversația nu poate fi folosită, rezultatul ajunge în canalul principal.'],
  all: ['Toate canalele conectate', 'Fiecare canal care poate primi când rulează jobul. Conversațiile numite cu # nu sunt incluse.'],
};

const ACTION_KINDS = defineStrings({
  en: {remind:'remind', ask:'ask', brief:'brief', task:'task'},
  ro: {remind:'memento', ask:'întreabă un agent', brief:'rezumat', task:'sarcină cu aprobare'},
});

const DAY_NAMES = defineCatalog({
  en: ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'],
  ro: ['Duminică','Luni','Marți','Miercuri','Joi','Vineri','Sâmbătă'],
});

export function ScheduleBuilder({ onChange, ro = false }: { onChange: (value: string) => void; ro?: boolean }) {
  const t = inTwo(ro);
  const [mode, setMode] = useState('daily');
  const [time, setTime] = useState('09:00');
  const [day, setDay] = useState('1');
  const [interval, setInterval] = useState('30');
  function update(m: string, t: string, d: string, i: string) {
    const [h, minute] = t.split(':').map(Number);
    if (m === 'interval') onChange(`*/${i} * * * *`);
    else if (Number.isFinite(h) && Number.isFinite(minute)) onChange(`${minute} ${h} * * ${m === 'weekdays' ? '1-5' : m === 'weekly' ? d : '*'}`);
  }
  return <fieldset style={{ border: '1px solid var(--panel-line)', display: 'flex', gap: 8, flexWrap: 'wrap' }}>
    <legend>{t('Visual schedule (hub timezone)', 'Alege programul (fusul orar al hub-ului)')}</legend>
    <select aria-label="schedule mode" style={inpS} value={mode} onChange={e => { setMode(e.target.value); update(e.target.value,time,day,interval); }}>
      <option value="daily">{t('Daily', 'Zilnic')}</option><option value="weekdays">{t('Weekdays', 'De luni până vineri')}</option><option value="weekly">{t('Weekly', 'Săptămânal')}</option><option value="interval">{t('Every few minutes', 'La câteva minute')}</option>
    </select>
    {mode !== 'interval' && <input aria-label="schedule time" type="time" style={inpS} value={time} onChange={e => { setTime(e.target.value); update(mode,e.target.value,day,interval); }} />}
    {mode === 'weekly' && <select aria-label="schedule day" style={inpS} value={day} onChange={e => { setDay(e.target.value); update(mode,time,e.target.value,interval); }}>
      {pick(DAY_NAMES, ro ? 'ro' : 'en').map((name,i) => <option key={i} value={i}>{name}</option>)}
    </select>}
    {mode === 'interval' && <select aria-label="schedule interval" style={inpS} value={interval} onChange={e => { setInterval(e.target.value); update(mode,time,day,e.target.value); }}>
      {[5,10,15,20,30].map(n=><option key={n} value={n}>{n}{t(' minutes', n >= 20 ? ' de minute' : ' minute')}</option>)}
    </select>}
    <button className="tool-btn" type="button" onClick={()=>update(mode,time,day,interval)}>{t('use schedule', 'folosește programul')}</button>
  </fieldset>;
}

/** "Deliver to": where a job's result goes. Default (no list), run history only (an empty list)
 *  and chosen channels are three different saved values, and unticking never turns one into another. */
/** Where a job without chosen channels sends its result: the channel its reminder names, else Telegram. */
export function defaultTarget(action: string): string {
  try {
    const {type,channel} = JSON.parse(action) ?? {};
    return (type==='remind' && typeof channel==='string' && channel.trim().toLowerCase()) || 'telegram';
  } catch {return 'telegram';}
}

function DeliverTo({value,onChange,targets,home,ro}: {value:JobOptions;onChange:(v:JobOptions)=>void;targets:JobTarget[];home:string;ro:boolean}) {
  const label = (en: string, romanian: string) => ro ? romanian : en;
  const [picking,setPicking] = useState(false);
  // A saved name stays on the list after it is unticked, so one wrong click can be undone.
  const [saved] = useState(() => value.deliver ?? []);
  const ticked = value.deliver ?? [];
  const mode = value.deliver === undefined ? 'default' : ticked.length || picking ? 'channels' : 'history';
  const known = targets.map(row=>ro && ROUTES_RO[row.id] ? {...row,label:ROUTES_RO[row.id]![0],reason:row.ready ? ROUTES_RO[row.id]![1] : row.reason} : row);
  const rows = [...known, ...[...new Set([...saved, ...ticked])].filter(id=>!targets.some(row=>row.id===id))
    .map(id=>({id,label:id,ready:false,reason:targets.length?label('Not connected.','Neconectat.'):label('Not checked yet.','Neverificat încă.')}))];
  const owner = targets.find(row=>row.id===home)
    ?? (home==='telegram' || !targets.length ? undefined : {id:home,label:home,ready:false,reason:label('Not connected.','Neconectat.')});
  const deliver = (next?: string[]) => {const options={...value};if(next) options.deliver=next;else delete options.deliver;onChange(options);};
  return <>
    <label>{label('Delivery','Livrare')} <select aria-label="delivery mode" style={inpS} value={mode} onChange={e=>{
      setPicking(e.target.value==='channels');
      if(e.target.value==='default') deliver();
      else deliver(e.target.value==='channels' && (!owner || owner.ready) ? [home] : []);
    }}><option value="default">{home==='telegram' ? label('Default owner channel','Canalul implicit al proprietarului') : `${label('Channel named in the reminder','Canalul numit în memento')}: ${owner?.label ?? home}`}</option><option value="history">{label('Run history only','Doar istoricul rulărilor')}</option><option value="channels">{label('Chosen channels','Canale alese')}</option></select></label>
    {mode==='default' && owner && !owner.ready && <small role="status">{owner.label} {label('cannot receive results now','nu poate primi rezultate acum')}: {owner.reason}</small>}
    {mode==='channels' && <fieldset style={{border:'1px solid var(--panel-line)'}}>
      <legend>{label('Deliver to','Livrează către')}</legend>
      {rows.map(row=>{const on=ticked.includes(row.id);return <label key={row.id} style={{display:'block'}}>
        <input type="checkbox" aria-label={`${label('deliver to','livrează către')} ${row.label}`} checked={on}
          disabled={!on && ((!row.ready && !saved.includes(row.id)) || ticked.length>=MAX_TARGETS)}
          onChange={e=>{setPicking(true);deliver(e.target.checked?[...ticked,row.id]:ticked.filter(id=>id!==row.id));}}/> {row.label}
        {!row.ready && ` (${label('unavailable','indisponibil')})`}{row.reason && <small> {row.reason}</small>}
      </label>;})}
      {!ticked.length && <small role="status">{label('Nothing is ticked: the result stays in run history.','Nimic bifat: rezultatul rămâne în istoricul rulărilor.')}</small>}
    </fieldset>}
  </>;
}

export function OptionsEditor({value,onChange,toolsets=[],targets=[],home='telegram',ro=false}: {value:JobOptions;onChange:(v:JobOptions)=>void;toolsets?:JobToolset[];targets?:JobTarget[];home?:string;ro?:boolean}) {
  const t = inTwo(ro);
  const [selecting,setSelecting] = useState(false);
  const toolMode = value.enabled_toolsets == null ? 'default' : value.enabled_toolsets.length || selecting ? 'selected' : 'none';
  const choices = [...toolsets, ...(value.enabled_toolsets ?? []).filter(id=>!toolsets.some(row=>row.id===id)).map(id=>({id,tools:[],available:false}))];
  return <fieldset style={{border:'1px solid var(--panel-line)',display:'grid',gap:6}}>
    <legend>{t('Advanced', 'Avansat')}</legend>
    <label>{t('Python script (ask jobs)', 'Script Python (sarcini de tip ask)')}<input aria-label="job script" style={inpS} value={value.script ?? ''} onChange={e=>{const next={...value};if(e.target.value)next.script=e.target.value;else {delete next.script;delete next.no_agent;delete next.workdir;}onChange(next);}}/></label>
    <label><input type="checkbox" aria-label="skip model" checked={value.no_agent === true} onChange={e=>{const next={...value,no_agent:e.target.checked};if(e.target.checked){delete next.enabled_toolsets;delete next.reasoning_effort;delete next.model;delete next.provider;}else delete next.workdir;onChange(next);}}/> {t('Skip model; deliver script output', 'Fără model; livrează ce scrie scriptul')}</label>
    {value.script && value.no_agent === true && <label>{t('Workdir (optional)', 'Dosar de lucru (opțional)')}<input aria-label="job workdir" maxLength={1024} style={inpS} value={value.workdir ?? ''} onChange={e=>{const next={...value};if(e.target.value)next.workdir=e.target.value;else delete next.workdir;onChange(next);}}/><small>{t('Existing absolute directory inside configured terminal roots. Each run still needs approval. Applies only to the script subprocess; grants no model workspace access.', 'Un dosar existent, cu calea completă, din rădăcinile permise terminalului. Fiecare rulare cere în continuare aprobare. Este valabil doar pentru script; nu îi dă modelului acces la dosar.')}</small></label>}

    <label>{t('Toolsets (model-bearing ask only)', 'Grupuri de instrumente (doar ask cu model)')}<select aria-label="job toolsets mode" style={inpS} value={toolMode} disabled={value.no_agent === true} onChange={e=>{
      const next={...value}; setSelecting(e.target.value==='selected');
      if(e.target.value==='default') delete next.enabled_toolsets; else next.enabled_toolsets=[];
      onChange(next);
    }}><option value="default">{t('Cron policy, else installed tools', 'Regula pentru cron, altfel instrumentele instalate')}</option><option value="none">{t('No tools', 'Fără instrumente')}</option><option value="selected">{t('Selected installed groups', 'Grupuri instalate, alese')}</option></select></label>
    {toolMode==='selected' && <div>{choices.length===0 && <small>{t('No installed catalog loaded. Use doctor to inspect availability.', 'Lista instrumentelor instalate nu s-a încărcat. Apasă „verificare” ca să vezi ce este disponibil.')}</small>}{choices.map(row=><label key={row.id} style={{display:'block'}}><input type="checkbox" aria-label={`toolset ${row.id}`} checked={value.enabled_toolsets?.includes(row.id) ?? false} disabled={value.no_agent === true || (!row.available && !value.enabled_toolsets?.includes(row.id))} onChange={e=>onChange({...value,enabled_toolsets:e.target.checked?[...(value.enabled_toolsets??[]),row.id]:(value.enabled_toolsets??[]).filter(id=>id!==row.id)})}/>{row.id}{!row.available?` (${t('unavailable', 'indisponibil')})`:''}{row.tools.length?` · ${row.tools.join(', ')}`:''}</label>)}</div>}
    <small>{t('Default uses the configured cron groups, then all installed tools when no cron groups are set. Selected groups only restrict tools; operator-disabled groups, live-human exclusions, posture and approvals still apply. Empty selection means no tools. Code execution is a separate group; dynamic plugin groups are not selectable. Clear this option for non-model actions.', 'Implicit se folosesc grupurile configurate pentru cron, iar dacă nu există, toate instrumentele instalate. Grupurile alese doar restrâng instrumentele; grupurile oprite de operator, cele care cer un om prezent, postura și aprobările rămân valabile. O alegere goală înseamnă fără instrumente. Execuția de cod este un grup separat; grupurile dinamice ale plugin-urilor nu pot fi alese. Lasă opțiunea goală pentru acțiuni fără model.')}</small>

    <label>{t('Reasoning effort (model-bearing ask only)', 'Efort de gândire (doar ask cu model)')}<select aria-label="job reasoning effort" style={inpS} value={value.reasoning_effort ?? ''} disabled={value.no_agent === true} onChange={e=>{const next={...value};if(e.target.value)next.reasoning_effort=e.target.value as JobOptions['reasoning_effort'];else delete next.reasoning_effort;onChange(next);}}>
      <option value="">{t('Existing model setting', 'Setarea actuală a modelului')}</option>{REASONING_EFFORTS.map(level=><option key={level} value={level}>{level}</option>)}
    </select></label>
    <small>{t('An explicit effort overrides the global and model defaults for this job. The selected model may support a weaker level or refuse the pin; local routes without a verified effort control refuse a pin.', 'Un efort ales aici înlocuiește, pentru această sarcină, valorile implicite globale și ale modelului. Modelul ales poate avea un nivel mai slab sau îl poate refuza; rutele locale fără un control verificat al efortului refuză.')}</small>

    <label>{t('Model pin (ask jobs)', 'Model fix (sarcini de tip ask)')}<input aria-label="job model" style={inpS} maxLength={256} value={value.model ?? ''} disabled={value.no_agent === true} onChange={e=>{const next={...value};if(e.target.value) next.model=e.target.value;else delete next.model;onChange(next);}}/></label>
    <label>{t('Provider pin (ask jobs)', 'Furnizor fix (sarcini de tip ask)')}<select aria-label="job provider" style={inpS} value={value.provider ?? ''} disabled={value.no_agent === true} onChange={e=>{const next={...value};if(e.target.value) next.provider=e.target.value;else delete next.provider;onChange(next);}}>
      <option value="">{t('Existing routing', 'Rutarea actuală')}</option>{['lm-studio','ollama','gemini','anthropic','openrouter','openai-compatible'].map(p=><option key={p} value={p}>{p}</option>)}
    </select></label>
    <small>{t('Pins require a configured, policy-permitted adapter. Cloud pins must match the existing route; unavailable pins fail instead of falling back. Changing local models requires loaded context metadata; other model changes require a known window. The current default retains its existing window estimate. Completion is capped at 25% of the resolved window. Pinned jobs retain recent conversation and agent context, use deterministic history compression, and omit embedding-based long-term recall.', 'Un model fix cere un adaptor configurat și permis de reguli. Un model din cloud trebuie să fie cel al rutei actuale; dacă nu este disponibil, sarcina eșuează, nu trece pe altul. Schimbarea modelului local cere datele de context încărcate; celelalte cer o fereastră cunoscută. Modelul implicit își păstrează estimarea ferestrei. Răspunsul are cel mult 25% din fereastră. O sarcină cu model fix păstrează conversația recentă și contextul agentului, comprimă istoricul determinist și nu caută în memoria de lungă durată.')}</small>
    <label>{t('Maximum attempts (blank = unlimited)', 'Număr maxim de rulări (gol = nelimitat)')}<input aria-label="maximum attempts" type="number" min="1" max="10000" style={inpS} value={value.repeat ?? ''} onChange={e=>onChange({...value,repeat:e.target.value ? Number(e.target.value):null})}/></label>
    <DeliverTo value={value} onChange={onChange} targets={targets} home={home} ro={ro}/>
    <small>{t('Attempts include failures. Delivery keeps quiet hours and interrupt limits. Channels must already be configured for the owner.', 'Rulările eșuate se numără și ele. Livrarea respectă orele de liniște și limita de întreruperi. Canalele trebuie să fie deja configurate pentru proprietar.')}</small>
  </fieldset>;
}

export function JobBuilder({onSave,toolsets=[],targets=[],ro=false,busy=false}: {onSave:(body:Record<string,unknown>)=>void;toolsets?:JobToolset[];targets?:JobTarget[];ro?:boolean;busy?:boolean}) {
  const t = inTwo(ro);
  const [name,setName]=useState(''); const [when,setWhen]=useState('0 9 * * *');
  const [kind,setKind]=useState('remind'); const [text,setText]=useState('');
  const [agent,setAgent]=useState('jarvis'); const [brief,setBrief]=useState('morning');
  const [taskKind,setTaskKind]=useState(''); const [payload,setPayload]=useState('{}');
  const [tier,setTier]=useState(3); const [options,setOptions]=useState<JobOptions>({});
  const [error,setError]=useState('');
  const [mediaIds,setMediaIds]=useState('');
  const save=()=>{try {
    const action=kind==='remind'?{type:kind,message:text}:kind==='ask'?{type:kind,prompt:text,agent,deliver:true}:kind==='brief'?{type:kind,kind:brief}:{type:kind,kind:taskKind,title:text,payload:JSON.parse(payload),risk_tier:tier};
    if(kind==='remind' && mediaIds.trim()) {
      const ids=mediaIds.split(/[\s,]+/).filter(Boolean);
      if(ids.length>8 || new Set(ids).size!==ids.length || ids.some(id=>!/^(ba-[a-f0-9]{32}|md-[a-f0-9]{12}|[a-f0-9]{32})$/.test(id))) throw new Error(t('Use 1–8 unique opaque media IDs', 'Folosește între 1 și 8 ID-uri media diferite'));
      Object.assign(action,{media_ids:ids});
    }
    if(!name.trim()) throw new Error(t('A job needs a name', 'Sarcina are nevoie de un nume'));
    setError(''); onSave({name:name.trim(),schedule_text:when,action,options});
  } catch(e) {setError(ro && e instanceof Error ? e.message : String(e));}};
  return <div style={{display:'grid',gap:8,marginTop:8}}>
    <label>{t('Name', 'Nume')}<input aria-label="job name" style={inpS} value={name} onChange={e=>setName(e.target.value)}/></label>
    <ScheduleBuilder ro={ro} onChange={setWhen}/>
    <label>{t('Schedule', 'Program')}<input aria-label="job schedule" style={inpS} value={when} onChange={e=>setWhen(e.target.value)}/></label>
    <label>{t('Action', 'Acțiune')}<select aria-label="job action" style={inpS} value={kind} onChange={e=>setKind(e.target.value)}>{(['remind','ask','brief','task'] as const).map(k=><option key={k} value={k}>{pick(ACTION_KINDS, ro ? 'ro' : 'en')[k]}</option>)}</select></label>
    {kind!=='brief' && <label>{kind==='ask'?t('Prompt','Cerere'):kind==='task'?t('Task title','Titlul sarcinii'):t('Message','Mesaj')}<textarea aria-label="job message" style={{...inpS,width:'100%'}} value={text} onChange={e=>setText(e.target.value)}/></label>}
    {kind==='remind' && <label>{t('Media IDs (optional)', 'ID-uri media (opțional)')}<textarea aria-label="scheduled media IDs" style={inpS} value={mediaIds} onChange={e=>setMediaIds(e.target.value)}/><small>{t('Up to 8 retained artifact IDs from the gallery, separated by commas. Saving binds these files to the current Telegram home (or owner chat) and bot. 16 MiB per file, 32 MiB total. No paths or URLs.', 'Cel mult 8 ID-uri de fișiere păstrate în galerie, separate prin virgulă. La salvare, fișierele se leagă de canalul principal din Telegram (sau de conversația ta) și de bot. 16 MiB pe fișier, 32 MiB în total. Fără căi sau adrese web.')}</small></label>}
    {kind==='ask' && <label>Agent<input aria-label="job agent" style={inpS} value={agent} onChange={e=>setAgent(e.target.value)}/></label>}
    {kind==='brief' && <select aria-label="brief kind" style={inpS} value={brief} onChange={e=>setBrief(e.target.value)}><option value="morning">{t('morning', 'dimineața')}</option><option value="evening">{t('evening', 'seara')}</option></select>}
    {kind==='task' && <><label>{t('Registered task kind', 'Tipul sarcinii')}<input aria-label="task kind" style={inpS} value={taskKind} onChange={e=>setTaskKind(e.target.value)}/></label><label>{t('Payload JSON', 'Datele, ca JSON')}<textarea aria-label="task payload" style={inpS} value={payload} onChange={e=>setPayload(e.target.value)}/></label><label>{t('Requested risk tier', 'Nivelul de risc cerut')}<select aria-label="task tier" style={inpS} value={tier} onChange={e=>setTier(Number(e.target.value))}>{[0,1,2,3].map(n=><option key={n}>{n}</option>)}</select></label><small>{t('Enqueued for the autonomy policy; a requested tier grants no authority.', 'Intră în coada regulilor de autonomie; nivelul cerut nu dă nicio permisiune.')}</small></>}
    <OptionsEditor toolsets={toolsets} targets={targets} ro={ro} value={options} onChange={setOptions}/>
    {error && <div role="alert">{error}</div>}
    <button className="tool-btn" disabled={busy} onClick={save}>{t('create job', 'creează sarcina')}</button>
  </div>;
}
