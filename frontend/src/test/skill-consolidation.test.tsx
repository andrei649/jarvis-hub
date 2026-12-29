// @ts-nocheck
/* H348 — the owner asks which skills overlap; drafting proposes batches that wait for the
   owner's card. fetch is mocked. */
import { describe, it, expect, vi } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SkillBatchesInbox, SkillConsolidation, SkillConsolidations, referenceLine } from '../panels/skill-batches';
import { originLabel } from '../panels/skill-changes';

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('SkillConsolidation', () => {
  it('finds overlaps without drafting', async () => {
    const fn = mockFetch({ ok: true, groups: [{ members: ['docker-build', 'docker-push'], score: 0.61, status: 'found' }] });
    render(<SkillConsolidation />);
    fireEvent.click(screen.getByText('find overlaps'));
    await waitFor(() => expect(screen.getByText('docker-build + docker-push')).toBeTruthy());
    const [url, init] = fn.mock.calls[0];
    expect(String(url)).toContain('/api/skills/consolidation/analyze');
    expect(JSON.parse(init.body)).toEqual({ draft: false });
  });

  it('drafting proposes and reloads the batch inbox', async () => {
    mockFetch({ ok: true, groups: [{ members: ['a', 'b'], umbrella: 'ab', score: 0.5, status: 'proposed' }] });
    const reload = vi.fn();
    render(<SkillConsolidation onProposed={reload} />);
    fireEvent.click(screen.getByText('draft umbrellas (local model)'));
    await waitFor(() => expect(screen.getByText('awaiting your approval')).toBeTruthy());
    expect(reload).toHaveBeenCalled();
    expect(screen.getByText('a + b → ab')).toBeTruthy();
  });

  it('labels a consolidation batch', () => {
    expect(originLabel('agent:consolidation')).toBe('skill consolidation (local model)');
  });
});

const applied = {
  id: 'sb-0123456789', umbrella: 'container-images', status: 'applied', retired: ['docker-build'], can_undo: true,
  active: [{ skill: 'docker-push', left: [{ holder: 'job', id: 'j1', name: 'Morning build', field: 'prompt' }] }],
};

describe('what a consolidation card shows', () => {
  it('shows a job as it is and as it will be, and each skill that stays active with what names it', () => {
    render(<SkillBatchesInbox reply={{ batches: [{
      id: 'sb-0123456789', card: 4, origin: 'agent:consolidation', skills: ['container-images'], operations: [{}], preview: [],
      references: [{ skill: 'docker-build', absorbed_into: 'container-images', left: [], migrated: [{ holder: 'job', id: 'j2',
        name: 'Nightly', changes: [{ field: 'prompt', before: 'Run the docker-build skill', after: 'Run the container-images skill' }] }] }],
      held: [{ skill: 'docker-push', left: [{ holder: 'quick_command', name: 'ship' }] }],
    }] }} />);
    expect(screen.getByText('Run the docker-build skill')).toBeTruthy();
    expect(screen.getByText('Run the container-images skill')).toBeTruthy();
    expect(screen.getByTestId('skill-held').textContent).toBe('docker-push stays active· named by quick command /ship');
  });
});

describe('where a name stands in stored text', () => {
  it('names the place and says when a place could not be read', () => {
    expect(referenceLine({ holder: 'webhook', id: 'w1', name: 'ship', field: 'prompt', lines: [1] }))
      .toBe('webhook ship · prompt');
    expect(referenceLine({ holder: 'setting', name: 'llm.channel_overrides', field: 'telegram.system_prompt' }))
      .toBe('setting llm.channel_overrides · telegram.system_prompt');
    expect(referenceLine({ holder: 'board_task', name: 'Ship it', field: 'body' })).toBe('board task Ship it · body');
    expect(referenceLine({ holder: 'webhook' })).toBe('webhook');
    render(<SkillConsolidations reply={{ consolidations: [{ ...applied, active: [{ skill: 'docker-push', left: [
      { holder: 'webhook', unreadable: true },
      { holder: 'skill', name: 'notes', field: 'text', file: 'notes/linked.md', unreadable: true, why: 'it is a link' }] }] }] }} />);
    expect(document.body.textContent).toContain('may still be named there: webhook · could not be read');
    expect(document.body.textContent).toContain('skill notes/linked.md · could not be read · it is a link');
  });
});

describe('SkillConsolidations', () => {
  it('says what an undo would do before it does it', async () => {
    const plan = { ok: true, restores: ['docker-build'], puts_back: [{ holder: 'job', name: 'Nightly' }], left: [],
      umbrella: { name: 'container-images', archived: true, edited: true } };
    const fn = mockFetch(plan);
    const changed = vi.fn();
    render(<SkillConsolidations reply={{ consolidations: [applied] }} onChanged={changed} />);
    fireEvent.click(screen.getByText('undo…'));
    const group = await screen.findByRole('group', { name: 'undo container-images' });
    expect(group.textContent).toContain('comes back: docker-build');
    expect(group.textContent).toContain('put back as before: job Nightly');
    expect(group.textContent).toContain('container-images goes to the archive, with the changes made to it since');
    expect(changed).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('undo it'));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(fn.mock.calls.map(([url, init]) => [new URL(String(url), 'http://x').pathname, JSON.parse(init.body)])).toEqual([
      ['/api/skills/consolidation/sb-0123456789/undo', { dry_run: true }],
      ['/api/skills/consolidation/sb-0123456789/undo', { dry_run: false }]]);
    expect(screen.getByRole('status').textContent).toContain('undone');
  });

  it('proposes retiring a skill that stayed active and says it waits for approval', async () => {
    const fn = mockFetch({ ok: true, status: 'proposed', retires: ['docker-push'] });
    render(<SkillConsolidations reply={{ consolidations: [applied] }} />);
    expect(screen.getByTestId('skill-held').textContent).toContain('job Morning build (j1)');
    fireEvent.click(screen.getByText('retire the rest'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('retiring docker-push awaits your approval above'));
    expect(String(fn.mock.calls[0][0])).toContain('/api/skills/consolidation/sb-0123456789/retire');
  });

  it('shows why an undo was refused and offers nothing in the demo or once undone', async () => {
    global.fetch = vi.fn().mockResolvedValue({ ok: false, status: 409,
      json: async () => ({ ok: false, reason: 'name_in_use', detail: 'a skill named docker-build is installed again' }) });
    const { rerender } = render(<SkillConsolidations reply={{ consolidations: [applied] }} />);
    fireEvent.click(screen.getByText('undo…'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('refused · a skill named docker-build is installed again'));
    rerender(<SkillConsolidations demo reply={{ consolidations: [applied] }} />);
    expect((screen.getByText('undo…') as HTMLButtonElement).disabled).toBe(true);
    rerender(<SkillConsolidations reply={{ consolidations: [{ ...applied, status: 'undone', can_undo: false, active: [] }] }} />);
    expect(screen.queryByText('undo…')).toBeNull();
  });

  it('says that an undo was cut short and offers it again', () => {
    render(<SkillConsolidations reply={{ consolidations: [{ ...applied, status: 'undoing', active: [] }] }} />);
    expect(screen.getByTestId('skill-consolidation-row').textContent).toContain('undo cut short · ask again to finish it');
    expect(screen.getByText('undo…')).toBeTruthy();
  });

  it("says when approving an agent's batch would change nothing yet", () => {
    const batch = { id: 'b1', card: 'c1', origin: 'agent:friday', skills: ['docker-push'], operations: [{}], preview: [],
      references: [{ skill: 'docker-push', absorbed_into: 'container-images', migrated: [],
        left: [{ holder: 'job', id: 'j1', name: 'Morning build', field: 'prompt' }] }] };
    const { rerender } = render(<SkillBatchesInbox reply={{ batches: [batch] }} />);
    expect(screen.getByTestId('skill-batch-waits').textContent).toContain('while something still names docker-push');
    rerender(<SkillBatchesInbox reply={{ batches: [{ ...batch, references: [{ ...batch.references[0], left: [] }] }] }} />);
    expect(screen.queryByTestId('skill-batch-waits')).toBeNull();
  });
});
