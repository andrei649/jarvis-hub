import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { UnsentCopies } from './UnsentCopies';

let owner = 'first';
let seal = async (value: unknown) => JSON.stringify(value);
vi.mock('../../chat-history-search', () => ({ historyOwnerKey: () => owner }));
vi.mock('./draft-copy', () => ({
  createDraftCipher: async () => (value: unknown) => seal(value),
  openDraftCopy: async (_: string, value: string) => JSON.parse(value),
}));
const props = { open: true, onClose: vi.fn(), lang: 'en', agent: 'local', session: 'one', held: [] };
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
function start() {
  fireEvent.change(screen.getByLabelText('Local passphrase'), {target:{value:'synthetic test phrase'}});
  click('Start saving');
}
beforeEach(() => {
  localStorage.clear();
  owner = 'first';
  seal = async value => JSON.stringify(value);
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
  Object.defineProperty(navigator, 'locks', {configurable:true, value:{request: async (_:string, run:()=>void) => run()}});
});
afterEach(() => { cleanup(); localStorage.clear(); Reflect.deleteProperty(navigator, 'locks'); vi.restoreAllMocks(); });

it('saves an unconfirmed correction only by choice and omits the live receipt', async () => {
  const held = [{text:'revise dates', agent:'local', session:'one', guidance:{queue:'private', position:1}}];
  render(<UnsentCopies {...props} draft="" held={held}/>);
  expect(localStorage.length).toBe(0);
  start();
  await screen.findByText('Unsent text saved');
  const copy = JSON.parse(localStorage.getItem(localStorage.key(0)!)!);
  expect(copy.held).toEqual([{text:'revise dates', agent:'local', session:'one', correction:true}]);
});

it('writes only after opt-in and drops cleared text without keeping a sent history', async () => {
  const view = render(<UnsentCopies {...props} draft="draft" />);
  expect(localStorage.length).toBe(0);
  start();
  await screen.findByText('Unsent text saved');
  expect(localStorage.length).toBe(1);
  view.rerender(<UnsentCopies {...props} draft="" />);
  await waitFor(() => expect(localStorage.length).toBe(0));
});

it('ignores a late write and stops after another tab deletes the copy', async () => {
  let finish!: () => void;
  seal = async value => {
    if (JSON.stringify(value).includes('old')) await new Promise<void>(resolve => { finish = resolve; });
    return JSON.stringify(value);
  };
  const view = render(<UnsentCopies {...props} draft="old" />);
  start();
  await waitFor(() => expect(finish).toBeDefined());
  expect((screen.getByRole('button', {name:'Stop saving and keep copy'}) as HTMLButtonElement).disabled).toBe(true);
  view.rerender(<UnsentCopies {...props} draft="latest" />);
  await screen.findByText('Unsent text saved');
  finish();
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(localStorage.getItem(localStorage.key(0)!)).toContain('latest');
  localStorage.clear();
  view.rerender(<UnsentCopies {...props} draft="more" />);
  await screen.findByText(/Saving stopped/);
  expect(localStorage.length).toBe(0);
});

it('does not save the next account under the previous passphrase', async () => {
  const view = render(<UnsentCopies {...props} draft="original" />);
  start();
  await screen.findByText('Unsent text saved');
  owner = 'second';
  view.rerender(<UnsentCopies {...props} draft="private" />);
  await waitFor(() => expect(props.onClose).toHaveBeenCalled());
  expect(localStorage.getItem(localStorage.key(0)!)).toContain('original');
});

it('keeps the previous copy when the same conversation ID is replaced', async () => {
  const view = render(<UnsentCopies {...props} instance="a" draft="original" />);
  start();
  await screen.findByText('Unsent text saved');
  view.rerender(<UnsentCopies {...props} instance="b" draft="" />);
  await screen.findByText(/Saving stopped/);
  expect(localStorage.getItem(localStorage.key(0)!)).toContain('original');
});

it('reports storage failure and never claims the latest draft is safe', async () => {
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full'); });
  render(<UnsentCopies {...props} draft="draft" />);
  start();
  await screen.findByText(/Saving stopped/);
  expect(screen.queryByText('Unsent text saved')).toBeNull();
});

it('names the attachments a reload loses, also when nothing was typed', async () => {
  const view = render(<UnsentCopies {...props} draft="" attached={['costs.txt', 'photo.png']} />);
  start();
  await screen.findByText('Unsent text saved');
  view.unmount();
  render(<UnsentCopies {...props} draft="" />);
  fireEvent.change(screen.getByLabelText('Local passphrase'), {target:{value:'synthetic test phrase'}});
  click('Unlock');
  const lost = await screen.findByRole('note');
  expect(lost.textContent).toContain('These attachments of the draft are lost.');
  expect(Array.from(lost.querySelectorAll('li'), row => row.textContent)).toEqual(['costs.txt', 'photo.png']);
});
