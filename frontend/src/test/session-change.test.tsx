import React from 'react';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import App from '../app';
import {sessionChange} from '../chat-window';
import {composerSend} from '../home/talk/test-support';

vi.mock('../voice', () => ({useVoice: () => ({active:false, toggle:()=>{}})}));
vi.mock('../mesh', () => ({NeuralMesh:()=>null, isExecutingAgent:()=>false}));
vi.mock('../api/loaders', () => ({loadJarvisData:async()=>({}), createLatestRefreshRunner:()=>({refresh:()=>{},stop:()=>{}})}));
vi.mock('../api/live', () => ({PREVIEW_MODE_LIVE_KEYS:{},useLiveModes:()=>({live:{}})}));
vi.mock('../analytics', () => ({initAnalytics:()=>{},trackPageview:()=>{}}));
vi.mock('../gap', () => ({FirstRunGate:()=>null}));

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen','1');
  history.replaceState(null,'','/v2/chat');
});
afterEach(() => {cleanup(); vi.unstubAllGlobals();});

it.each([
  ['/new', 'fresh'], ['/new Trip notes', 'fresh'], ['/reset', 'fresh'], ['/topic new', 'fresh'], ['/topic', null],
  ['/undo', 'copy'], ['/undo 3', 'copy'], ['/retry', 'copy'], ['/compress --keep 2', 'copy'],
  ['/compress --preview', null], ['/newer', null], ['say /undo', null], ['/status', null],
])('reads %s as %s', (text, change) => {
  expect(sessionChange(text)).toBe(change);
});

/** Send *command* to a hub that answers from another session, whose saved turns are *turns*. */
async function run(command:string, reply:string, turns:unknown[], notices:unknown[] = [], end:object = {}) {
  vi.stubGlobal('fetch', vi.fn(async (path:string) => {
    if (path === '/chat/stream') return new Response('data: ' + JSON.stringify({type:'end', agent:'jarvis', text:reply,
      session_id:'moved', session_instance:'moved-1', notices, ...end}) + '\n\n', {headers:{'Content-Type':'text/event-stream'}});
    if (String(path).includes('moved')) return new Response(JSON.stringify({session:'moved', session_instance:'moved-1', turns}));
    return new Response('{}');
  }));
  render(<App />);
  await screen.findByLabelText('Attach images');
  fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:command}});
  fireEvent.click(composerSend());
}

it('keeps the state and the removed prompt on screen beside the reloaded conversation', async () => {
  await run('/undo 2', 'Removed the last 2 exchanges. Session: moved. Removed prompt, to edit and send again: Plan B',
    [{role:'user', content:'Kept question'}, {role:'assistant', content:'Kept answer'}]);
  await screen.findByText('Kept answer');
  await waitFor(() => expect(document.body.textContent).toContain('to edit and send again: Plan B'));
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('moved');
});

it('shows a retried reply once, with the note that says where the conversation is', async () => {
  await run('/retry', 'Second answer', [{role:'user', content:'Same question'}, {role:'assistant', content:'Second answer'}],
    [{code:'session.retry', text:'Sent your last message again. Session: moved.'}]);
  await screen.findByText('Same question');
  await screen.findByText(/Sent your last message again/);
  expect(screen.getAllByText('Second answer')).toHaveLength(1);
});

it('keeps the failure of a retried message on screen in the conversation it moved to', async () => {
  await run('/retry', 'Internal failure', [{role:'user', content:'First question'}, {role:'assistant', content:'First answer'}],
    [{code:'session.retry', text:'Sent your last message again. Session: moved.'}], {outcome:null});
  await screen.findByText('First answer');
  await screen.findByText(/Sent your last message again/);
  expect(screen.getAllByText('Internal failure')).toHaveLength(1);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('moved');
});
