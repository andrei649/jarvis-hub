import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { HermesReview } from './HermesReview';

const hash = 'a'.repeat(64);
const projectHash = 'b'.repeat(64);
const projects = [{id: 'work_1', title: 'Private Workshop', review_sha256: projectHash}];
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
  expect(screen.queryByLabelText('Workshop project')).toBeNull();
});

it('uses only a reviewed project and its hash for the offline apply command', async () => {
  const request = vi.spyOn(globalThis, 'fetch');
  try {
    render(<HermesReview />);
    fireEvent.click(screen.getByText('Move chats from Hermes'));
    load({...report, shown: 1, sessions: [row], projects});
    expect(await screen.findByRole('option', {name: 'Private Workshop (work_1)'})).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox', {name: /one/}));
    expect(command()).toContain('--confirm ' + hash);
    expect(command()).not.toContain('--project=');
    fireEvent.change(screen.getByLabelText('Workshop project'), {target: {value: 'work_1'}});
    expect(command()).toContain('--session=one --project=work_1 --confirm ' + projectHash);
    expect(command()).not.toContain('--confirm ' + hash);
    expect(command()).not.toContain('Private Workshop');
    expect(request).not.toHaveBeenCalled();
  } finally { request.mockRestore(); }
});

it('keeps a partial retry only in its original project and clears incompatible choices', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 3, sessions: [
    {...row, parts: 2, imported_parts: 1, existing_project_id: 'work_1'},
    {...row, id: 'plain', parts: 2, imported_parts: 1, existing_project_id: null},
    {...row, id: 'fresh'},
  ], projects});
  expect(await screen.findByRole('checkbox', {name: /plain/})).toBeTruthy();
  expect(screen.queryByRole('checkbox', {name: /one/})).toBeNull();
  fireEvent.click(screen.getByRole('checkbox', {name: /plain/}));
  fireEvent.click(screen.getByRole('checkbox', {name: /fresh/}));
  fireEvent.change(screen.getByLabelText('Workshop project'), {target: {value: 'work_1'}});
  expect(screen.queryByRole('checkbox', {name: /plain/})).toBeNull();
  expect(screen.getByRole('checkbox', {name: /one/})).toBeTruthy();
  expect(screen.getByRole('checkbox', {name: /fresh/})).toHaveProperty('checked', true);
  expect(command()).not.toContain('--session=plain');
  fireEvent.click(screen.getByRole('checkbox', {name: /one/}));
  fireEvent.change(screen.getByLabelText('Workshop project'), {target: {value: ''}});
  expect(screen.queryByRole('checkbox', {name: /one/})).toBeNull();
  expect(command()).not.toContain('--session=one');
});

it('retains the project list in a narrowed exact review and resets the project on replacement', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, scope: 'selected', page: null, projects});
  fireEvent.change(await screen.findByLabelText('Workshop project'), {target: {value: 'work_1'}});
  fireEvent.click(screen.getByRole('checkbox', {name: /one/}));
  expect(command()).toContain('--with-projects --json');
  expect(command()).not.toContain('--project=work_1');
  expect(screen.getByText(/Choose the project again/)).toBeTruthy();
  load({...report, shown: 1, sessions: [row], projects});
  await waitFor(() => expect(screen.getByLabelText('Workshop project')).toHaveProperty('value', ''));
  expect(screen.queryByLabelText('Next command')).toBeNull();
});

it('shows mixed project placement as a conflict', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 1, sessions: [{...row, status: 'conflict', conflict: 'project_conflict'}], projects});
  expect(await screen.findByText(/Mixed project placement/)).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it.each([
  null, {}, Array(51).fill(projects[0]),
  [{...projects[0], id: 'bad;id'}],
  [{...projects[0], title: '  '}],
  [{...projects[0], review_sha256: hash.toUpperCase()}],
  [projects[0], {...projects[0]}],
])('rejects malformed project lists: %j', async bad => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, projects: bad});
  await screen.findByRole('alert');
  expect(screen.queryByLabelText('Workshop project')).toBeNull();
  expect(screen.queryByRole('checkbox')).toBeNull();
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

const importedId = 'session_' + '1'.repeat(32);
const repair = {mode: 'repair_review', external_id: 'hermes-original', missing_project_id: 'lost_board',
  session_ids: [importedId], review_sha256: hash, projects};

it('explains how to recover a missing board from an ordinary review, including completed imports', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load({...report, shown: 1, sessions: [{...row, imported_parts: 1, existing_project_id: 'lost_board', conflict: 'already_imported'}], projects});
  expect(await screen.findByText(/Missing Workshop board lost_board/)).toBeTruthy();
  expect(screen.getByText(/repair-project --destination-root "NERVA_DATA" --session=one --json/)).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it('shows repair scope and creates only an explicitly chosen offline command', async () => {
  const request = vi.spyOn(globalThis, 'fetch');
  try {
    render(<HermesReview />);
    fireEvent.click(screen.getByText('Move chats from Hermes'));
    load({...repair, continuation_ids: ['continued_one']});
    expect(await screen.findByText(/Missing Workshop board lost_board/)).toBeTruthy();
    expect(screen.getByText(importedId)).toBeTruthy();
    expect(screen.getByText(/continued_one/)).toBeTruthy();
    expect(screen.queryByLabelText('Next command')).toBeNull();
    fireEvent.change(screen.getByLabelText('Repair placement'), {target: {value: 'work_1'}});
    expect(command()).toBe(`python -m agents.cli.nerva import transfer-hermes repair-project --destination-root "NERVA_DATA" --session=hermes-original --project=work_1 --confirm ${projectHash}`);
    fireEvent.change(screen.getByLabelText('Repair placement'), {target: {value: '!detach'}});
    expect(command()).toContain(`--detach --confirm ${hash}`);
    expect(command()).not.toContain('--project=');
    expect(request).not.toHaveBeenCalled();
  } finally { request.mockRestore(); }
});

it.each([
  {...repair, external_id: 'bad;id'},
  {...repair, missing_project_id: 'work_1'},
  {...repair, session_ids: []},
  {...repair, session_ids: [importedId, importedId]},
  {...repair, session_ids: ['session_' + 'A'.repeat(32)]},
  {...repair, review_sha256: hash.toUpperCase()},
  {...repair, projects: [{...projects[0], id: 'bad;id'}]},
  {...repair, continuation_ids: ['continued_one', 'continued_one']},
  {...repair, continuation_ids: [importedId]},
])('rejects malformed repair report: %j', async bad => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load(bad);
  await screen.findByRole('alert');
  expect(screen.queryByLabelText('Next command')).toBeNull();
});

it('clears incompatible repair choices when the file changes', async () => {
  render(<HermesReview />);
  fireEvent.click(screen.getByText('Move chats from Hermes'));
  load(repair);
  fireEvent.change(await screen.findByLabelText('Repair placement'), {target: {value: '!detach'}});
  expect(command()).toContain('--detach');
  load({...repair, external_id: 'another'});
  expect(await screen.findByText(/Hermes chat another/)).toBeTruthy();
  expect(screen.queryByLabelText('Next command')).toBeNull();
  load({...report, shown: 1, sessions: [row]});
  expect(await screen.findByRole('checkbox', {name: /one/})).toBeTruthy();
  expect(screen.queryByLabelText('Next command')).toBeNull();
});
