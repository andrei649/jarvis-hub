/* H520: what the chat takes beyond the four common types, and how it says that smaller copies were read. */
import React from 'react';
import { webcrypto } from 'node:crypto';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { InputBar } from '../cockpit';
import { keptVisionAnswer } from '../vision-turn';

const t = { channel: 'NERVA', placeholder: 'Ask Nerva', transmit: 'Send' };
const status = { configured: true, destination: 'http://127.0.0.1:1234/v1', binding: 'a'.repeat(64), review_token: 'r'.repeat(43),
  model: 'vision-test', backend: 'custom', local: true, selected_turn: true, session_id: 'image_session' };
const PNG = 'data:image/png;base64,iVBORw0KGgo=';
const drawn: Array<[number, number]> = [];
let loads = true;

beforeEach(() => {
  drawn.length = 0; loads = true;
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(status))));
  URL.createObjectURL = vi.fn(() => 'blob:drawing'); URL.revokeObjectURL = vi.fn();
  vi.stubGlobal('Image', class {
    naturalWidth = 24; naturalHeight = 12; onload = () => {}; onerror = () => {};
    set src(_url: string) { queueMicrotask(() => (loads ? this.onload() : this.onerror())); }
  });
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ fillRect: vi.fn(),
    drawImage: (_image: unknown, _x: number, _y: number, width: number, height: number) => drawn.push([width, height]) } as any);
  vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue(PNG);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const pick = (name: string, type: string) => {
  const submit = vi.fn();
  render(<InputBar onSubmit={submit} t={t} />);
  fireEvent.change(screen.getByLabelText('Attach images'), { target: { files: [new File(['<svg/>'], name, { type })] } });
  return submit;
};
const send = async (submit: ReturnType<typeof vi.fn>) => {
  await waitFor(() => expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  return submit.mock.calls[0][1].images as string[];
};

it('sends an SVG as the PNG it drew, at the size a model is shown', async () => {
  const submit = pick('logo.svg', 'image/svg+xml');
  await screen.findByText(/sent smaller copies, once/);
  expect(await send(submit)).toEqual([PNG]);
  expect(drawn).toEqual([[1024, 512]]);
});

it('says that an SVG could not be drawn and does not send it', async () => {
  loads = false;
  pick('broken.svg', 'image/svg+xml');
  await screen.findByText('The SVG could not be drawn');
  expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(true);
});

it('hands a BMP to the hub, which converts it', async () => {
  const [sent] = await send(pick('scan.bmp', 'image/bmp'));
  expect(sent.startsWith('data:image/bmp;base64,')).toBe(true);
});

it('shows with a kept answer that the model read smaller copies', () => {
  const image = { model: 'm', backend: 'xai', destination: 'https://x', local: false, warning: 'Kept for training.', size_notice: 'Smaller copies.' };
  expect(keptVisionAnswer({ image, text: 'A door.' }).warning).toBe('Kept for training. Smaller copies.');
});
