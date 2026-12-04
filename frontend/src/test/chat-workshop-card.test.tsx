import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Conversation, InputBar } from '../cockpit';
import { openComposerMenu } from '../home/talk/test-support';
import { clearWorkshopImport, readWorkshopImport } from '../workshop-import';
import { getWorkshopBoard } from '../workshop-studio/api';

vi.mock('../workshop-studio/api', () => ({ getWorkshopBoard: vi.fn() }));
const ref = { boardId: 'b-one', cardId: 'c-two', version: 2 };
function result(content = 'Private draft\nChosen lines\nPrivate tail', version = 2) {
  return { ok: true, board: { id: ref.boardId, title: 'Release', cards: [{ id: ref.cardId, title: 'Notes',
    versions: [{ version, content }] }] } } as Awaited<ReturnType<typeof getWorkshopBoard>>;
}
const props = { t: { transmit: 'Transmit', placeholder: 'Message', channel: 'Chat' }, selectedTurn: true,
  sessionId: 'one', workshopCard: ref };
const button = () => screen.getByRole('button', { name: 'Transmit' }) as HTMLButtonElement;
const ask = () => fireEvent.change(screen.getByPlaceholderText('Message'), { target: { value: 'Explain this' } });
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('opens a completed reply as a private Workshop draft with its source board', () => {
  const messages = [{ role: 'user', text: 'Question', workshopCard: ref },
    { role: 'agent', who: 'jarvis', text: 'Private answer', _complete: true }];
  render(<Conversation messages={messages} messageActionsAllowed lang="en"/>);
  openComposerMenu('more', document.querySelector('[data-turn="reply"]') as HTMLElement);
  fireEvent.click(screen.getByRole('button', { name: 'Open reply in Workshop' }));
  const draft = readWorkshopImport();
  expect(draft).toMatchObject({ content: 'Private answer', kind: 'markdown', source: ref, fromChat: true });
  expect(location.pathname).toBe('/v2/workshop');
  expect(location.href).not.toContain('Private');
  clearWorkshopImport(draft!.id);
  history.replaceState(null, '', '/');
});

it('reviews one passage, scopes cloud consent to it and retains the draft on refused admission', async () => {
  vi.mocked(getWorkshopBoard).mockResolvedValue(result());
  const submit = vi.fn().mockResolvedValue(false);
  const dismiss = vi.fn();
  render(<InputBar {...props} agent="athena" onSubmit={submit} onDismissWorkshopCard={dismiss}/>);
  const text = await screen.findByLabelText('Workshop card text') as HTMLTextAreaElement;
  expect(screen.getByRole('link', { name: 'Back to Workshop' }).getAttribute('href')).toBe('/v2/workshop#workshop-card=b-one/c-two/2');
  ask();
  const consent = screen.getByRole('checkbox', { name: /cloud provider/ });
  fireEvent.click(consent);
  text.focus(); text.setSelectionRange(14, 26); fireEvent.select(text);
  expect(button().disabled).toBe(true);
  expect(submit).not.toHaveBeenCalled();
  fireEvent.click(consent);
  fireEvent.click(button());
  await waitFor(() => expect(submit).toHaveBeenCalledWith('Explain this', undefined,
    [{ name: 'Workshop · Notes · v2', text: 'Chosen lines' }], false, { awaitAdmission: true, workshopCard: ref, allowWorkshopCloud: true }));
  expect(dismiss).not.toHaveBeenCalled();
  expect((screen.getByPlaceholderText('Message') as HTMLTextAreaElement).value).toBe('Explain this');
  expect(getWorkshopBoard).toHaveBeenCalledTimes(2);
});

it('withdraws a stale card before sending and never substitutes the latest revision', async () => {
  vi.mocked(getWorkshopBoard).mockResolvedValueOnce(result()).mockResolvedValueOnce(result('Replacement', 3));
  const submit = vi.fn();
  render(<InputBar {...props} agent="frigga" onSubmit={submit}/>);
  await screen.findByLabelText('Workshop card text');
  ask(); fireEvent.click(button());
  await screen.findByText(/unavailable or has changed/i);
  expect(screen.queryByLabelText('Workshop card text')).toBeNull();
  expect(submit).not.toHaveBeenCalled();
});

it('does not send after the question changes during recheck and clears only an admitted draft', async () => {
  let resume!: (data: ReturnType<typeof result>) => void;
  vi.mocked(getWorkshopBoard).mockResolvedValue(result()).mockResolvedValueOnce(result())
    .mockImplementationOnce(() => new Promise(resolve => { resume = resolve; }));
  const submit = vi.fn().mockResolvedValue(true);
  const dismiss = vi.fn();
  render(<InputBar {...props} agent="frigga" onSubmit={submit} onDismissWorkshopCard={dismiss}/>);
  await screen.findByLabelText('Workshop card text');
  ask(); fireEvent.click(button());
  fireEvent.change(screen.getByPlaceholderText('Message'), { target: { value: 'Edited question' } });
  resume(result());
  await waitFor(() => expect(button().disabled).toBe(false));
  expect(submit).not.toHaveBeenCalled();
  fireEvent.click(button());
  await waitFor(() => expect(dismiss).toHaveBeenCalledOnce());
  expect(submit.mock.calls[0][0]).toBe('Edited question');
  expect((screen.getByPlaceholderText('Message') as HTMLTextAreaElement).value).toBe('');
});
