import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ImagesPanel } from '../panels/images';
import * as api from '../api/images';
// `editValid` is the real predicate, not a stub: the panel's submit gate is the thing
// under test, and a stubbed validator would let an invalid reference through it.
vi.mock('../api/images', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/images')>()),
  imageStatus: vi.fn(), proposeCloudImage: vi.fn(), proposeImage: vi.fn(), imageTask: vi.fn(), imageBlob: vi.fn(), referencePng: vi.fn(),
}));
const artifact = { id: 'a'.repeat(32), bytes: 8, width: 512, height: 512 };
beforeEach(() => {
  vi.resetAllMocks();
  history.replaceState(null,"","/");
  window.__NERVA_BASE_PATH__ = "";
  vi.mocked(api.proposeCloudImage).mockResolvedValue(17);
  vi.mocked(api.imageStatus).mockResolvedValue({ configured: true, edit: true });
  vi.mocked(api.proposeImage).mockResolvedValue(17);
  vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'awaiting_approval', artifact: null });
  vi.mocked(api.imageBlob).mockResolvedValue(new Blob(['png'], { type: 'image/png' }));
  vi.mocked(api.referencePng).mockResolvedValue({blob:new Blob(['png'],{type:'image/png'}),width:512,height:512,sha256:'b'.repeat(64)});
  URL.createObjectURL = vi.fn().mockReturnValue('blob:owned-image');
  URL.revokeObjectURL = vi.fn();
});
async function propose() {
  await waitFor(() => expect(screen.getByText(/configured · connection untested/i)).toBeTruthy());
  fireEvent.change(screen.getByRole('textbox', { name: 'Image prompt' }), { target: { value: 'A rain-soaked tree' } });
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Propose image' })); });
}
describe('Images panel', () => {
  it('separates exact prompt proposal from existing inbox approval', async () => {
    history.replaceState({preserved:'state'},'', '/v2/console/images?other=kept#anchor');
    render(<ImagesPanel />); await propose();
    await screen.findByText(/Awaiting approval/);
    // Third argument, and a null second one: a plain proposal carries no edit tuple.
    expect(api.proposeImage).toHaveBeenCalledWith('A rain-soaked tree', null, expect.any(AbortSignal));
    expect(screen.getByRole('link', { name: 'Open Decision Inbox' }).getAttribute('href')).toBe('/v2/console/decision-inbox');
    expect(screen.queryByRole('button', { name: /approve/i })).toBeNull();
    expect(screen.getByText('A rain-soaked tree')).toBeTruthy();
    expect(api.imageBlob).not.toHaveBeenCalled();
    expect(new URLSearchParams(location.search).get('image_task')).toBe('17');
    expect(new URLSearchParams(location.search).get('other')).toBe('kept');
    expect(location.hash).toBe('#anchor');expect(history.state).toEqual({preserved:'state'});
  });
  it('does not offer generation when configuration is disabled', async () => {
    vi.mocked(api.imageStatus).mockResolvedValue({ configured: false, edit: true });
    render(<ImagesPanel />);
    await screen.findByText(/Local image generation is disabled/);
    expect((screen.getByRole('button', { name: 'Propose image' }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.proposeImage).not.toHaveBeenCalled();
  });
  it('says what became of the chat model under the state of the picture', async () => {
    vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'refused', artifact: null, note: 'Not started: the chat model did not unload.' });
    render(<ImagesPanel />); await propose();
    await screen.findByText('Not started: the chat model did not unload.');
    expect(screen.getByText('Execution refused.')).toBeTruthy();
  });
  it('leaves a lost POST response uncertain with no automatic resubmit', async () => {
    vi.mocked(api.proposeImage).mockRejectedValue({ code: 'uncertain', message: 'PRIVATE' });
    render(<ImagesPanel />); await propose();
    await screen.findByText(/Proposal response lost or unclear/);
    expect(screen.queryByText('PRIVATE')).toBeNull();
    expect(api.proposeImage).toHaveBeenCalledTimes(1);
    expect(api.imageTask).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Propose image' })).toBeNull();
  });
  it('shows a verified provider-response failure separately from uncertainty without reading PNG or proposing again', async () => {
    vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'failed', artifact: null } as api.ImageTask);
    render(<ImagesPanel />); await propose();
    await screen.findByText(/Provider response failed; no usable image was verified/);
    expect(screen.queryByText(/Result uncertain/)).toBeNull();
    expect(api.imageBlob).not.toHaveBeenCalled();
    expect(api.proposeImage).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('img', { name: 'Generated image' })).toBeNull();
  });
  it('removes a previous preview when a manual task check reports failed', async () => {
    vi.mocked(api.imageTask).mockResolvedValueOnce({ task_id: 17, state: 'ready', artifact })
      .mockResolvedValueOnce({ task_id: 17, state: 'failed', artifact: null } as api.ImageTask);
    render(<ImagesPanel />); await propose();
    await screen.findByRole('img', { name: 'Generated image' });
    fireEvent.click(screen.getByRole('button', { name: 'Check status' }));
    await screen.findByText(/Provider response failed; no usable image was verified/);
    expect(screen.queryByRole('img', { name: 'Generated image' })).toBeNull();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:owned-image');
    expect(api.imageBlob).toHaveBeenCalledTimes(1);
    expect(api.proposeImage).toHaveBeenCalledTimes(1);
  });
  it('uses a validated artifact blob for preview and download, and revokes on unmount', async () => {
    vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'ready', artifact });
    const { unmount } = render(<ImagesPanel />); await propose();
    await screen.findByRole('img', { name: 'Generated image' });
    expect(screen.getByRole('img').getAttribute('src')).toBe('blob:owned-image');
    expect(screen.getByRole('link', { name: 'Download PNG' }).getAttribute('href')).toBe('blob:owned-image');
    expect(api.imageBlob).toHaveBeenCalledWith(artifact, expect.any(AbortSignal));
    unmount(); expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:owned-image');
  });
  it('stops watching without cancelling or resubmitting the server task', async () => {
    render(<ImagesPanel />); await propose(); await screen.findByText(/Awaiting approval/);
    fireEvent.click(screen.getByRole('button', { name: 'Stop watching' }));
    expect(screen.getByText(/Watching stopped; the server task may continue/)).toBeTruthy();
    expect(api.imageTask).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.imageTask).mock.calls[0][1].aborted).toBe(true);
    expect(api.proposeImage).toHaveBeenCalledTimes(1);
  });
  it('ignores late task responses after choosing a new proposal', async () => {
    let resolve: (value: api.ImageTask) => void;
    vi.mocked(api.imageTask).mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    render(<ImagesPanel />); await propose();
    await waitFor(() => expect(api.imageTask).toHaveBeenCalledOnce());
    fireEvent.click(screen.getByRole('button', { name: 'New proposal' }));
    expect(new URLSearchParams(location.search).get('image_task')).toBeNull();
    await act(async () => resolve({ task_id: 17, state: 'ready', artifact }));
    expect(api.imageBlob).not.toHaveBeenCalled();
    expect(screen.queryByRole('img')).toBeNull();
  });
  it('ignores late image bytes and creates no URL after unmount', async () => {
    vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'ready', artifact });
    let resolve: (value: Blob) => void;
    vi.mocked(api.imageBlob).mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    const { unmount } = render(<ImagesPanel />); await propose();
    await waitFor(() => expect(api.imageBlob).toHaveBeenCalledOnce()); unmount();
    await act(async () => resolve(new Blob(['late'])));
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
  it('shows auth failure without raw server text or automatic read retry', async () => {
    vi.mocked(api.imageTask).mockRejectedValue({ code: 'auth', message: 'PRIVATE' });
    render(<ImagesPanel />); await propose();
    await screen.findByText(/Owner authentication required/);
    expect(screen.queryByText('PRIVATE')).toBeNull();
    expect(api.imageTask).toHaveBeenCalledOnce();
    expect(api.proposeImage).toHaveBeenCalledOnce();
  });
  it('can resume an existing task after reopening without making another proposal', async () => {
    render(<ImagesPanel />);
    fireEvent.change(screen.getByRole('textbox', { name: 'Existing image task ID' }), { target: { value: '17' } });
    fireEvent.click(screen.getByRole('button', { name: 'Watch existing task' }));
    await screen.findByText(/Awaiting approval/);
    expect(api.imageTask).toHaveBeenCalledWith(17, expect.any(AbortSignal));
    expect(api.proposeImage).not.toHaveBeenCalled();
  });
  it('sends an edit as a reference id and a strength, never a path', async () => {
    render(<ImagesPanel />);
    await waitFor(() => expect(screen.getByText(/configured · connection untested/i)).toBeTruthy());
    fireEvent.click(screen.getByRole('radio', { name: /edit an image/i }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Image prompt' }), { target: { value: 'make it snow' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'Reference artifact ID' }), { target: { value: artifact.id } });
    fireEvent.change(screen.getByRole('slider', { name: 'Change strength' }), { target: { value: '35' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Propose edit' })); });
    expect(api.proposeImage).toHaveBeenCalledWith(
      'make it snow', { reference: artifact.id, strength: 35 }, expect.any(AbortSignal));
  });
  it.each(['', 'not-a-reference', 'A'.repeat(32), 'a'.repeat(31)])(
    'refuses to propose an edit whose reference is %s', async value => {
      render(<ImagesPanel />);
      await waitFor(() => expect(screen.getByText(/configured · connection untested/i)).toBeTruthy());
      fireEvent.click(screen.getByRole('radio', { name: /edit an image/i }));
      fireEvent.change(screen.getByRole('textbox', { name: 'Image prompt' }), { target: { value: 'make it snow' } });
      fireEvent.change(screen.getByRole('textbox', { name: 'Reference artifact ID' }), { target: { value } });
      expect((screen.getByRole('button', { name: 'Propose edit' }) as HTMLButtonElement).disabled).toBe(true);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Propose edit' })); });
      expect(api.proposeImage).not.toHaveBeenCalled();
    });
  it('offers no edit controls when the hub does not report the capability', async () => {
    vi.mocked(api.imageStatus).mockResolvedValue({ configured: true, edit: false });
    render(<ImagesPanel />);
    await waitFor(() => expect(screen.getByText(/configured · connection untested/i)).toBeTruthy());
    expect(screen.queryByRole('radio', { name: /edit an image/i })).toBeNull();
    expect(screen.queryByRole('textbox', { name: 'Reference artifact ID' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Propose image' })).toBeTruthy();
  });
  it('carries a finished image straight into an edit of itself', async () => {
    vi.mocked(api.imageTask).mockResolvedValue({ task_id: 17, state: 'ready', artifact });
    render(<ImagesPanel />); await propose();
    await screen.findByRole('img', { name: 'Generated image' });
    fireEvent.click(screen.getByRole('button', { name: 'Edit this image' }));
    expect((screen.getByRole('textbox', { name: 'Reference artifact ID' }) as HTMLInputElement).value).toBe(artifact.id);
    expect(api.proposeImage).toHaveBeenCalledTimes(1);
  });
  it.each(['0', '9007199254740992'])('does not read invalid existing task ID %s', async value => {
    render(<ImagesPanel />);
    fireEvent.change(screen.getByRole('textbox', { name: 'Existing image task ID' }), { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: 'Watch existing task' }));
    expect(api.imageTask).not.toHaveBeenCalled();
    expect(api.proposeImage).not.toHaveBeenCalled();
  });
});

it('offers configured backend/model selection and explicit 2x upscale', async () => {
  vi.mocked(api.imageStatus).mockResolvedValue({configured:true, edit:true, backends:[{id:'comfyui',models:['a.safetensors','b.safetensors']}], max_references:4, upscale:[2]});
  render(<ImagesPanel />);
  fireEvent.change(await screen.findByLabelText('Image backend'), {target:{value:'comfyui'}});
  fireEvent.change(screen.getByLabelText('Image model'), {target:{value:'b.safetensors'}});
  fireEvent.click(screen.getByLabelText('2× bicubic upscale'));
  fireEvent.change(screen.getByLabelText('Image prompt'), {target:{value:'mountains'}});
  fireEvent.click(screen.getByRole('button',{name:'Propose image'}));
  await waitFor(() => expect(api.proposeImage).toHaveBeenCalledWith('mountains', {backend:'comfyui',model:'b.safetensors',upscale:2}, expect.any(AbortSignal)));
});

it('cloud mode creates an immutable proposal without local edit controls',async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue({configured:true,edit:true,upscale:[2],cloud:{configured:true,provider:'openai',model:'gpt-image-1.5'}});
  render(<ImagesPanel/>); await screen.findByLabelText('Image provider');
  fireEvent.click(screen.getByLabelText('Edit an image'));
  fireEvent.click(screen.getByLabelText('2× bicubic upscale'));
  fireEvent.change(screen.getByLabelText('Image provider'),{target:{value:'cloud'}});
  expect(screen.queryByLabelText('Reference artifact ID')).toBeNull();
  expect(screen.queryByLabelText('2× bicubic upscale')).toBeNull();
  fireEvent.change(screen.getByLabelText('Image prompt'),{target:{value:'cloud prompt'}});
  fireEvent.change(screen.getByLabelText('Cloud image size'),{target:{value:'1536x1024'}});
  fireEvent.click(screen.getByRole('button',{name:'Propose image'}));
  await waitFor(()=>expect(api.proposeCloudImage).toHaveBeenCalledWith('cloud prompt',{size:'1536x1024',quality:'low'},expect.any(AbortSignal)));
  expect(api.proposeImage).not.toHaveBeenCalled();
});
it('task return query watches existing cloud task without submitting',async()=>{
  window.__NERVA_BASE_PATH__='/nerva';
  history.replaceState(null,'','/nerva/v2/console/images?image_task=17');
  render(<ImagesPanel/>);
  await waitFor(()=>expect(api.imageTask).toHaveBeenCalledWith(17,expect.any(AbortSignal)));
  expect(api.proposeImage).not.toHaveBeenCalled();expect(api.proposeCloudImage).not.toHaveBeenCalled();
  expect(screen.getByRole('link',{name:'Open Decision Inbox'}).getAttribute('href')).toBe('/nerva/v2/console/decision-inbox');
});

const providerCapabilities: api.ImageCapability = {
  configured:true, backend:'comfyui', edit:true, max_references:4, upscale:[2],
  backends:[
    {id:'comfyui', models:['a.safetensors'], protocol:'comfyui', edit:true, max_references:4, upscale:[2]},
    {id:'studio', models:['studio/image-v1'], protocol:'openai_images', edit:false, max_references:0, upscale:[]},
  ],
};
it('switching to a generate-only service clears incompatible edit and upscale state', async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue(providerCapabilities);
  render(<ImagesPanel/>);
  fireEvent.click(await screen.findByLabelText('Edit an image'));
  fireEvent.change(screen.getByLabelText('Reference artifact ID'),{target:{value:artifact.id}});
  fireEvent.click(screen.getByLabelText('2× bicubic upscale'));
  fireEvent.change(screen.getByLabelText('Image backend'),{target:{value:'studio'}});
  expect(screen.queryByLabelText('Edit an image')).toBeNull();
  expect(screen.queryByLabelText('Reference artifact ID')).toBeNull();
  expect(screen.queryByLabelText('2× bicubic upscale')).toBeNull();
  expect(screen.queryByText(/20 steps · random seed/)).toBeNull();
  fireEvent.change(screen.getByLabelText('Image model'),{target:{value:'studio/image-v1'}});
  fireEvent.change(screen.getByLabelText('Image prompt'),{target:{value:'mountains'}});
  fireEvent.click(screen.getByRole('button',{name:'Propose image'}));
  await waitFor(()=>expect(api.proposeImage).toHaveBeenCalledWith('mountains',{backend:'studio',model:'studio/image-v1'},expect.any(AbortSignal)));
});
it('uses the configured default service model and capabilities', async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue({...providerCapabilities,backend:'studio',edit:false,upscale:[]});
  render(<ImagesPanel/>);
  await screen.findByLabelText('Image model');
  expect(screen.getByRole('option',{name:'studio/image-v1'})).toBeTruthy();
  expect(screen.queryByRole('option',{name:'a.safetensors'})).toBeNull();
  expect(screen.queryByLabelText('Edit an image')).toBeNull();
  expect(screen.queryByText(/20 steps · random seed/)).toBeNull();
  fireEvent.change(screen.getByLabelText('Image backend'),{target:{value:'comfyui'}});
  expect(screen.getByLabelText('Edit an image')).toBeTruthy();
  expect(screen.getByLabelText('2× bicubic upscale')).toBeTruthy();
});

it('proposes only a verified rectangle on one local ComfyUI source', async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue(providerCapabilities);
  render(<ImagesPanel/>);
  fireEvent.click(await screen.findByLabelText('Edit an image'));
  fireEvent.change(screen.getByLabelText('Reference artifact ID'),{target:{value:artifact.id}});
  fireEvent.change(screen.getByLabelText('Image prompt'),{target:{value:'paint the window'}});
  fireEvent.click(screen.getByLabelText('Edit selected region only'));
  expect((screen.getByRole('button',{name:'Propose edit'}) as HTMLButtonElement).disabled).toBe(true);
  await screen.findByText(/Source: 512 × 512 original pixels/);
  fireEvent.change(screen.getByLabelText('Region X'),{target:{value:'20'}});
  fireEvent.change(screen.getByLabelText('Region Y'),{target:{value:'30'}});
  fireEvent.change(screen.getByLabelText('Region width'),{target:{value:'40'}});
  fireEvent.change(screen.getByLabelText('Region height'),{target:{value:'50'}});
  expect(screen.getByText(/ends at 60, 80 \(exclusive\)/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'Propose edit'}));
  await waitFor(()=>expect(api.proposeImage).toHaveBeenCalledWith('paint the window',
    {reference:artifact.id,strength:60,region:{x:20,y:30,width:40,height:50,sha256:'b'.repeat(64)}},expect.any(AbortSignal)));
});

it('keeps region editing required when the source changes or PNG read fails', async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue(providerCapabilities);
  render(<ImagesPanel/>);
  fireEvent.click(await screen.findByLabelText('Edit an image'));
  fireEvent.change(screen.getByLabelText('Reference artifact ID'),{target:{value:artifact.id}});
  fireEvent.change(screen.getByLabelText('Image prompt'),{target:{value:'paint the window'}});
  fireEvent.click(screen.getByLabelText('Edit selected region only'));
  await screen.findByText(/Source: 512 × 512 original pixels/);
  for (const [label,value] of [['Region X','20'],['Region Y','30'],['Region width','40'],['Region height','50']])
    fireEvent.change(screen.getByLabelText(label),{target:{value}});
  vi.mocked(api.referencePng).mockRejectedValueOnce({code:'unavailable'});
  fireEvent.change(screen.getByLabelText('Reference artifact ID'),{target:{value:'c'.repeat(32)}});
  await screen.findByText(/Saved source PNG is unavailable/);
  expect((screen.getByLabelText('Edit selected region only') as HTMLInputElement).checked).toBe(true);
  expect((screen.getByRole('button',{name:'Propose edit'}) as HTMLButtonElement).disabled).toBe(true);
  expect(api.proposeImage).not.toHaveBeenCalled();
});

it('does not expose region selection without a reported ComfyUI edit backend', async()=>{
  vi.mocked(api.imageStatus).mockResolvedValue({configured:true,edit:true});
  render(<ImagesPanel/>);
  fireEvent.click(await screen.findByLabelText('Edit an image'));
  expect(screen.queryByLabelText('Edit selected region only')).toBeNull();
});
