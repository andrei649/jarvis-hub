import React, {useEffect,useMemo,useRef,useState} from 'react';
import {apiFetchOnce} from './api/client';
import {isSvg,rasterizeSvg} from './picture';
import { defineStrings, pick } from './frame/strings';

/** The hub reads the type from the bytes and hands every other one on as PNG; an SVG is drawn here (H520). */
const TYPES=['image/png','image/jpeg','image/gif','image/webp','image/bmp','image/tiff','image/avif','image/svg+xml'];
export const IMAGE_ACCEPT=TYPES.join(',');
const MAX_BYTES=4*1024*1024, MAX_IMAGES=8;
type SelectionNeed='acknowledge_training'|'confirm_expensive';
type SelectionRequirement={needs:SelectionNeed;message:string};
type ActiveImage={handle:string;count:number;question:string;persisted?:boolean;byte_size?:number;retained_until?:string};
export type VisionDraft={images:string[];names:string[];active_image_handles?:string[];expected_destination:string;expected_binding:string;review_token:string;agent:string;session_id:string;selected_turn?:true;selected_main?:true;selected_ollama?:true;described?:true;remote_ack:boolean;acknowledge_training?:true;confirm_expensive?:true};
type Draft={id:number;name:string;identity:string;url:string;reader:FileReader;data?:string;error?:string};
/** How the pictures reach the agent (`llm.image_input_mode`, H522): its own model reads them, it answers from
    a vision model's description, or that vision model answers in its place. */
type InputMode='native'|'described'|'separate';
type Destination={configured:boolean;ownerRequired?:boolean;blind?:boolean;input_mode?:InputMode;destination?:string;binding?:string;review_token?:string;model?:string;backend?:string;local?:boolean;warning?:string;data_policy_note?:string;empty_retries?:number;retry_notice?:string;selection_source?:string;selection_requirements?:SelectionRequirement[];session_id?:string;selected_turn?:boolean;selected_ollama?:boolean;active_image_count?:number};

const AUTO_SOURCES=new Set(['auto:main','auto:override','auto:openrouter','auto:nous','auto:deepinfra']);
const PROVIDER_NAMES:Record<string,string>={openrouter:'OpenRouter',nous:'Nous',deepinfra:'DeepInfra',anthropic:'Anthropic Claude',gemini:'Google Gemini','openai-responses':'OpenAI Responses',xai:'xAI Grok',lmstudio:'LM Studio',ollama:'Ollama',custom:'Custom'};

function validRetryMetadata(data:Destination){
  const hasBudget=Object.prototype.hasOwnProperty.call(data,'empty_retries');
  const hasNotice=Object.prototype.hasOwnProperty.call(data,'retry_notice');
  if(!hasBudget&&!hasNotice)return true;
  const notice=data.retry_notice;
  return data.empty_retries===1&&typeof notice==='string'&&!!notice.trim()&&
    notice.length<=500&&!/[\x00-\x1f\x7f]/.test(notice);
}

function validSelectionRequirements(data:Destination){
  if(!Object.prototype.hasOwnProperty.call(data,'selection_requirements'))return true;
  const requirements:unknown=data.selection_requirements;
  if(!Array.isArray(requirements)||requirements.length>8)return false;
  const seen=new Set<SelectionNeed>();
  for(const item of requirements){
    if(!item||typeof item!=='object'||Array.isArray(item))return false;
    const {needs,message}=item as Record<string,unknown>;
    if(needs!=='acknowledge_training'&&needs!=='confirm_expensive')return false;
    if(seen.has(needs)||typeof message!=='string'||!message.trim()||message.length>500||/[\x00-\x1f\x7f]/.test(message))return false;
    seen.add(needs);
  }
  return true;
}

const identityOf=(file:File)=>[file.name,file.size,file.lastModified,file.type].join(':');
const IMAGE_NOTES = defineStrings({
  en: {
    type:'use PNG, JPEG, GIF, WebP, BMP, TIFF, AVIF or SVG',size:'image must be between 1 byte and 4 MiB',
    many:'At most eight images, including previous selections and images still reading',unread:'Image could not be read',
    svg:'The SVG could not be drawn',eight:'At most eight images across previous and new selections',
  },
  ro: {
    type:'folosește PNG, JPEG, GIF, WebP, BMP, TIFF, AVIF sau SVG',size:'imaginea trebuie să aibă între 1 octet și 4 MiB',
    many:'Cel mult opt imagini, cu tot cu cele alese anterior și cele care se citesc încă',unread:'Imaginea nu a putut fi citită',
    svg:'SVG-ul nu a putut fi desenat',eight:'Cel mult opt imagini, anterioare și noi',
  },
});
const notes=(ro:boolean)=>pick(IMAGE_NOTES,ro?'ro':'en');

export function useComposerImages(prompt='',agent='jarvis',sessionId='',selectedTurn=false,ro=false){
  const say=notes(ro);
  const records=useRef<Draft[]>([]), serial=useRef(0);
  const activeRequest=useRef<AbortController|null>(null);
  const [images,setImages]=useState<Draft[]>([]),[note,setNote]=useState('');
  const [activeImages,setActiveImages]=useState<ActiveImage[]>([]);
  const [selectedHandles,setSelectedHandles]=useState<string[]>([]);
  const [activeSession,setActiveSession]=useState('');
  const [activeState,setActiveState]=useState<'idle'|'loading'|'ready'|'unavailable'|'owner'>('idle');
  const [destination,setDestination]=useState<Destination|null>(null),[ack,setAck]=useState('');
  const [reviewedSelection,setReviewedSelection]=useState<string|null>(null);
  const [consents,setConsents]=useState<Partial<Record<SelectionNeed,string>>>({});
  const [refreshId,setRefreshId]=useState(0);
  const refreshCatalog=useRef(false);

  // Bolt Optimization: Build O(1) Map for activeImages lookups and memoize activeCount to eliminate O(N) array scans during renders and interactions
  const activeImageMap=useMemo(()=>{
    const map=new Map<string,ActiveImage>();
    for(let i=0;i<activeImages.length;i++){
      map.set(activeImages[i].handle,activeImages[i]);
    }
    return map;
  },[activeImages]);

  const activeCount=useMemo(()=>{
    let total=0;
    for(let i=0;i<selectedHandles.length;i++){
      const img=activeImageMap.get(selectedHandles[i]);
      if(img)total+=img.count;
    }
    return total;
  },[selectedHandles,activeImageMap]);

  const reviewPrompt=prompt.trim()||'Describe these images.';
  const invalidateReview=()=>{setDestination(null);setReviewedSelection(null);setAck('');setConsents({});};
  const publish=()=>setImages([...records.current]);
  const dispose=(entry:Draft)=>{entry.reader.onload=null;entry.reader.onerror=null;entry.reader.onabort=null;if(entry.reader.readyState===1)entry.reader.abort();if(entry.url)URL.revokeObjectURL(entry.url);};
  const clear=()=>{activeRequest.current?.abort();records.current.forEach(dispose);records.current=[];publish();setActiveImages([]);setSelectedHandles([]);setActiveSession('');setActiveState('idle');invalidateReview();setNote('');};
  // A page learns its chat's name a moment after it opens: what was pasted before that stays.
  const place=useRef({sessionId,agent});
  useEffect(()=>{
    const before=place.current;place.current={sessionId,agent};
    if(!before.sessionId&&sessionId&&before.agent===agent&&records.current.length){invalidateReview();return;}
    clear();
  },[sessionId,agent,selectedTurn]); // eslint-disable-line react-hooks/exhaustive-deps
  const remove=(id:number)=>{
    let entry:Draft|undefined;
    const recs=records.current;
    for(let i=0;i<recs.length;i++){
      if(recs[i].id===id){
        entry=recs[i];
        break;
      }
    }
    records.current=recs.filter(item=>item.id!==id);
    if(entry){dispose(entry);invalidateReview();}
    publish();
  };
  const loadActiveImages=async()=>{
    activeRequest.current?.abort();
    const controller=new AbortController();activeRequest.current=controller;
    setActiveState('loading');setActiveImages([]);setSelectedHandles([]);setActiveSession('');invalidateReview();
    try {
      const response=await apiFetchOnce(`/api/vlm/composer/active-images?agent=${encodeURIComponent(agent)}${sessionId?`&session_id=${encodeURIComponent(sessionId)}`:''}`,{admin:true,signal:controller.signal});
      if(response.status===401||response.status===403){
        if(!controller.signal.aborted)setActiveState('owner');
        return;
      }
      if(!response.ok)throw new Error('active images unavailable');
      const text=await response.text();if(text.length>32768)throw new Error('invalid active images');
      const data=JSON.parse(text) as {session_id?:unknown;images?:unknown};
      if(typeof data.session_id!=='string'||data.session_id.length>128||!/^[-_A-Za-z0-9]+$/.test(data.session_id)||
        !Array.isArray(data.images)||data.images.length>32)throw new Error('invalid active images');
      const rows=data.images as ActiveImage[];
      if(rows.some(row=>!row||typeof row.handle!=='string'||!/^[-_A-Za-z0-9]{20,128}$/.test(row.handle)||
        !Number.isInteger(row.count)||row.count<1||row.count>8||typeof row.question!=='string'||
        row.question.length>120||/[\x00-\x1f\x7f]/.test(row.question)||
        (row.persisted!==undefined&&typeof row.persisted!=='boolean')||
        (row.byte_size!==undefined&&(!Number.isInteger(row.byte_size)||row.byte_size<1))||
        (row.retained_until!==undefined&&(typeof row.retained_until!=='string'||row.retained_until.length>64||/[\x00-\x1f\x7f]/.test(row.retained_until))))||
        new Set(rows.map(row=>row.handle)).size!==rows.length)throw new Error('invalid active images');
      if(sessionId&&data.session_id!==sessionId)throw new Error('active image session changed');
      if(!controller.signal.aborted){setActiveImages(rows);setActiveSession(data.session_id);setActiveState(rows.length?'ready':'unavailable');}
    } catch {if(!controller.signal.aborted){setActiveImages([]);setActiveSession('');setActiveState('unavailable');}}
    finally {if(activeRequest.current===controller)activeRequest.current=null;}
  };
  const deleteActiveImage=async(handle:string)=>{
    if(!/^[-_A-Za-z0-9]{20,128}$/.test(handle))return;
    const targetSession=activeSession||sessionId;
    try {
      const response=await apiFetchOnce(`/api/vlm/composer/active-images/${encodeURIComponent(handle)}?agent=${encodeURIComponent(agent)}${targetSession?`&session_id=${encodeURIComponent(targetSession)}`:''}`,{admin:true,method:'DELETE'});
      if(response.status===401||response.status===403){setActiveState('owner');return;}
      if(!response.ok&&response.status!==404)return;
      setSelectedHandles(current=>current.filter(item=>item!==handle));
      setActiveImages(current=>{
        const next=current.filter(item=>item.handle!==handle);
        if(!next.length){setActiveSession('');setActiveState('unavailable');}
        return next;
      });
      setNote('');invalidateReview();
    } catch { /* ignore transient delete failure */ }
  };
  const clearActiveImages=async()=>{
    const targetSession=activeSession||sessionId;
    try {
      const response=await apiFetchOnce(`/api/vlm/composer/active-images?agent=${encodeURIComponent(agent)}${targetSession?`&session_id=${encodeURIComponent(targetSession)}`:''}`,{admin:true,method:'DELETE'});
      if(response.status===401||response.status===403){setActiveState('owner');return;}
      if(!response.ok)return;
      setSelectedHandles([]);setActiveImages([]);setActiveSession('');setActiveState('unavailable');setNote('');invalidateReview();
    } catch { /* ignore transient clear failure */ }
  };
  const toggleActive=(handle:string)=>{
    const row=activeImageMap.get(handle);if(!row)return;
    const next=selectedHandles.includes(handle)?selectedHandles.filter(item=>item!==handle):[...selectedHandles,handle];
    let count=0;
    for(let i=0;i<next.length;i++){
      const img=activeImageMap.get(next[i]);
      if(img)count+=img.count;
    }
    if(count+records.current.length>MAX_IMAGES){setNote(say.eight);return;}
    setSelectedHandles(next);setNote('');invalidateReview();
  };
  const addFiles=(files:Iterable<File>)=>{
    const errors:string[]=[];let changed=false;
    for(const file of files){
      const identity=identityOf(file);
      if(records.current.some(item=>item.identity===identity))continue;
      if(!TYPES.includes(file.type)){errors.push(`${file.name}: ${say.type}`);continue;}
      if(!file.size || file.size>MAX_BYTES){errors.push(`${file.name}: ${say.size}`);continue;}
      if(records.current.length+activeCount>=MAX_IMAGES){errors.push(say.many);continue;}
      const reader=new FileReader();
      let url='';
      try { if(typeof URL!=='undefined' && typeof URL.createObjectURL==='function') url=URL.createObjectURL(file); } catch { url=''; }
      const entry:Draft={id:++serial.current,name:file.name||'image',identity,url,reader};
      // Reserve synchronously; later paste/drop events count unfinished reads.
      records.current.push(entry);changed=true;
      reader.onload=()=>{if(!records.current.includes(entry))return;entry.data=typeof reader.result==='string'?reader.result:undefined;if(!entry.data)entry.error=say.unread;publish();};
      reader.onerror=()=>{if(records.current.includes(entry)){entry.error=say.unread;publish();}};
      if(isSvg(file)){
        rasterizeSvg(file).then(data=>{if(records.current.includes(entry)){entry.data=data;publish();}},
          ()=>{if(records.current.includes(entry)){entry.error=say.svg;publish();}});
        continue;
      }
      try {reader.readAsDataURL(file);} catch {entry.error=say.unread;}
    }
    if(changed)invalidateReview();
    setNote(errors.join(' · '));publish();
  };
  const transfer=(data:DataTransfer)=>{
    const files=Array.from(data.files||[]);
    for(const item of Array.from(data.items||[]))if(item.kind==='file'){const file=item.getAsFile();if(file)files.push(file);}
    return files;
  };
  const onPaste=(event:React.ClipboardEvent)=>{const files=transfer(event.clipboardData).filter(file=>file.type.startsWith('image/'));if(files.length){event.preventDefault();addFiles(files);}};
  const onDrop=(event:React.DragEvent)=>{const files=transfer(event.dataTransfer);if(files.length){event.preventDefault();addFiles(files);}};
  useEffect(()=>()=>{activeRequest.current?.abort();records.current.forEach(dispose);records.current=[];},[]);
  const enabled=images.length>0||selectedHandles.length>0;
  const selectionKey=`${images.map(image=>image.id).join(',')}|${selectedHandles.join(',')}`;
  useEffect(()=>{
    setAck('');setConsents({});setDestination(null);setReviewedSelection(null);
    if(!enabled||selectedTurn&&!sessionId||selectedHandles.length>0&&!prompt.trim()&&!selectedTurn||
      activeCount+images.length>MAX_IMAGES||!images.every(image=>!!image.data&&!image.error))return;
    const controller=new AbortController();let active=true;
    const timer=setTimeout(async()=>{
      if(!active)return;
      try {
        if(!globalThis.crypto?.subtle)throw new Error('Image review unavailable in this browser');
        const image_digests=await Promise.all(images.map(async image=>{
          const hash=await globalThis.crypto.subtle.digest('SHA-256',new TextEncoder().encode(image.data!));
          return Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
        }));
        if(!active)return;
        let response:Response;
        let selectedOllama=false;
        if(selectedTurn&&sessionId){
          response=await apiFetchOnce('/api/vlm/composer/selected-prepare',{admin:true,method:'POST',body:{prompt:reviewPrompt,agent,session_id:sessionId,image_digests,active_image_handles:selectedHandles},signal:controller.signal});
          selectedOllama=response.ok;
        }else response=new Response(null,{status:409});
        if(!selectedOllama&&response.status!==401&&response.status!==403){
          const statusPath='/api/vlm/composer/prepare'+(refreshCatalog.current?'?refresh_catalog=true':'');
          response=await apiFetchOnce(statusPath,{admin:true,method:'POST',body:{prompt:reviewPrompt,agent,selected_turn:true,
            ...(sessionId?{session_id:sessionId}:{}),...(images.length?{image_digests}:{}),...(selectedHandles.length?{active_image_handles:selectedHandles}:{})},signal:controller.signal});
        }
        refreshCatalog.current=false;
        if(response.status===401||response.status===403){
          if(active)setDestination({configured:false,ownerRequired:true});
          return;
        }
        const text=await response.text();if(text.length>8192)throw new Error('Invalid vision status');
        const data=JSON.parse(text) as Destination&{reason?:string};
        if(selectedOllama){data.binding=data.review_token;data.selected_turn=true;data.selected_ollama=true;}
        if(!response.ok){
          if(data.reason==='vlm_main_not_image_capable'){if(active)setDestination({configured:false,blind:true});return;}
          if(active&&selectedHandles.length&&response.status===409&&data.reason==='vlm_active_image_unavailable'){
            setActiveImages([]);setSelectedHandles([]);setActiveSession('');setActiveState('unavailable');
          }
          throw new Error('Vision status unavailable');
        }
        if(typeof data.configured!=='boolean' || data.configured && (typeof data.destination!=='string'||typeof data.model!=='string'||typeof data.backend!=='string'||typeof data.local!=='boolean'||!(selectedOllama?/^[-_A-Za-z0-9]{20,128}$/.test(data.binding||''):/^\w{64}$/.test(data.binding||''))||!/^[-\w]{20,128}$/.test(data.review_token||'')))throw new Error('Invalid vision status');
        if(data.warning!==undefined&&(typeof data.warning!=='string'||data.warning.length>500))throw new Error('Invalid vision status');
        if(data.data_policy_note!==undefined&&(typeof data.data_policy_note!=='string'||data.data_policy_note.length>500))throw new Error('Invalid vision status');
        if(data.configured&&(data.selected_turn!==true||typeof data.session_id!=='string'||data.session_id.length>128||!/^[-_A-Za-z0-9]+$/.test(data.session_id)))throw new Error('Invalid vision status');
        if(data.input_mode!==undefined&&!['native','described','separate'].includes(data.input_mode))throw new Error('Invalid vision status');
        if(data.selection_source!==undefined&&(!AUTO_SOURCES.has(data.selection_source)||
          data.selection_source==='auto:override'&&data.backend!=='custom'||
          !['auto:main','auto:override'].includes(data.selection_source)&&data.selection_source!==`auto:${data.backend}`))throw new Error('Invalid vision status');
        if(selectedHandles.length&&(!data.selected_ollama&&data.selection_source!=='auto:main'||data.session_id!==activeSession||
          data.active_image_count!==undefined&&data.active_image_count!==activeCount))throw new Error('Invalid active image selection');
        if(!validRetryMetadata(data)||!validSelectionRequirements(data))throw new Error('Invalid vision status');
        if(active){setDestination(data);setReviewedSelection(selectionKey);}
      } catch {if(active)setDestination({configured:false});}
    },200);
    return()=>{active=false;clearTimeout(timer);controller.abort();};
  },[images,selectedHandles,refreshId,prompt,agent,activeSession,sessionId,selectedTurn]);
  const requirements=destination?.selection_requirements||[];
  const xaiUnsupported=destination?.backend==='xai'&&images.some(image=>
    !!image.data&&/^data:image\/(gif|webp);base64,/.test(image.data));
  const ready=enabled&&(!selectedHandles.length||!!prompt.trim()||selectedTurn)&&reviewedSelection===selectionKey&&
    activeCount+images.length<=MAX_IMAGES&&images.every(image=>!!image.data&&!image.error)&&destination?.configured&&
    !xaiUnsupported&&(destination.local===true||ack===destination.binding)&&requirements.every(item=>consents[item.needs]===destination.binding);
  const submission=():VisionDraft|null=>ready?{
    images:images.map(image=>image.data!),names:[...images.map(image=>image.name),
      ...selectedHandles.map(handle=>`Previous: ${activeImageMap.get(handle)?.question||'image'}`)],
    ...(selectedHandles.length?{active_image_handles:selectedHandles}:{}),
    expected_destination:destination!.destination!,expected_binding:destination!.binding!,review_token:destination!.review_token!,agent,
    selected_turn:true,session_id:destination!.session_id!,
    ...(destination!.selection_source==='auto:main'?{selected_main:true as const}:{}),
    ...(destination!.selected_ollama?{selected_ollama:true as const}:{}),
    ...(destination!.input_mode==='described'?{described:true as const}:{}),
    remote_ack:destination!.local!==true&&ack===destination!.binding,
    ...(requirements.some(item=>item.needs==='acknowledge_training')?{acknowledge_training:true as const}:{}),
    ...(requirements.some(item=>item.needs==='confirm_expensive')?{confirm_expensive:true as const}:{}),
  }:null;
  return {images,note,destination,ack,consents,ready,xaiUnsupported,addFiles,onPaste,onDrop,clear,remove,submission,
    activeImages,selectedHandles,activeState,activeCount,enabled,agent,identityOf,loadActiveImages,deleteActiveImage,clearActiveImages,toggleActive,sessionId,selectedTurn,
    acknowledge:(checked:boolean)=>setAck(checked?destination?.binding||'':''),
    confirm:(need:SelectionNeed,checked:boolean)=>setConsents(current=>({...current,[need]:checked?destination?.binding||'':''})),
    refresh:()=>{refreshCatalog.current=true;setConsents({});setRefreshId(id=>id+1);}};
}

export function ComposerImages({draft,disabled=false,ro=false}:{draft:ReturnType<typeof useComposerImages>;disabled?:boolean;ro?:boolean}){
  const d=draft.destination;
  const previous=ro?'Folosește imaginea anterioară':'Use previous image';
  const savedTurn=d?.selected_ollama||d?.selection_source==='auto:main';
  const ownerRequired=ro?'Ai nevoie de acces de proprietar pentru imaginile conversației. Verifică accesul la Nerva și încearcă din nou.':'Owner access is required for conversation images. Check your Nerva access and try again.';
  function destinationLabel(){
    if(draft.selectedTurn&&!draft.sessionId)return ro?'Se selectează conversația…':'Selecting conversation…';
    if(!d)return ro?'Verific destinația imaginii…':'Checking vision configuration…';
    if(d.ownerRequired)return ownerRequired;
    if(d.blind)return ro?'Modelul acestui agent nu citește imagini. Alege alt agent sau alt model, ori schimbă din Setări felul în care ajung imaginile la agent („Images attached in the app”).':
      'This agent’s model does not read images. Choose another agent or model, or change how images reach the agent in Settings (“Images attached in the app”).';
    if(!d.configured)return ro?'Modelul vizual nu este disponibil. Elimină imaginile pentru a trimite doar text.':'Vision model unavailable. Remove image selections to send text.';
    const provider=PROVIDER_NAMES[d.backend||'']||d.backend;
    const automatic=d.selection_source?`${ro?'Selectat automat':'Automatically selected'} ${provider} · `:'';
    const location=ro?(d.local?'pe acest dispozitiv':'serviciu extern'):(d.local?'loopback':'remote');
    return `${automatic}${d.model} · ${d.destination} · ${location} · ${ro?'conexiune neverificată':'reachability not probed'}`;
  }
  // What the agent itself will have of the picture, said before Send (H522).
  const reaches=d?.configured?({
    native:ro?'Modelul agentului primește imaginile direct.':'The agent’s own model gets the images.',
    described:ro?`Acest model vizual scrie o descriere, iar agentul (${draft.agent}) răspunde pe baza ei, fără să vadă imaginile. Descrierea ajunge acolo unde rulează modelul agentului.`:
      `This vision model writes a description, and the agent (${draft.agent}) answers from it without seeing the images. The description goes wherever the agent’s model runs.`,
    separate:ro?'Acest model vizual răspunde în locul agentului.':'This vision model answers in place of the agent.',
  } as const)[d.input_mode as InputMode]:undefined;
  const described=d?.input_mode==='described';
  return <div style={{padding:'6px 8px',fontSize:'var(--n-fs-meta)'}}>
    <div style={{display:'flex',gap:6,alignItems:'center',flexWrap:'wrap'}}>
      <button type="button" className="tool-btn" disabled={disabled} onClick={draft.loadActiveImages}>{previous}</button>
      {draft.activeState==='ready'&&draft.activeImages.length>0&&<button type="button" className="tool-btn" disabled={disabled} onClick={draft.clearActiveImages}>{ro?'Șterge imaginile salvate':'Clear saved images'}</button>}
    </div>
    {draft.activeState==='loading'&&<span role="status">{ro?' Verific imaginile anterioare…':' Checking earlier images…'}</span>}
    {draft.activeState==='owner'&&!d?.ownerRequired&&<span role="status">{ownerRequired}</span>}
    {draft.activeState==='unavailable'&&<span role="status">{ro?' Imaginile anterioare nu mai sunt disponibile aici. Atașează din nou imaginea dorită.':' Earlier images are unavailable in this session. Attach them again if needed.'}</span>}
    {draft.activeState==='ready'&&<div style={{display:'flex',gap:8,overflowX:'auto',marginTop:5}}>
      {draft.activeImages.map((image,idx)=><div key={image.handle} style={{flex:'0 0 176px',border:'1px solid var(--panel-line)',borderRadius:6,padding:5,display:'flex',flexDirection:'column',gap:4}}>
        <label>
          <input type="checkbox" disabled={disabled} checked={draft.selectedHandles.includes(image.handle)} onChange={()=>draft.toggleActive(image.handle)}/>
          {`${previous} · ${image.question} (${image.count})`}
          {draft.selectedHandles.includes(image.handle)&&<span>{` · #${draft.selectedHandles.indexOf(image.handle)+1}`}</span>}
        </label>
        {image.persisted&&<span>{ro?'Salvat local':'Saved locally'}</span>}
        <button type="button" className="tool-btn" disabled={disabled} onClick={()=>draft.deleteActiveImage(image.handle)} aria-label={`${ro?'Șterge imaginea salvată':'Delete saved image'} #${idx+1}`}>{ro?'Șterge':'Delete'}</button>
      </div>)}
    </div>}
    <div style={{display:'flex',gap:8,overflowX:'auto'}}>{draft.images.map(image=><div key={image.id} style={{flex:'0 0 92px'}}>
      <img src={image.url} alt={image.name} style={{width:88,height:64,objectFit:'contain'}}/>
      <div style={{overflow:'hidden',textOverflow:'ellipsis',whiteSpace:'nowrap'}}>{image.name}</div>
      <button type="button" className="tool-btn" onClick={()=>draft.remove(image.id)} aria-label={`${ro?'Elimină':'Remove'} ${image.name}`}>{ro?'Elimină':'Remove'}</button>
      {!image.data&&!image.error&&<span>{ro?' Se citește…':' Reading…'}</span>}{image.error&&<span>{image.error}</span>}
    </div>)}</div>
    {(draft.enabled||draft.note)&&<div role="status">{draft.note || destinationLabel()}</div>}
    {reaches&&<div data-input-mode={d?.input_mode}>{reaches}</div>}
    {draft.xaiUnsupported&&<div role="status" style={{color:'var(--amber)'}}>{ro?'xAI acceptă imagini PNG sau JPEG. Elimină imaginile GIF și WebP înainte de trimitere.':'xAI accepts PNG or JPEG images. Remove GIF/WebP images before sending.'}</div>}
    {d?.configured&&d.warning&&<div style={{color:'var(--amber)'}}>{d.warning}</div>}
    {d?.configured&&(d.backend==='openai-responses'||d.backend==='nous')&&d.data_policy_note&&<div>{d.data_policy_note}</div>}
    {d?.configured&&d.retry_notice&&<div role="status" style={{color:'var(--amber)'}}>{d.retry_notice}</div>}
    {draft.enabled&&<button type="button" className="tool-btn" onClick={draft.refresh}>{ro?'Verifică din nou destinația imaginii':'Refresh vision destination'}</button>}
    {d?.configured&&d.local!==true&&<label style={{display:'block'}}>
      <input type="checkbox" checked={draft.ack===d.binding} onChange={event=>draft.acknowledge(event.target.checked)}/>
      {described?(ro?`Trimit imaginile și această întrebare către ${d.destination}. Sunt de acord ca ele să părăsească dispozitivul.`:
        `Send these images and this question to ${d.destination}. I acknowledge they leave this host.`):ro?`Trimit imaginile și contextul conversației către ${d.destination}. Contextul poate include mesaje anterioare, informații despre agent și un punct de restaurare. Sunt de acord ca aceste date să părăsească dispozitivul.`:
        `Send these images and the assembled conversation prompt to ${d.destination}. The prompt may include earlier messages, agent context and a checkpoint. I acknowledge they leave this host.`}
    </label>}
    {d?.configured&&d.selection_requirements?.map(requirement=><label key={requirement.needs} style={{display:'block'}}>
      <input type="checkbox" checked={draft.consents[requirement.needs]===d.binding} onChange={event=>draft.confirm(requirement.needs,event.target.checked)}/>
      {requirement.needs==='acknowledge_training'?(ro?'Utilizare pentru antrenare · ':'Training use: '):(ro?'Confirmarea costului · ':'Cost confirmation: ')}{requirement.message}
    </label>)}
    {draft.enabled&&<div>
      {ro?`Imagini selectate · ${draft.activeCount} anterioare + ${draft.images.length} noi · maximum 8 imagini statice, 4 MiB fiecare. `:
        `Selected ${draft.activeCount} previous + ${draft.images.length} new images · up to eight static images total · 4 MiB each. `}
      {savedTurn
        ? (ro?'Întrebarea și răspunsul se salvează în conversație. Imaginea este păstrată local peste reporniri timp de cel mult 7 zile sau până când o ștergi.':
          'The question and answer are saved in this conversation. Retained locally across restarts for up to 7 days or until you delete it.')
        : described ? (ro?'Imaginile și descrierea nu se păstrează. Întrebarea și răspunsul agentului se salvează în conversație.':
          'The images and the description are not kept. The question and the agent’s answer are saved in this conversation.')
        : (ro?'Imaginile sunt temporare și nu intră în memoria agentului.':'Images are temporary and are not added to agent memory.')}
      {ro?' Dacă serverul modelului refuză imaginile din cauza mărimii, primește o singură dată copii mai mici.':
        ' If the model’s server refuses the images for their size, it is sent smaller copies, once.'}
    </div>}
  </div>;
}
