import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import App from '../app';
import {openComposerMenu} from '../home/talk/test-support';

vi.mock('../voice', () => ({useVoice: () => ({active:false, toggle:()=>{}})}));
vi.mock('../mesh', () => ({NeuralMesh:()=>null, isExecutingAgent:()=>false}));
vi.mock('../api/loaders', () => ({loadJarvisData:async()=>({}), createLatestRefreshRunner:()=>({refresh:()=>{},stop:()=>{}})}));
vi.mock('../api/live', () => ({PREVIEW_MODE_LIVE_KEYS:{},useLiveModes:()=>({live:{}})}));
vi.mock('../analytics', () => ({initAnalytics:()=>{},trackPageview:()=>{}}));
vi.mock('../gap', () => ({FirstRunGate:()=>null}));

const snapshot = (content:string) => ({session:'alpha', session_instance:'original', turns:[{role:'assistant',content}]});
beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen','1');
  history.replaceState(null,'','/v2/chat');
});
afterEach(() => {cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks();});

async function choose(name:string) {
  openComposerMenu('options');
  fireEvent.click(await screen.findByRole('button',{name}));
}

it('opens an independent saved chat without exporting drafts and refreshes without selecting the shared session', async () => {
  const paths:string[]=[];
  vi.stubGlobal('fetch',async (path:string) => {
    paths.push(path);
    if(path==='/memory')return Response.json(snapshot('First answer'));
    if(path==='/sessions/alpha/view?expected_session_instance=original')return Response.json(snapshot('Later answer'));
    return Response.json({});
  });
  const copied = new Map([['private-draft','unsent']]);
  const child = {opener:window,sessionStorage:{clear:()=>copied.clear(),setItem:(k:string,v:string)=>copied.set(k,v)},
    location:{replace:vi.fn()},close:vi.fn()};
  vi.stubGlobal('open',vi.fn(()=>child));
  render(<App/>);
  await screen.findByText('First answer');
  const field = document.querySelector('[data-composer]') as HTMLTextAreaElement;
  fireEvent.change(field,{target:{value:'Local draft'}});
  await choose('Open chat in a new window');
  expect(child.opener).toBeNull();
  expect(child.location.replace).toHaveBeenCalledWith('/v2/chat');
  expect(copied.get('nerva.chat.session_id')).toBe('alpha');
  expect(copied.has('private-draft')).toBe(false);
  expect([...copied.values()].join(' ')).not.toContain('Local draft');
  await choose('Refresh saved messages');
  await screen.findByText('Later answer');
  expect(field.value).toBe('Local draft');
  expect(paths).not.toContain('/sessions/resume');
  cleanup();
  sessionStorage.clear();
  copied.forEach((v,k)=>sessionStorage.setItem(k,v));
  paths.length=0;
  render(<App/>);
  await screen.findByText('Later answer');
  expect(paths).toContain('/sessions/alpha/view?expected_session_instance=original');
  expect(paths).not.toContain('/sessions/resume');
});

it('reports a blocked window and does not change conversations', async () => {
  vi.stubGlobal('fetch',async (path:string)=>Response.json(path==='/memory'?snapshot('Same chat'):{}));
  vi.stubGlobal('open',vi.fn(()=>null));
  render(<App/>);
  await screen.findByText('Same chat');
  await choose('Open chat in a new window');
  await waitFor(()=>expect(screen.getByText(/Allow pop-ups/)).toBeTruthy());
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('alpha');
});

it.each([404,409])('keeps a separate window on its requested conversation after a %i until an explicit choice', async status => {
  sessionStorage.setItem('nerva.chat.session_id','alpha');
  sessionStorage.setItem('nerva.chat.window',JSON.stringify({id:'alpha',instance:'original'}));
  const paths:string[]=[];
  vi.stubGlobal('fetch',async (path:string)=>{
    paths.push(path);
    if(path==='/sessions/alpha/view?expected_session_instance=original')
      return Response.json({error:status===404?'session_not_found':'session_replaced'},{status});
    if(path==='/memory')return Response.json({...snapshot('Another conversation'),
      session:status===404?'other':'alpha',session_instance:'replacement'});
    return Response.json({});
  });
  render(<App/>);
  const recover = await screen.findByRole('button',{name:'Open current chat'});
  expect(screen.queryByText('Another conversation')).toBeNull();
  expect(paths).not.toContain('/sessions/resume');
  expect(paths).not.toContain('/chat/stream');
  fireEvent.click(recover);
  await screen.findByText('Another conversation');
  expect(JSON.parse(sessionStorage.getItem('nerva.chat.window')!).instance).toBe('replacement');
});

it('can retry a busy saved chat without switching the default or sending text', async () => {
  sessionStorage.setItem('nerva.chat.session_id','alpha');
  let busy=true;
  vi.stubGlobal('fetch',async (path:string)=>{
    if(path==='/sessions/alpha/view')return busy ? Response.json({error:'source_busy'},{status:409})
      : Response.json(snapshot('Loaded when idle'));
    return Response.json({});
  });
  render(<App/>);
  await screen.findByText(/Could not load this chat/);
  busy=false;
  await choose('Refresh saved messages');
  await screen.findByText('Loaded when idle');
});

async function command(text:string) {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open',''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  const input = document.querySelector('[data-composer]')!;
  fireEvent.change(input,{target:{value:text}});
  fireEvent.click(document.querySelector('[data-composer-send]')!);
}

it('opens a named chat locally and lets the owner disambiguate without sending a model turn', async () => {
  const selectors:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (path:string, init?:RequestInit)=>{
    if(path==='/memory')return Response.json(snapshot('First answer'));
    if(path==='/sessions/resolve'){
      const body=JSON.parse(String(init?.body));
      expect(body.view).toBe(true);
      selectors.push(body.selector);
      return body.selector==='Trip notes'
        ? Response.json({error:'ambiguous_selector',candidates:[{id:'beta',title:'Trip notes north'}]},{status:409})
        : Response.json({...snapshot('Other answer'),session:'beta',session_instance:'other'});
    }
    return Response.json({});
  }));
  render(<App/>);
  await screen.findByText('First answer');
  await command('/open Trip notes');
  fireEvent.click(await screen.findByRole('button',{name:/Trip notes north/}));
  await screen.findByText('Other answer');
  expect(selectors).toEqual(['Trip notes','beta']);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('beta');
  expect(vi.mocked(fetch).mock.calls.some(([p])=>p==='/chat/stream'||p==='/sessions/resume')).toBe(false);
});

it('ignores a delayed open after closing and keeps a failed branch review bound to the selected instance', async () => {
  let finish!:(r:Response)=>void;
  vi.stubGlobal('fetch',vi.fn(async (path:string)=>{
    if(path==='/memory')return Response.json(snapshot('Keep me'));
    if(path==='/sessions/resolve')return new Promise<Response>(resolve=>{finish=resolve;});
    if(path==='/sessions/alpha/branch?expected_session_instance=original')
      return Response.json({error:'session_replaced'},{status:409});
    return Response.json({});
  }));
  render(<App/>);
  await screen.findByText('Keep me');
  await command('/open latest');
  await waitFor(()=>expect(finish).toBeTypeOf('function'));
  fireEvent.click(screen.getByRole('button',{name:'Close'}));
  finish(Response.json({...snapshot('Too late'),session:'beta'}));
  await command('/branch');
  await screen.findByText(/Could not review this chat/);
  expect(vi.mocked(fetch).mock.calls.some(([p])=>p==='/sessions/alpha/branch?expected_session_instance=original')).toBe(true);
  expect(screen.queryByText('Too late')).toBeNull();
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('alpha');
});

it('keeps the open menu action disabled while a draft is present', async () => {
  vi.stubGlobal('fetch',async (path:string)=>Response.json(path==='/memory'?snapshot('Draft source'):{}));
  render(<App/>);
  await screen.findByText('Draft source');
  const input = document.querySelector('[data-composer]') as HTMLTextAreaElement;
  fireEvent.change(input,{target:{value:'Still writing'}});
  openComposerMenu('options');
  const button = await screen.findByRole('button',{name:'Open a saved chat'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(button);
  expect(input.value).toBe('Still writing');
  expect(screen.queryByRole('dialog',{name:'Open a saved chat'})).toBeNull();
});
