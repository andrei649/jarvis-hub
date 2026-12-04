import { createHash, webcrypto } from 'node:crypto';
import { afterEach, expect, it, vi } from 'vitest';
import { apiFetchOnce } from '../api/client';
import { referencePng } from '../api/images';

vi.mock('../api/client', () => ({apiFetchOnce:vi.fn()}));
afterEach(() => {vi.unstubAllGlobals();vi.resetAllMocks();});

it('hashes the exact authenticated PNG response bytes and reads original dimensions', async () => {
  vi.stubGlobal('crypto',webcrypto);
  const bytes = new Uint8Array([137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,
    0,0,1,44,0,0,0,200,1,2,3]);
  vi.mocked(apiFetchOnce).mockResolvedValue(new Response(bytes,{headers:{'content-type':'image/png'}}));
  const id = 'a'.repeat(32);
  const result = await referencePng(id);
  expect(result.width).toBe(300);
  expect(result.height).toBe(200);
  expect(result.sha256).toBe(createHash('sha256').update(bytes).digest('hex'));
  expect(new Uint8Array(await result.blob.arrayBuffer())).toEqual(bytes);
  expect(apiFetchOnce).toHaveBeenCalledWith('/api/media/generated/'+id,
    expect.objectContaining({admin:true,accept:'image/png',signal:expect.any(AbortSignal)}));
});
