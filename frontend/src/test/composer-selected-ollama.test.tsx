import React from 'react';
import {render,screen,fireEvent,waitFor,cleanup,act} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import {InputBar} from '../cockpit';
import {describeImages} from '../vision-turn';
import {openComposerMenu} from '../home/talk/test-support';

const t={channel:'NERVA',placeholder:'Ask Nerva',transmit:'Send'};
const usePreviousImage=()=>{openComposerMenu('options');fireEvent.click(screen.getByRole('button',{name:'Use previous image'}));};
const token='review-token-'.repeat(4);
const active='active-handle-'.repeat(3);
let requests:{path:string;body?:string}[]=[];

beforeEach(()=>{
  requests=[];
  localStorage.setItem('hud.admin_token','fixture-owner');
  vi.stubGlobal('crypto',{subtle:{digest:async()=>new Uint8Array(32).buffer}});
  vi.stubGlobal('fetch',vi.fn(async(path:string,init?:{body?:string})=>{
    requests.push({path,body:init?.body});
    if(path.includes('/active-images'))return new Response(JSON.stringify({session_id:'selected_s',images:[{handle:active,count:1,question:'Earlier question'}]}));
    if(path.endsWith('/selected-prepare'))return new Response(JSON.stringify({configured:true,review_token:token,session_id:'selected_s',destination:'http://127.0.0.1:11434',model:'vision-model',backend:'ollama',local:true}));
    return new Response('{}',{status:404});
  }));
  URL.createObjectURL=vi.fn(()=> 'blob:image');URL.revokeObjectURL=vi.fn();
});
afterEach(()=>{cleanup();localStorage.removeItem('hud.admin_token');vi.unstubAllGlobals();});

function expectOwner(path:string){
  const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).includes('/api/vlm/composer/'+path));
  expect(new Headers(call?.[1]?.headers).get('X-Admin-Token')).toBe('fixture-owner');
  expect(call?.[1]?.redirect).toBe('error');
}

it('explains owner access and stops review when the owner request is refused',async()=>{
  const calls:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
    if(path.includes('/vlm/'))calls.push(path);
    return new Response('{}',{status:401});
  }));
  render(<InputBar onSubmit={vi.fn()} t={t} agent="jarvis" sessionId="selected_s" selectedTurn/>);
  fireEvent.change(screen.getByLabelText('Attach images'),{target:{files:[new File(['image'],'shot.png',{type:'image/png'})]}});
  expect(await screen.findByText(/Owner access is required/)).toBeTruthy();
  expect(calls).toEqual(['/api/vlm/composer/selected-prepare']);
  expect(screen.getByRole('button',{name:'Send'}).hasAttribute('disabled')).toBe(true);
});

it('reviews the selected agent, session, question and exact image digest before submission',async()=>{
  const submit=vi.fn();render(<InputBar onSubmit={submit} t={t} agent="jarvis" sessionId="selected_s" selectedTurn/>);
  fireEvent.change(screen.getByPlaceholderText('Ask Nerva'),{target:{value:'What is shown?'}});
  fireEvent.change(screen.getByLabelText('Attach images'),{target:{files:[new File(['image'],'shot.png',{type:'image/png'})]}});
  await waitFor(()=>expect(requests.some(row=>row.path.endsWith('/selected-prepare'))).toBe(true));
  const review=requests.find(row=>row.path.endsWith('/selected-prepare'))!;
  expectOwner('selected-prepare');
  expect(screen.getByText(/Retained locally across restarts for up to 7 days/)).toBeTruthy();
  expect(JSON.parse(review.body!)).toMatchObject({prompt:'What is shown?',agent:'jarvis',session_id:'selected_s',image_digests:['00'.repeat(32)]});
  await waitFor(()=>expect(screen.getByRole('button',{name:'Send'}).hasAttribute('disabled')).toBe(false));
  fireEvent.click(screen.getByRole('button',{name:'Send'}));
  expect(submit.mock.calls[0][1]).toMatchObject({agent:'jarvis',session_id:'selected_s',review_token:token,expected_binding:token,remote_ack:false});
});

it('explains refused recall from Attach in Romanian without offering a stale image',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>new Response('{}',{status:403})));
  render(<InputBar onSubmit={vi.fn()} t={t} lang="ro" agent="jarvis" sessionId="selected_s" selectedTurn/>);
  openComposerMenu('attach');
  fireEvent.click(screen.getByRole('button',{name:'Folosește imaginea anterioară'}));
  expect(await screen.findByText(/Ai nevoie de acces de proprietar/)).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it('requires a fresh selected review for a previous image',async()=>{
  const submit=vi.fn();render(<InputBar onSubmit={submit} t={t} agent="jarvis" sessionId="selected_s" selectedTurn/>);
  usePreviousImage();
  fireEvent.click(await screen.findByLabelText(/Earlier question/));
  await waitFor(()=>expect(requests.some(row=>row.path.endsWith('/selected-prepare'))).toBe(true));
  const review=requests.find(row=>row.path.endsWith('/selected-prepare'))!;
  expectOwner('active-images');
  expect(JSON.parse(review.body!)).toMatchObject({session_id:'selected_s',active_image_handles:[active],image_digests:[]});
  await waitFor(()=>expect(screen.getByRole('button',{name:'Send'}).hasAttribute('disabled')).toBe(false));
  fireEvent.click(screen.getByRole('button',{name:'Send'}));
  expect(submit.mock.calls[0][1].active_image_handles).toEqual([active]);
});

it('waits for the selected conversation instead of falling back to legacy vision',async()=>{
  render(<InputBar onSubmit={vi.fn()} t={t} agent="jarvis" selectedTurn/>);
  fireEvent.change(screen.getByLabelText('Attach images'),{target:{files:[new File(['image'],'shot.png',{type:'image/png'})]}});
  expect(await screen.findByText('Selecting conversation…')).toBeTruthy();
  expect(screen.getByRole('button',{name:'Send'}).hasAttribute('disabled')).toBe(true);
  expect(requests).toEqual([]);
});

it('sends a reviewed selected draft to the committed chat route',async()=>{
  vi.stubGlobal('fetch',vi.fn(async(path:string,init?:{body?:string})=>{
    requests.push({path,body:init?.body});
    return new Response(JSON.stringify({ok:true,committed:true,response:'A blue square.',
      model:'vision-model',backend:'ollama',destination:'http://127.0.0.1:11434',local:true}));
  }));
  const result=await describeImages('What is shown?',{
    selected_turn:true,selected_ollama:true,images:['data:image/png;base64,AAAA'],names:['shot.png'],expected_destination:'http://127.0.0.1:11434',
    expected_binding:token,remote_ack:false,review_token:token,agent:'jarvis',session_id:'selected_s',
    active_image_handles:[],
  },new AbortController().signal);
  expect(result.text).toBe('A blue square.');
  expectOwner('selected-chat');
  expect(requests[0].path).toContain('/selected-chat');
  expect(Object.keys(JSON.parse(requests[0].body!)).sort()).toEqual([
    'active_image_handles','agent','expected_binding','expected_destination','images','prompt','remote_ack','review_token','session_id',
  ]);
});

it('does not show images loaded for a previous session after switching topics',async()=>{
  let releaseOld!:(response:Response)=>void;
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
    requests.push({path});
    if(path.includes('session_id=old_session'))return new Promise<Response>(resolve=>{releaseOld=resolve;});
    if(path.includes('session_id=new_session'))return new Response(JSON.stringify({session_id:'new_session',images:[]}));
    return new Response('{}',{status:404});
  }));
  const view=render(<InputBar onSubmit={vi.fn()} t={t} agent="jarvis" sessionId="old_session" selectedTurn/>);
  usePreviousImage();
  await waitFor(()=>expect(releaseOld).toBeTruthy());
  view.rerender(<InputBar onSubmit={vi.fn()} t={t} agent="jarvis" sessionId="new_session" selectedTurn/>);
  await act(async()=>releaseOld(new Response(JSON.stringify({session_id:'old_session',images:[{handle:active,count:1,question:'Old image'}]}))));
  await waitFor(()=>expect(screen.queryByLabelText(/Old image/)).toBeNull());
});
