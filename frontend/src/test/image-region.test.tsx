import React from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ImageRegionEditor, ImageRegionProof } from '../panels/image-region';
import { referencePng } from '../api/images';

vi.mock('../api/images', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/images')>()), referencePng: vi.fn(),
}));
const id = 'a'.repeat(32);
const sha256 = 'b'.repeat(64);
const region = {x:10,y:15,width:20,height:30,sha256};
beforeEach(() => {
  vi.resetAllMocks();
  URL.createObjectURL = vi.fn().mockReturnValue('blob:verified-source');
  URL.revokeObjectURL = vi.fn();
  vi.mocked(referencePng).mockResolvedValue({blob:new Blob(['png']),width:100,height:80,sha256});
});

it('overlays the exact selected rectangle on matching saved PNG bytes', async () => {
  const {unmount} = render(<ImageRegionProof reference={id} region={region} />);
  await screen.findByText(/Intended region: x 10, y 15, 20 × 30 pixels of 100 × 80/);
  expect(screen.getByRole('img',{name:'Saved source image for region selection'}).getAttribute('src')).toBe('blob:verified-source');
  const overlay = document.querySelector('.image-region-overlay') as HTMLElement;
  expect(overlay.style.left).toBe('10%');
  expect(overlay.style.top).toBe('18.75%');
  expect(overlay.style.width).toBe('20%');
  expect(overlay.style.height).toBe('37.5%');
  expect(referencePng).toHaveBeenCalledWith(id,expect.any(AbortSignal));
  unmount(); expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:verified-source');
});

it('flags a changed source hash and does not render an overlay', async () => {
  vi.mocked(referencePng).mockResolvedValue({blob:new Blob(['png']),width:100,height:80,sha256:'c'.repeat(64)});
  render(<ImageRegionProof reference={id} region={region} />);
  await screen.findByRole('alert');
  expect(screen.getByText(/Source image changed or selected region is out of bounds/)).toBeTruthy();
  expect(document.querySelector('.image-region-overlay')).toBeNull();
});

it('flags unavailable saved bytes without showing the requested selection', async () => {
  vi.mocked(referencePng).mockRejectedValue({code:'unavailable'});
  render(<ImageRegionProof reference={id} region={region} />);
  await waitFor(()=>expect(screen.getByRole('alert').textContent).toContain('Source image unavailable'));
  expect(document.querySelector('.image-region-overlay')).toBeNull();
});

it('maps a pointer drag to original pixel coordinates and exclusive bounds', async () => {
  const onChange = vi.fn(), onSource = vi.fn();
  render(<ImageRegionEditor reference={id} region={null} onChange={onChange} onSource={onSource} />);
  await screen.findByText(/Source: 100 × 80 original pixels/);
  const stage = document.querySelector('.image-region-stage') as HTMLElement;
  stage.getBoundingClientRect = vi.fn().mockReturnValue({left:0,top:0,width:200,height:160});
  stage.setPointerCapture = vi.fn();
  stage.hasPointerCapture = vi.fn().mockReturnValue(true);
  stage.releasePointerCapture = vi.fn();
  fireEvent.pointerDown(stage,{clientX:20,clientY:30,pointerId:1});
  fireEvent.pointerMove(stage,{clientX:60,clientY:70,pointerId:1});
  fireEvent.pointerUp(stage,{clientX:60,clientY:70,pointerId:1});
  expect(onChange).toHaveBeenLastCalledWith({x:10,y:15,width:21,height:21,sha256});
  expect(screen.getByLabelText('Region width')).toHaveProperty('value','21');
});
