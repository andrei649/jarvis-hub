import { beforeEach, describe, expect, it, vi } from 'vitest';
import { imageStatus, imageTask, proposeImage, imageBlob } from '../api/images';
import { apiFetchOnce } from '../api/client';

const id = 'a'.repeat(32);
const artifact = { id, bytes: 8, width: 512, height: 512 };
const png = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
beforeEach(() => { localStorage.clear(); vi.stubGlobal('fetch', vi.fn()); });

describe('owner image transport', () => {
  it.each(['/\n/evil.invalid/', '/\t/evil.invalid/', '/\r/evil.invalid/'])('refuses URL control normalization before attaching credentials', async path => {
    expect(new URL(path, 'http://localhost').origin).toBe('http://evil.invalid');
    localStorage.setItem('hud.admin_token', 'owner-secret');
    await expect(apiFetchOnce(path, { admin: true })).rejects.toThrow('same-origin path required');
    expect(fetch).not.toHaveBeenCalled();
  });
  it('sends the exact local prompt once and keeps credentials in headers', async () => {
    localStorage.setItem('hud.user_token', 'user-secret');
    localStorage.setItem('hud.admin_token', 'owner-secret');
    vi.mocked(fetch).mockResolvedValue(reply({ reason: 'approval_required', task_id: 17 }, 202));
    expect(await proposeImage(' A tree\nwith rain ')).toBe(17);
    expect(fetch).toHaveBeenCalledTimes(1);
    const [path, options] = vi.mocked(fetch).mock.calls[0];
    expect(path).toBe('/api/media/generate');
    expect(JSON.parse(options.body as string)).toEqual({ kind: 'image', prompt: ' A tree\nwith rain ', cloud: false });
    expect(options.headers).toMatchObject({ 'X-User-Token': 'user-secret', 'X-Admin-Token': 'owner-secret' });
    expect(options.redirect).toBe('error');
  });
  it.each([401, 403])('never retries a proposal on auth failure %s', async status => {
    localStorage.setItem('hud.user_token', 'old-token');
    vi.mocked(fetch).mockResolvedValue(reply({ reason: 'PRIVATE' }, status));
    await expect(proposeImage('tree')).rejects.toMatchObject({ code: 'auth' });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it.each([reply({ task_id: 17 }, 202), reply({ reason: 'approval_required', task_id: true }, 202), reply({ reason: 'PRIVATE' }, 500)])('treats ambiguous proposal responses as uncertain without retry', async response => {
    vi.mocked(fetch).mockResolvedValue(response);
    await expect(proposeImage('tree')).rejects.toMatchObject({ code: 'uncertain' });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it('does not claim a paused 200 response was queued', async () => {
    vi.mocked(fetch).mockResolvedValue(reply({ paused: true, ok: false }));
    await expect(proposeImage('tree')).rejects.toMatchObject({ code: 'refused' });
  });
  it('reads configured status without inventing reachability', async () => {
    vi.mocked(fetch).mockResolvedValue(reply({ local_image: { configured: true, local: true, approval_required: true, edit: true, reachable: null, reason: 'PRIVATE' } }));
    expect(await imageStatus()).toEqual({ configured: true, edit: true });
  });
  it('still reports a usable generator on a hub that predates image editing', async () => {
    // The defect this pins is the one worth avoiding: requiring a new capability flag
    // would take generation down on an older hub in order to advertise editing.
    vi.mocked(fetch).mockResolvedValue(reply({ local_image: { configured: true, local: true, approval_required: true } }));
    expect(await imageStatus()).toEqual({ configured: true, edit: false });
  });
  it.each([{ edit: 'yes' }, { edit: 1 }, { edit: null }])('treats a non-boolean edit flag as no edit support', async extra => {
    vi.mocked(fetch).mockResolvedValue(reply({ local_image: { configured: true, local: true, approval_required: true, ...extra } }));
    expect((await imageStatus()).edit).toBe(false);
  });
  it('sends an edit as a reference id and a strength alongside the prompt', async () => {
    vi.mocked(fetch).mockResolvedValue(reply({ reason: 'approval_required', task_id: 21 }, 202));
    expect(await proposeImage('make it snow', { reference: id, strength: 35 })).toBe(21);
    expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1].body as string))
      .toEqual({ kind: 'image', prompt: 'make it snow', cloud: false, reference: id, strength: 35 });
  });
  it.each([
    { reference: '../../etc/passwd', strength: 50 },
    { reference: '/var/lib/nerva/media/generated/' + id + '.png', strength: 50 },
    { reference: id.toUpperCase(), strength: 50 },
    { reference: 'a'.repeat(31), strength: 50 },
    { reference: id, strength: 0 },
    { reference: id, strength: 101 },
    { reference: id, strength: 35.5 },
  ])('refuses an invalid edit tuple without reaching the network', async edit => {
    await expect(proposeImage('make it snow', edit as any)).rejects.toMatchObject({ code: 'refused' });
    expect(fetch).not.toHaveBeenCalled();
  });
  it('rejects malformed configuration instead of treating strings as booleans', async () => {
    vi.mocked(fetch).mockResolvedValue(reply({ local_image: { configured: 'yes' } }));
    await expect(imageStatus()).rejects.toMatchObject({ code: 'unavailable' });
  });
  it.each([
    { status: 401, type: 'application/json' }, { status: 500, type: 'application/json' },
    { status: 200, type: 'text/html' },
  ])('aborts an unread stalled response after status or MIME refusal', async ({ status, type }) => {
    vi.mocked(fetch).mockResolvedValue(new Response(new ReadableStream(), { status, headers: { 'Content-Type': type } }));
    await expect(imageStatus()).rejects.toBeTruthy();
    expect(vi.mocked(fetch).mock.calls[0][1].signal.aborted).toBe(true);
  });
  it.each(['../secret', '', 'A'.repeat(32), 'https://evil.invalid/x'])('rejects artifact ID %s before any request', async bad => {
    await expect(imageBlob({ ...artifact, id: bad })).rejects.toMatchObject({ code: 'unavailable' });
    expect(fetch).not.toHaveBeenCalled();
  });
  it('downloads PNG bytes through authenticated fetch and ignores backend URLs', async () => {
    localStorage.setItem('hud.user_token', 'user-secret');
    vi.mocked(fetch).mockResolvedValue(new Response(png, { headers: { 'Content-Type': 'image/png' } }));
    const blob = await imageBlob({ ...artifact, url: 'https://evil.invalid' } as any);
    expect(blob.size).toBe(8);
    expect(blob.type).toBe('image/png');
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe(`/api/media/generated/${id}`);
    expect(vi.mocked(fetch).mock.calls[0][1].headers).toMatchObject({ 'X-User-Token': 'user-secret' });
  });
  it.each([
    new Response(png, { headers: { 'Content-Type': 'text/html' } }),
    new Response('not a PNG', { headers: { 'Content-Type': 'image/png' } }),
    new Response(png, { headers: { 'Content-Type': 'image/png', 'Content-Length': '16777217' } }),
    new Response(new Uint8Array(9), { headers: { 'Content-Type': 'image/png' } }),
  ])('rejects wrong type, signature or bounded length', async response => {
    vi.mocked(fetch).mockResolvedValue(response);
    await expect(imageBlob(artifact)).rejects.toMatchObject({ code: 'unavailable' });
  });
  it('aborts a stalled body read and cancels its reader', async () => {
    const cancelled = vi.fn();
    vi.mocked(fetch).mockResolvedValue(new Response(new ReadableStream({ cancel: cancelled }), { headers: { 'Content-Type': 'image/png' } }));
    const controller = new AbortController();
    const result = imageBlob(artifact, controller.signal);
    await new Promise(resolve => setTimeout(resolve, 0));
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: 'AbortError' });
    expect(cancelled).toHaveBeenCalledOnce();
  });
  it.each([
    { task_id: 18, state: 'ready', artifact },
    { task_id: 17, state: 'ready', artifact: { ...artifact, id: '../secret' } },
    { task_id: 17, state: 'ready', artifact: { ...artifact, bytes: true } },
    { task_id: 17, state: 'running', artifact: null },
    { task_id: 17, state: 'queued', artifact },
  ])('rejects malformed task projections', async value => {
    vi.mocked(fetch).mockResolvedValue(reply(value));
    await expect(imageTask(17)).rejects.toMatchObject({ code: 'unavailable' });
  });
  it('only exposes validated task fields', async () => {
    vi.mocked(fetch).mockResolvedValue(reply({ task_id: 17, state: 'ready', artifact: { ...artifact, path: 'PRIVATE' }, payload: 'PRIVATE' }));
    expect(await imageTask(17)).toEqual({ task_id: 17, state: 'ready', artifact, enhance_available: false });
  });
  it("passes on the hub's sentence about the chat model, and nothing that is not a text", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(reply({ task_id: 17, state: 'refused', artifact: null, note: 'Not started: busy.' }));
    expect(await imageTask(17)).toEqual({ task_id: 17, state: 'refused', artifact: null, enhance_available: false, note: 'Not started: busy.' });
    vi.mocked(fetch).mockResolvedValueOnce(reply({ task_id: 17, state: 'ready', artifact, note: { html: '<b>' } }));
    expect(await imageTask(17)).toEqual({ task_id: 17, state: 'ready', artifact, enhance_available: false });
  });
  it('accepts only the finite failed projection with no artifact or leaked provider detail', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(reply({ task_id: 17, state: 'failed', artifact: null, reason: 'PRIVATE', prompt: 'PRIVATE' }));
    expect(await imageTask(17)).toEqual({ task_id: 17, state: 'failed', artifact: null, enhance_available: false });
    for (const value of [
      { task_id: 17, state: 'failed', artifact },
      { task_id: 18, state: 'failed', artifact: null },
      { task_id: 17, state: 'failure', artifact: null },
    ]) {
      vi.mocked(fetch).mockResolvedValueOnce(reply(value));
      await expect(imageTask(17)).rejects.toMatchObject({ code: 'unavailable' });
    }
    expect(fetch).toHaveBeenCalledTimes(4);
  });
});

it('binds configured backend, model, reference blend and upscale in one proposal', async () => {
  vi.mocked(fetch).mockResolvedValue(reply({ reason: 'approval_required', task_id: 18 }, 202));
  await proposeImage('blend', { references: [id, 'b'.repeat(32)], strength: 40, backend: 'studio', model: 'b.safetensors', upscale: 2 });
  expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1].body as string)).toEqual({kind:'image', cloud:false, prompt:'blend', references:[id,'b'.repeat(32)], strength:40, backend:'studio', model:'b.safetensors', upscale:2});
});

const cloudCapability = {configured:true, provider:'openai', model:'gpt-image-1.5', local:false, approval_required:true, reachable:null, sizes:['1024x1024','1536x1024','1024x1536'], qualities:['low','medium','high']};
it('reads cloud independently of unavailable local metadata', async()=>{
  vi.mocked(fetch).mockResolvedValue(reply({local_image:{configured:false},cloud_image:cloudCapability}));
  expect((await imageStatus()).cloud?.configured).toBe(true);
});
it('does not enable malformed cloud metadata', async()=>{
  vi.mocked(fetch).mockResolvedValue(reply({local_image:{configured:true,local:true,approval_required:true},cloud_image:{...cloudCapability,model:'other'}}));
  expect((await imageStatus()).cloud).toBeUndefined();
});
it('sends exact finite cloud body without inherited local controls', async()=>{
  const {proposeCloudImage}=await import('../api/images');
  vi.mocked(fetch).mockResolvedValue(reply({reason:'approval_required',task_id:23},202));
  expect(await proposeCloudImage(' exact prompt ',{size:'1536x1024',quality:'high'})).toBe(23);
  expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1].body as string)).toEqual({kind:'image',cloud:true,prompt:' exact prompt ',size:'1536x1024',quality:'high'});
  expect(fetch).toHaveBeenCalledTimes(1);
});
it.each([{size:'auto',quality:'low'},{size:'1024x1024',quality:'low',reference:id}])('refuses unsupported cloud options before request',async options=>{
  const {proposeCloudImage}=await import('../api/images');
  await expect(proposeCloudImage('prompt',options as any)).rejects.toMatchObject({code:'refused'});
  expect(fetch).not.toHaveBeenCalled();
});
it('never retries an ambiguous cloud proposal',async()=>{
  const {proposeCloudImage}=await import('../api/images');
  vi.mocked(fetch).mockRejectedValue(new TypeError('lost response'));
  await expect(proposeCloudImage('prompt',{size:'1024x1024',quality:'low'})).rejects.toMatchObject({code:'uncertain'});
  expect(fetch).toHaveBeenCalledTimes(1);
});
it('reads local protocol capabilities and non-checkpoint models without probing',async()=>{
  const backend={id:'studio',models:['studio/image-v1'],protocol:'openai_images',edit:false,max_references:0,upscale:[]};
  vi.mocked(fetch).mockResolvedValue(reply({local_image:{configured:true,local:true,approval_required:true,backend:'studio',edit:false,backends:[backend]}}));
  expect(await imageStatus()).toMatchObject({configured:true,backend:'studio',backends:[backend]});
  expect(fetch).toHaveBeenCalledTimes(1);
});
it('proposes a configured local model with its exact backend selector',async()=>{
  vi.mocked(fetch).mockResolvedValue(reply({reason:'approval_required',task_id:23},202));
  expect(await proposeImage('tree',{backend:'studio',model:'studio/image-v1'})).toBe(23);
  expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1].body as string)).toEqual({kind:'image',cloud:false,prompt:'tree',backend:'studio',model:'studio/image-v1'});
});
it.each(['bad model','a\nmodel','a'.repeat(174)])('refuses malformed local model %s before submission',async model=>{
  await expect(proposeImage('tree',{backend:'studio',model})).rejects.toMatchObject({code:'refused'});
  expect(fetch).not.toHaveBeenCalled();
});
