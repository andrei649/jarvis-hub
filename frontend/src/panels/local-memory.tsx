/* H382 — the memory a local model can take now, in LOCAL MODELS.

   GET /api/models/local carries `memory`, measured when it answers. POST /api/llm/load is refused
   (409 `no_room`) when the model does not fit in it; the refusal says why in words and names the
   loaded models that would have to go. Nothing is unloaded until the owner presses the button. */
import React from 'react';
import { note as noteS } from '../panel-kit';

export type Blocked = { model: string; reason: string; unload: string[] };

const bytes = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;

/** The refusal of a load that does not fit, or null for any other error. */
export function readNoRoom(err: any, model: string): Blocked | null {
  const body = err?.body;
  if (err?.status !== 409 || body?.status !== 'no_room' || typeof body.reason !== 'string') return null;
  const unload = Array.isArray(body.unload) ? body.unload.filter((name: unknown) => typeof name === 'string') : [];
  return { model, reason: body.reason, unload };
}

/** What a load that failed had already unloaded to make room, as words after the failure; empty when
 *  nothing went, and for a refusal for memory, whose own reason names them. */
export function wentForIt(err: any, ro: boolean): string {
  const unloaded = err?.body?.unloaded;
  const names = Array.isArray(unloaded) ? unloaded.filter((name: unknown) => typeof name === 'string' && name) : [];
  if (!names.length || readNoRoom(err, '')) return '';
  return ` · ${ro ? 'eliberat pentru el' : 'unloaded for it'}: ${names.join(', ')}`;
}

export function FreeMemory({ memory, ro }: { memory: any; ro: boolean }) {
  if (!memory || typeof memory !== 'object') return null;
  const gib = (value: number) => `${(value / 1024 ** 3).toLocaleString(ro ? 'ro-RO' : 'en-US', { maximumFractionDigits: 1 })} GiB`;
  const parts: string[] = [];
  if (bytes(memory.card_total_bytes) && memory.card !== 'apple') {
    parts.push(bytes(memory.card_free_bytes)
      ? ro ? `${gib(memory.card_free_bytes)} din ${gib(memory.card_total_bytes)} pe placa video` : `${gib(memory.card_free_bytes)} of ${gib(memory.card_total_bytes)} on the graphics card`
      : ro ? `placa video are ${gib(memory.card_total_bytes)}; cât e liber nu se știe` : `the graphics card has ${gib(memory.card_total_bytes)}; how much is free is not known`);
  }
  if (bytes(memory.memory_free_bytes)) parts.push(ro ? `${gib(memory.memory_free_bytes)} de memorie obișnuită` : `${gib(memory.memory_free_bytes)} of ordinary memory`);
  return <div data-testid="free-memory" style={{ ...noteS, color: 'var(--ink-2)', marginBottom: 6 }}>
    {parts.length ? `${ro ? 'Liber acum pentru modele' : 'Free for models now'}: ${parts.join(' · ')}`
      : ro ? 'Memoria liberă nu a putut fi măsurată' : 'The free memory could not be measured'}
  </div>;
}

export function MakeRoom({ blocked, onLoad, ro }: { blocked: Blocked | null; onLoad: (model: string) => void; ro: boolean }) {
  if (!blocked || !blocked.unload.length) return null;
  const names = blocked.unload.join(', ');
  return <div role="group" aria-label={ro ? 'Fă loc în memorie' : 'Make room'} style={{ marginBottom: 6 }}>
    <button type="button" className="tool-btn" onClick={() => onLoad(blocked.model)}>
      {ro ? `Eliberează ${names} și încarcă ${blocked.model}` : `unload ${names} and load ${blocked.model}`}
    </button>
  </div>;
}
