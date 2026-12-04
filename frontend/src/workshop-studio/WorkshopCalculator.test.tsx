import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { InteractivePreview, parseInteractivePreview } from './InteractivePreview';

const spec = {
  nerva_preview: 1, title: 'Cost estimator', text: 'Change inputs to compare costs.',
  calculator: {
    fields: [
      { id: 'price', label: 'Price', initial: 10.5 },
      { id: 'quantity', label: 'Quantity', initial: 2 },
      { id: 'discount', label: 'Discount', initial: -1 },
    ],
    results: [
      { id: 'total', label: 'Total', op: 'multiply', inputs: ['price', 'quantity'] },
      { id: 'net', label: 'Net', op: 'sum', inputs: ['total', 'discount'] },
      { id: 'difference', label: 'Difference', op: 'subtract', inputs: ['net', 'price'] },
      { id: 'ratio', label: 'Ratio', op: 'divide', inputs: ['difference', 'quantity'] },
    ],
    chart: ['price', 'discount', 'net'],
  },
};
const source = JSON.stringify(spec);
const open = () => fireEvent.click(screen.getByRole('button', { name: 'Open preview' }));
const result = (label: string) => screen.getAllByText(label).find((node) => node.closest('.n-ws-calculator__result'))?.nextElementSibling?.textContent;

it('accepts a fixed calculator and rejects unknown keys, bad references and mixed controls', () => {
  expect(parseInteractivePreview(source).ok).toBe(true);
  const check = (edit: (copy: any) => void) => {
    const copy = JSON.parse(source);
    edit(copy);
    expect(parseInteractivePreview(JSON.stringify(copy)).ok).toBe(false);
  };
  check((copy) => { copy.calculator.fields[0].extra = 'x'; });
  check((copy) => { copy.calculator.fields[0].label = '   '; });
  check((copy) => { copy.calculator.fields[0].initial = 1e10; });
  check((copy) => { copy.calculator.fields[1].id = 'price'; });
  check((copy) => { copy.calculator.results[0].inputs = ['ratio', 'price']; });
  check((copy) => { copy.calculator.results[0].id = 'price'; });
  check((copy) => { copy.calculator.results[3].inputs.push('price'); });
  check((copy) => { copy.calculator.chart = ['price', 'price']; });
  check((copy) => { copy.buttons = [{ label: 'Run', action: { kind: 'increment', target: 'x', amount: 1 } }]; });
  check((copy) => { copy.calculator.results[0].op = 'eval'; });
  check((copy) => { copy.calculator.chart = ['missing']; });
});

it('calculates earlier results live, shows signed bars and suppresses invalid outcomes', () => {
  render(<InteractivePreview source={source} lang="en" />);
  open();
  expect(result('Net')).toBe('20');
  expect(result('Ratio')).toBe('4.75');
  expect(document.querySelector('.n-ws-calculator__bar-track .is-negative')).toBeTruthy();
  fireEvent.change(screen.getByRole('textbox', { name: 'Quantity' }), { target: { value: '0' } });
  expect(result('Ratio')).toBe('—');
  fireEvent.change(screen.getByRole('textbox', { name: 'Price' }), { target: { value: '' } });
  expect(screen.getByRole('textbox', { name: 'Price' }).getAttribute('aria-invalid')).toBe('true');
  expect(result('Net')).toBe('—');
  fireEvent.click(screen.getByRole('button', { name: 'Reset preview' }));
  expect(screen.getByRole('textbox', { name: 'Price' })).toHaveProperty('value', '10.5');
  fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
  expect(screen.queryByRole('textbox', { name: 'Price' })).toBeNull();
});

it('keeps entered values local until explicit save, and writes only new initials', async () => {
  const save = vi.fn().mockResolvedValue(true);
  const fetchSpy = vi.spyOn(globalThis, 'fetch');
  render(<InteractivePreview source={source} lang="en" onSave={save} />);
  open();
  expect(screen.getByText(/available to AI and exports/)).toBeTruthy();
  const button = screen.getByRole('button', { name: 'Save inputs as new version' });
  expect(button).toHaveProperty('disabled', true);
  fireEvent.change(screen.getByRole('textbox', { name: 'Price' }), { target: { value: '12.25' } });
  expect(result('Total')).toBe('24.5');
  expect(save).not.toHaveBeenCalled();
  expect(fetchSpy).not.toHaveBeenCalled();
  fireEvent.click(button);
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(JSON.parse(save.mock.calls[0][0])).toEqual({ ...spec, calculator: {
    ...spec.calculator, fields: [{ ...spec.calculator.fields[0], initial: 12.25 }, ...spec.calculator.fields.slice(1)],
  } });
  fetchSpy.mockRestore();
});

it('blocks invalid saves, preserves drafts after rejection, and resets on a new version', async () => {
  const save = vi.fn().mockResolvedValue(false);
  const { rerender } = render(<InteractivePreview source={source} lang="ro" onSave={save} />);
  fireEvent.click(screen.getByRole('button', { name: 'Deschide previzualizarea' }));
  const price = screen.getByRole('textbox', { name: 'Price' });
  fireEvent.change(price, { target: { value: '1e999' } });
  expect(screen.getByRole('button', { name: 'Salvează valorile într-o versiune nouă' })).toHaveProperty('disabled', true);
  fireEvent.change(price, { target: { value: '-3.5' } });
  fireEvent.click(screen.getByRole('button', { name: 'Salvează valorile într-o versiune nouă' }));
  await waitFor(() => expect(screen.getByText(/Salvarea nu a reușit/)).toBeTruthy());
  expect(screen.getByRole('textbox', { name: 'Price' })).toHaveProperty('value', '-3.5');
  const next = JSON.stringify({ ...spec, calculator: { ...spec.calculator,
    fields: [{ ...spec.calculator.fields[0], initial: 7 }, ...spec.calculator.fields.slice(1)] } });
  rerender(<InteractivePreview source={next} lang="ro" onSave={save} />);
  expect(screen.queryByRole('textbox', { name: 'Price' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Deschide previzualizarea' }));
  expect(screen.getByRole('textbox', { name: 'Price' })).toHaveProperty('value', '7');
});

it('opens a proposed preview immediately when requested and refreshes on source changes', () => {
  const { rerender } = render(<InteractivePreview source={source} lang="en" initiallyOpen />);
  expect(screen.getByRole('textbox', { name: 'Price' })).toHaveProperty('value', '10.5');
  fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
  expect(screen.queryByRole('textbox', { name: 'Price' })).toBeNull();
  const next = JSON.stringify({ ...spec, calculator: { ...spec.calculator,
    fields: [{ ...spec.calculator.fields[0], initial: 7 }, ...spec.calculator.fields.slice(1)] } });
  rerender(<InteractivePreview source={next} lang="en" initiallyOpen />);
  expect(screen.getByRole('textbox', { name: 'Price' })).toHaveProperty('value', '7');
});

it('rounds floating point display, hides overflow, and respects busy state', () => {
  const many = JSON.stringify({ nerva_preview: 1, title: 'Large numbers', calculator: {
    fields: [{ id: 'value', label: 'Value', initial: 1e9 }, { id: 'small', label: 'Small', initial: 0.1 }],
    results: [
      { id: 'rounded', label: 'Rounded', op: 'sum', inputs: ['small', 'small', 'small'] },
      { id: 'large', label: 'Large', op: 'multiply', inputs: Array(12).fill('value') },
      { id: 'overflow', label: 'Overflow', op: 'multiply', inputs: ['large', 'large', 'large'] },
    ],
  } });
  const save = vi.fn();
  render(<InteractivePreview source={many} lang="en" initiallyOpen busy onSave={save} />);
  expect(result('Rounded')).toBe('0.3');
  expect(result('Overflow')).toBe('—');
  expect(screen.getByRole('textbox', { name: 'Value' })).toHaveProperty('disabled', true);
  expect(screen.getByRole('button', { name: 'Save inputs as new version' })).toHaveProperty('disabled', true);
  expect(save).not.toHaveBeenCalled();
});

it('accepts Romanian decimal commas and keeps errors local to each preview', () => {
  render(<>{[1, 2].map(key => <InteractivePreview key={key} source={source} lang="ro" initiallyOpen />)}</>);
  const [first, second] = screen.getAllByRole('textbox', { name: 'Price' });
  fireEvent.change(first, { target: { value: '12,25' } });
  expect(screen.getByLabelText('Total: 24,5')).toBeTruthy();
  for (const field of [first, second]) fireEvent.change(field, { target: { value: '' } });
  expect(first.getAttribute('aria-describedby')).not.toBe(second.getAttribute('aria-describedby'));
  expect(document.getElementById(first.getAttribute('aria-describedby')!)).toBeTruthy();
});

it('downloads just the current calculator and labels as a self-contained page without saving the board', async () => {
  const save = vi.fn();
  const tricky = 'Cost </script> & $&';
  const card = JSON.stringify({ ...spec, title: tricky, text: 'Board-only note' });
  const blobs: Blob[] = [];
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL(blob: Blob) { blobs.push(blob); return 'blob:local'; }
    static revokeObjectURL() {}
  });
  try {
    render(<InteractivePreview source={card} lang="ro" initiallyOpen onSave={save} />);
    const button = screen.getByRole('button', { name: 'Descarcă un calculator offline' });
    const price = screen.getByRole('textbox', { name: 'Price' });
    fireEvent.change(price, { target: { value: '' } });
    expect(button).toHaveProperty('disabled', true);
    fireEvent.change(price, { target: { value: '12,25' } });
    fireEvent.click(button);
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(save).not.toHaveBeenCalled();
    const html = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blobs[0]);
    });
    expect(html).not.toContain('Board-only note');
    const doc = new DOMParser().parseFromString(html, 'text/html');
    expect(doc.documentElement.lang).toBe('ro');
    expect(doc.querySelectorAll('script')).toHaveLength(2);
    const data = JSON.parse(doc.querySelector('script[type="application/json"]')!.textContent!);
    expect(data.title).toBe(tricky);
    expect(data.calculator.fields[0].initial).toBe(12.25);
    expect(data.calculator.results).toEqual(spec.calculator.results);
    expect(doc.querySelector('meta[http-equiv="Content-Security-Policy"]')?.getAttribute('content')).toContain("default-src 'none'");
  } finally {
    click.mockRestore();
    vi.unstubAllGlobals();
  }
});
