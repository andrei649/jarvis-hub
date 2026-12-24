// @ts-nocheck
/* H619 — the hub's side of each route is tests/test_h619_document_skill.py. */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DocumentSkills } from './document-skills';
import { SkillManagerPanel } from './skill-manager';

const ADDRESS = `sha256:${'a'.repeat(64)}`;
const LOCAL = `sha256:${'b'.repeat(64)}`;
const offer = {
  id: 'offer1', tier: 'document', folder: 'backup-runbook', address: ADDRESS, source: 'document', source_label: 'runbook.md',
  author: '', label: '', state: 'pending', kept_copy: '', provenance: { document: 'runbook.md', document_notes: '' },
  status: 'offered', title: 'Backup runbook', steps: ['Stop the writer.', 'Copy.'], steps_from: 'document',
  name: 'backup-runbook', description: 'Use at night.', version: '1.1.0', license: '', license_files: [],
  asks_for: { runs_code: false, agents: ['athena'] }, blocked: '', local: LOCAL, code_warnings: [], warnings: [], notes: [],
  changes: { added: [], removed: [], changed: ['SKILL.md'] }, diffs: [{ path: 'SKILL.md', diff: '-old step\n+new\u202e step\n' }],
  files: [{ path: 'SKILL.md', size: 9, sha256: 'c', text: 'The whole text.\n' }],
};
let calls;
let overview;
function hub(answers = {}) {
  calls = [];
  global.fetch = vi.fn(async (url, init) => {
    const line = `${init?.method || 'GET'} ${new URL(String(url), 'http://hub.test').pathname}`;
    calls.push([line, init?.body ? JSON.parse(init.body) : null]);
    const [status, body] = answers[line] || (line === 'GET /api/agents' ? [200, { agents: [{ id: 'athena', name: 'Athena' }, { id: 'pepper', name: 'Pepper' }] }]
      : line === 'GET /api/skill-documents' ? [200, overview] : line === 'GET /skills' ? [200, { skills: {} }] : [404, { error: 'no route' }]);
    return { ok: status < 400, status, headers: new Headers(), json: async () => body, text: async () => JSON.stringify(body) };
  });
}
const posted = () => calls.filter(([line]) => line.startsWith('POST'));

beforeEach(() => {
  localStorage.clear(); vi.restoreAllMocks();
  overview = { waiting: [], skills: [], formats: ['.md', '.pdf'], limits: { bytes: 1000 } };
});

async function choose(size = 0) {
  render(<DocumentSkills demo={false} onChanged={() => {}} />);
  fireEvent.click(await screen.findByLabelText('Athena'));
  const file = new File([size ? 'x'.repeat(size) : 'text'], 'runbook.md', { type: 'text/markdown' });
  fireEvent.change(await screen.findByLabelText(/^document/), { target: { files: [file] } });
  fireEvent.click(screen.getByText('preview the skill'));
}

describe('a skill from a document (H619)', () => {
  it('shows the whole skill and what changes before the owner can approve that address', async () => {
    hub({ 'POST /api/skill-documents': [200, offer], 'POST /api/skill-documents/offer1': [200, { ok: true, active: true, kept_copy: '/kept' }] });
    await choose();
    expect(await screen.findByText('The whole text.')).toBeTruthy();
    expect(screen.getByText(/-old step/).textContent).toContain('+new<U+202E> step');
    expect(screen.queryByText(/as the sender states it/)).toBeNull();
    expect(posted()).toEqual([['POST /api/skill-documents', { filename: 'runbook.md', data: btoa('text'), agents: ['athena'] }]]);
    fireEvent.click(screen.getByText(/replace the installed skill/));
    expect(await screen.findByText(/installed and in use\. The old version is kept in \/kept/)).toBeTruthy();
    expect(posted()[1]).toEqual(['POST /api/skill-documents/offer1', { decision: 'approve', address: ADDRESS, replace: LOCAL }]);
  });

  it('asks for another preview once a word was changed', async () => {
    hub({ 'POST /api/skill-documents': [200, offer] });
    await choose();
    await screen.findByText('The whole text.');
    fireEvent.change(screen.getByLabelText(/^steps/), { target: { value: 'Only this.\n\n' } });
    expect(screen.queryByText('The whole text.')).toBeNull();
    fireEvent.click(screen.getByText('preview again'));
    await screen.findByText('The whole text.');
    expect(posted()[1][1]).toMatchObject({ title: 'Backup runbook', description: 'Use at night.', steps: ['Only this.'] });
  });

  it('says why a document is refused, and does not send one that is too large', async () => {
    hub({ 'POST /api/skill-documents': [422, { ok: false, reason: 'no_text', error: 'it has no text to read' }] });
    await choose();
    expect(await screen.findByText('it has no text to read')).toBeTruthy();
    document.body.innerHTML = '';
    hub();
    overview.limits.bytes = 3;
    await choose(4);
    expect(await screen.findByText(/runbook\.md is larger than/)).toBeTruthy();
    expect(posted()).toEqual([]);
  });

  it('withdraws one from the Skills page, and offers a withdrawn one for review only', async () => {
    overview.skills = [
      { folder: 'backup-runbook', version: '1.0.0', document: { name: 'runbook.md' }, agents: ['athena'], in_use: true, came_from: '' },
      { folder: 'old-one', version: '1.0.0', document: { name: 'old.md' }, agents: ['pepper'], in_use: false, came_from: 'desk' }];
    hub({ 'POST /api/skill-documents/skills/backup-runbook/withdraw': [200, { ok: true, recorded: true, other_hubs: true }] });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByText('withdraw backup-runbook'));
    expect(await screen.findByText(/out of use in every conversation; your other hubs hear of it/)).toBeTruthy();
    await waitFor(() => expect(posted()).toHaveLength(1));
    expect(screen.queryByText('withdraw old-one')).toBeNull();
    expect(screen.getByText('review it to use it again')).toBeTruthy();
    expect(screen.getByText('sent by desk')).toBeTruthy();
  });
});
