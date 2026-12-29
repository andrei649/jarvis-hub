import React from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MediaGalleryPanel } from '../gap';
import { ImagesPanel } from '../panels/images';
import { cloudOptionsValid } from '../api/images';

/* H598: the owner stops a picture, reads where one comes from and asks again. The hub is a fetch that
   answers like the routes do; the panel and its client are the real ones. */
const id = 'a'.repeat(32), source = 'b'.repeat(32), sha = 'c'.repeat(64);
const png = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
const seed = { min: 0, max: 2 ** 63 };
const calls: [string, string, any][] = [];
let state: any, answers: Record<string, () => Response>;
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
const cloud = (models: string[], controls: any) => ({ enabled: true, configured: true, reachable: null, default_model: models[0], models, controls,
  model_capabilities: Object.fromEntries(models.map(model => [model, { edit: true, max_reference_images: 3, reference_kind: 'artifact_id' }])) });

beforeEach(() => {
  history.replaceState(null, '', '/v2/console/images');
  calls.length = 0;
  state = { task_id: 17, state: 'generating', artifact: null };
  answers = {};
  URL.createObjectURL = vi.fn().mockReturnValue('blob:x');
  URL.revokeObjectURL = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (path: string, options: any) => {
    calls.push([options?.method || 'GET', path, options?.body ? JSON.parse(options.body) : null]);
    if (answers[path]) return answers[path]();
    if (path === '/api/media') return reply({
      local_image: { configured: true, local: true, approval_required: true, edit: true, backend: 'comfyui', upscale: [2],
        backends: [{ id: 'comfyui', protocol: 'comfyui', models: ['m.safetensors'], edit: true, max_references: 4, upscale: [2],
          controls: { create: { width: { min: 64, max: 1024, step: 64 }, height: { min: 64, max: 1024, step: 64 }, steps: { min: 1, max: 40 }, seed, upscale: [2] },
            edit: { strength: { min: 1, max: 100 }, steps: { min: 1, max: 40 }, seed, upscale: [2] } } }] },
      cloud_image: { local: false, approval_required: true, providers: { openrouter: cloud(['openai/gpt-image-2', 'qwen/qwen-image-3-pro'], {
        'openai/gpt-image-2': { create: { size: ['1024x1024'], aspect_ratio_exact: ['1:1', '16:9'], quality: ['auto', 'low'], output_compression: { min: 0, max: 100 } } },
        'qwen/qwen-image-3-pro': { create: { size: ['1024x1024'], aspect_ratio_exact: ['1:1'], seed } } }) } } });
    if (path === '/api/media/generation-tasks/17') return reply(state);
    if (path === '/api/media/generation-tasks/18') return reply({ task_id: 18, state: 'awaiting_approval', artifact: null });
    if (path === '/api/media/generate') return reply({ reason: 'approval_required', task_id: 17 }, 202);
    if (path === '/api/media/generated/' + id) return new Response(png, { headers: { 'Content-Type': 'image/png' } });
    throw new Error('unexpected ' + path);
  }));
});
const open = async (query = '?image_task=17') => {
  history.replaceState(null, '', '/v2/console/images' + query);
  render(<ImagesPanel />);
  await act(async () => {});
};
const click = (name: string | RegExp) => act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
const posts = () => calls.filter(([method]) => method === 'POST');

it('stops the picture with one press, and says what became of it', async () => {
  answers['/api/media/generation-tasks/17/cancel'] = () => reply({ task_id: 17, state: 'cancelled', artifact: null,
    note: 'Cancelled after the request was sent. The provider may still finish the picture and charge for it.' });
  await open();
  await click('Cancel this picture');
  expect(posts().map(([, path]) => path)).toEqual(['/api/media/generation-tasks/17/cancel']);
  await screen.findByText('Cancelled.');
  expect(screen.getByText(/may still finish the picture and charge/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Cancel this picture' })).toBeNull();
});

it('shows the picture when it was made before the press, with the reason that it is kept', async () => {
  answers['/api/media/generation-tasks/17/cancel'] = () => {
    state = { task_id: 17, state: 'ready', artifact: { id, bytes: 8, width: 512, height: 512 } };
    return reply({ ok: false, reason: 'already_made', error: 'The picture was made just before you cancelled. It is kept.' }, 409);
  };
  await open();
  await click('Cancel this picture');
  expect((await screen.findByRole('alert')).textContent).toBe('The picture was made just before you cancelled. It is kept.');
  expect(await screen.findByRole('img', { name: 'Generated image' })).toBeTruthy();
});

it('does not claim a cancel that the hub did not answer', async () => {
  answers['/api/media/generation-tasks/17/cancel'] = () => { throw new TypeError('network'); };
  await open();
  await click('Cancel this picture');
  expect(screen.getByText('The hub did not answer whether it was cancelled. Check status.')).toBeTruthy();
  expect(screen.queryByText('Cancelled.')).toBeNull();
});

it.each(['failed', 'refused', 'rejected', 'cancelled', 'uncertain'])('asks again after %s with one press, as a new request to approve', async over => {
  state = { task_id: 17, state: over, artifact: null };
  answers['/api/media/generation-tasks/17/again'] = () => reply({ ok: false, reason: 'approval_required', task_id: 18 }, 202);
  await open();
  expect(posts()).toEqual([]);
  expect(Boolean(screen.queryByText(/the first may still finish, and may be charged/))).toBe(over === 'uncertain');
  await click('Ask again with the same settings');
  expect(posts().map(([, path]) => path)).toEqual(['/api/media/generation-tasks/17/again']);
  await screen.findByText('Awaiting approval in the Decision Inbox.');
  expect(new URLSearchParams(location.search).get('image_task')).toBe('18');
});

it("shows the hub's reason when it cannot be asked for again as it was", async () => {
  state = { task_id: 17, state: 'failed', artifact: null };
  answers['/api/media/generation-tasks/17/again'] = () => reply({ ok: false, reason: 'proposal_refused', error: 'The service has changed. Make a new proposal.' }, 422);
  await open();
  await click('Ask again with the same settings');
  expect(screen.getByRole('alert').textContent).toBe('The service has changed. Make a new proposal.');
});

it('tells how a picture was made and follows it to the picture it was made from', async () => {
  state = { task_id: 17, state: 'ready', artifact: { id, bytes: 8, width: 512, height: 512 } };
  const made = { recorded: true, note: '', task_id: 17, where: 'local', provider: 'comfyui', model: 'm.safetensors', prompt: 'make it night',
    options: { strength: 40 }, sources: [{ id: source, sha256: sha, url: null }], asked_by: 'pepper', asked_at: '2026-12-28T10:00:00+00:00',
    approved_by: 'admin', approved_at: '2026-12-28T10:01:00+00:00', made_at: '2026-12-28T10:02:00+00:00', artifact_id: id, sha256: sha };
  answers['/api/media/generation-tasks/17/provenance'] = () => reply(made);
  answers[`/api/media/generated/${source}/provenance`] = () => reply({ ...made, recorded: false, note: 'The origin of this picture was not recorded.',
    prompt: null, model: null, where: null, provider: null, options: {}, sources: [], approved_at: null, asked_at: null, made_at: null });
  await open();
  await screen.findByRole('img', { name: 'Generated image' });
  expect(calls.some(([, path]) => path.includes('provenance'))).toBe(false);
  await act(async () => { const box = screen.getByText('How this was made').closest('details')!; box.open = true; fireEvent(box, new Event('toggle')); });
  await screen.findByText('make it night');
  for (const said of ['on this computer · comfyui', 'm.safetensors', 'strength 40', /admin/]) expect(screen.getByText(said)).toBeTruthy();
  await click(source);
  expect(await screen.findByText('The origin of this picture was not recorded.')).toBeTruthy();
  expect(screen.queryByText('make it night')).toBeNull();
});

it('offers the settings that the hub publishes for the chosen model, and sends only those', async () => {
  await open('');
  const type = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
  type('Image prompt', 'a boat');
  type('Width', '100');                                  // not a step of 64
  expect((screen.getByRole('button', { name: 'Propose image' }) as HTMLButtonElement).disabled).toBe(true);
  type('Width', '768'); type('Seed', '7');
  await click('Propose image');
  expect(posts()[0][2]).toEqual({ kind: 'image', prompt: 'a boat', cloud: false, width: 768, seed: 7 });
  await click('New proposal');
  type('Image provider', 'cloud'); type('Image prompt', 'a boat'); type('Aspect ratio', '16:9'); type('Compression', '80');
  type('Cloud image model', 'qwen/qwen-image-3-pro');    // which has no 16:9 here and no compression, but a seed
  expect(screen.queryByLabelText('Compression')).toBeNull();
  await click('Propose image');
  expect(posts()[1][2]).toEqual({ kind: 'image', prompt: 'a boat', cloud: true, size: '1024x1024', backend: 'openrouter', model: 'qwen/qwen-image-3-pro', seed: 7 });
});

it('accepts every FAL model that the hub lists, and a seed and steps for it', () => {
  for (const model of ['fal-ai/flux-2-pro', 'openai/gpt-image-2.5/flare/text-to-image', 'bytedance/seedream/v5/pro/text-to-image'])
    expect(cloudOptionsValid({ size: '1024x1024', backend: 'fal', model, seed: 1, steps: 8 })).toBe(true);
  for (const wrong of [{ steps: 41 }, { seed: -1 }, { creativity: 'low' }])
    expect(cloudOptionsValid({ size: '1024x1024', backend: 'fal', model: 'fal-ai/flux-2-pro', ...wrong })).toBe(false);
});

it('tells how a picture was made in the gallery too, and only for one that Nerva made', async () => {
  answers['/api/media/catalog?limit=50'] = () => reply({ enabled: true, stats: {}, items: [
    { id: 'md-1', source: 'generated', kind: 'image', prompt: 'a boat', available: false, artifact_id: id },
    { id: 'att-1', source: 'attachment', kind: 'image', prompt: '', available: false }] });
  answers[`/api/media/generated/${id}/provenance`] = () => reply({ recorded: true, note: '', prompt: 'a boat at night', options: {}, sources: [], artifact_id: id, sha256: sha });
  render(<MediaGalleryPanel />);
  const [box] = await screen.findAllByText('How this was made');
  expect(screen.getAllByText('How this was made')).toHaveLength(1);
  await act(async () => { const details = box.closest('details')!; details.open = true; fireEvent(details, new Event('toggle')); });
  expect(await screen.findByText('a boat at night')).toBeTruthy();
});
