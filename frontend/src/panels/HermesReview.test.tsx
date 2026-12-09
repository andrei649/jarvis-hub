import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { HermesReview } from './HermesReview';

const hash = 'a'.repeat(64);
const row = { id: 'one', title: 'Private $(ignore)', status: 'selectable', conflict: null,
  text_turns: 3, omitted_rows: 2, rows_with_tool_metadata_removed: 1, redacted_turns: 1 };
const report = { mode: 'review', scope: 'page', page: 2, total_pages: 2, total_sessions: 52,
  review_sha256: hash, shown: 2, sessions: [row, {...row, id: '-two'}] };

function load(data: unknown) {
  fireEvent.change(screen.getByLabelText('Local review file'), {
    target: {files: [new File([JSON.stringify(data)], 'review.json')]},
  });
}
const command = () => (screen.getByLabelText('Next command') as HTMLTextAreaElement).value;

it('prepares only chosen IDs on the reviewed page without sending data or running a command', async () => {
  const request = vi.spyOn(globalThis, 'fetch');
  try {
    render(<HermesReview />);
    fireEvent.click(screen.getByText('Move chats from Hermes'));
    load(report);
    fireEvent.click(await screen.findByRole('checkbox', {name: /-two/}));
    expect(command()).toContain('transfer-hermes apply');
    expect(command()).toContain('--page 2');
    expect(command()).toContain('--session=-two');
    expect(command()).toContain('--confirm ' + hash);
    expect(command()).not.toContain('ignore');
    expect(command()).not.toContain('--session=one');
    fireEvent.click(screen.getByText('Clear review'));
    expect(screen.queryByLabelText('Next command')).toBeNull();
    expect(screen.queryByText(/Private/)).toBeNull();
    expect(request).not.toHaveBeenCalled();
  } finally { request.mockRestore(); }
});

it('requires a new review for a subset of exact IDs and drops stale selections on bad input', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, scope: 'selected', page: null});
  fireEvent.click(await screen.findByRole('checkbox', {name: /one/}));
  expect(command()).toContain('transfer-hermes review');
  expect(command()).not.toContain(hash);
  fireEvent.click(screen.getByRole('checkbox', {name: /-two/}));
  expect(command()).toContain('--confirm ' + hash);
  load({...report, sessions: [row, {...row, id: 'bad;echo oops'}]});
  await screen.findByRole('alert');
  expect(screen.queryByLabelText('Next command')).toBeNull();
});

it('keeps conflicts, duplicates and unsupported rows out of the selection', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 3, sessions: [
    {...row, conflict: 'already_imported'},
    {...row, id: 'changed', conflict: 'changed_source_conflict', status: 'conflict'},
    {status: 'unsupported', reason: 'invalid_session_id'},
  ]});
  await waitFor(() => expect(screen.getByText(/invalid_session_id/)).toBeTruthy());
  expect(screen.queryByRole('checkbox')).toBeNull();
  expect(screen.queryByLabelText('Next command')).toBeNull();
});

it('shows split parts and remaining work while keeping partial retries selectable', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 3, sessions: [
    {...row, text_turns: 250, parts: 3, imported_parts: 1},
    {...row, id: 'done', text_turns: 250, parts: 3, imported_parts: 3, conflict: 'already_imported'},
    {...row, id: 'changed', text_turns: 250, parts: 3, imported_parts: 1,
      status: 'conflict', conflict: 'changed_source_conflict'},
  ]});
  fireEvent.click(await screen.findByRole('checkbox', {name: /one.*3 parts.*1 imported.*2 remaining/}));
  expect(command()).toContain('--session=one');
  expect(screen.getByText(/done.*3 parts.*3 imported.*0 remaining/)).toBeTruthy();
  expect(screen.getByText(/changed.*3 parts.*1 imported.*2 remaining/)).toBeTruthy();
  expect(screen.getAllByRole('checkbox')).toHaveLength(1);
  expect(screen.getByText(/separate numbered conversations/)).toBeTruthy();
  expect(screen.getByText(/only that part's history/)).toBeTruthy();
  expect(screen.getByText(/untouched imported part/)).toBeTruthy();
});

it('keeps legacy rows as one conversation without a split count', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load(report);
  expect(await screen.findByRole('checkbox', {name: /one/})).toBeTruthy();
  expect(screen.queryByText(/parts.*remaining/)).toBeNull();
});

it.each([
  {parts: 0}, {parts: 2001}, {parts: 4}, {parts: 1.5}, {parts: '2'},
  {parts: 2, imported_parts: -1}, {parts: 2, imported_parts: 3},
  {parts: 2, imported_parts: 0.5}, {imported_parts: 2},
])('rejects malformed part counts: %j', async counts => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 1, sessions: [{...row, ...counts}]});
  await screen.findByRole('alert');
  expect(screen.queryByRole('checkbox')).toBeNull();
});
