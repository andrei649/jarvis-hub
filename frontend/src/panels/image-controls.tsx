import React from 'react';
import type { ImageControls } from '../api/images';

const names: Record<string, string> = {
  aspect_ratio_exact: 'Aspect ratio', resolution: 'Resolution', quality: 'Quality', background: 'Background',
  output_compression: 'Compression', seed: 'Seed', steps: 'Steps', width: 'Width', height: 'Height',
};

/** One field for each setting that the chosen model takes, as the hub publishes them. Empty: its default. */
export function ImageControlFields({ controls, typed, onType }: {
  controls: ImageControls; typed: Record<string, string>; onType: (name: string, value: string) => void }) {
  return <>{Object.entries(controls).filter(([name]) => names[name]).map(([name, control]) => <label key={name} style={{ marginRight: 12 }}>
    {names[name]} {Array.isArray(control)
      ? <select aria-label={names[name]} value={control.some(item => String(item) === typed[name]) ? typed[name] : ''}
          onChange={event => onType(name, event.target.value)}>
          <option value="">default</option>{control.map(item => <option key={item} value={String(item)}>{item}</option>)}</select>
      : <input aria-label={names[name]} type="number" min={control.min} max={control.max} step={control.step ?? 1}
          placeholder="default" value={typed[name] ?? ''} onChange={event => onType(name, event.target.value)} />}
  </label>)}</>;
}
