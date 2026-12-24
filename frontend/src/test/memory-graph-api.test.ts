import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  isAddressable, isEditable, loadEntity, loadFacts, loadEntry, loadMemoryMap, removeEntity, removeEntry, saveEntity, switchSkill, updateEntry,
} from '../api/memory-graph';

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
const entity = (name: unknown, type: unknown = 'thing', epoch: unknown = null) => ({ id: 'entity:' + name, kind: 'entity', label: name, type, epoch });
const edge = (source: string, relation: string, target: string) => ({ source: 'entity:' + source, relation, target: 'entity:' + target });
const bounds = { count: 2, first_ingested: 100, last_ingested: 300, first_valid: 100, last_change: 400 };
beforeEach(() => { localStorage.clear(); vi.stubGlobal('fetch', vi.fn()); vi.spyOn(window, 'prompt').mockReturnValue(null); });

describe('memory graph reads', () => {
  it('reads the bounded whole-map and keeps names, types, edges and first-seen only', async () => {
    vi.mocked(fetch).mockResolvedValue(json({
      nodes: [{ ...entity('A', 'person', 120), properties: { secret: 'PRIVATE' } }, entity('B', 'city')],
      edges: [{ ...edge('A', 'lives_in', 'B'), properties: { x: 1 } }], clipped: { entity: false, relation: true, memory: false, skill: false },
    }));
    const map = await loadMemoryMap();
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/learning/graph?limit=500');
    expect(map).toEqual({
      entities: [{ name: 'A', type: 'person', firstSeen: 120, seq: 0 }, { name: 'B', type: 'city', firstSeen: null, seq: 1 }],
      relations: [{ source: 'A', relation: 'lives_in', target: 'B' }], notes: [], skills: [], missing: [], drift: '',
      clipped: false, relationsClipped: true, notesClipped: false, skillsClipped: false, skipped: 0,
    });
    expect(JSON.stringify(map)).not.toContain('PRIVATE');
  });

  it.each([
    { nodes: 'no', edges: [] },
    { error: 'graph not available', nodes: [], edges: [] },
  ])('rejects a malformed map %#', async value => {
    vi.mocked(fetch).mockResolvedValue(json(value));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('leaves one odd entry out and counts it, instead of failing the whole map', async () => {
    vi.mocked(fetch).mockResolvedValue(json({
      nodes: [
        entity('Andrei', 'person', 1),
        entity('Berlin\nParis', 'city', 2),      // a line break the ingester can produce
        entity('x'.repeat(300), 'city'),
        entity('Odd', 'T'.repeat(90)),            // over-long type: drawn as unknown
        {},
      ],
      edges: [edge('Andrei', 'knows', 'Odd'), edge('Andrei', 'knows', 'Berlin\nParis') /* endpoint left out */, edge('Andrei', 'knows', 'GHOST')],
    }));
    const map = await loadMemoryMap();
    expect(map.entities.map(e => [e.name, e.type])).toEqual([['Andrei', 'person'], ['Odd', 'unknown']]);
    expect(map.relations).toEqual([{ source: 'Andrei', relation: 'knows', target: 'Odd' }]);
    expect(map.skipped).toBe(3);
  });

  it('leaves a fact with a control character out of the page and counts it', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ axis: 'known', clipped: false, bounds, facts: [
      { id: 1, subject: 'a', predicate: 'p', object: 'b', valid_from: 1, valid_to: null, ingested_at: 1 },
      { id: 2, subject: 'a\nb', predicate: 'p', object: 'b', valid_from: 1, valid_to: null, ingested_at: 1 },
    ] }));
    const page = await loadFacts('known', 5);
    expect(page.facts.map(f => f.id)).toEqual([1]);
    expect(page.skipped).toBe(1);
  });

  it('requests the facts for an axis and instant and validates the page', async () => {
    vi.mocked(fetch).mockResolvedValue(json({
      at: 250, axis: 'known', clipped: false, bounds,
      facts: [{ id: 1, subject: 'andrei', predicate: 'lives_in', object: 'Bucharest', valid_from: 100, valid_to: null, ingested_at: 100, invalidated_at: null }],
    }));
    const page = await loadFacts('known', 250.5);
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/kg/facts/as-of?axis=known&at=250.5&limit=500');
    expect(page.facts[0]).toMatchObject({ subject: 'andrei', predicate: 'lives_in', object: 'Bucharest', ingestedAt: 100 });
    expect(page.bounds).toEqual({ count: 2, firstIngested: 100, lastIngested: 300, firstValid: 100, lastChange: 400 });
  });

  it('omits `at` for "now" and refuses a bad axis or a malformed fact', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ at: null, axis: 'valid', clipped: false, bounds, facts: [] }));
    await loadFacts('valid', null);
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/kg/facts/as-of?axis=valid&limit=500');
    await expect(loadFacts('sideways' as any, null)).rejects.toMatchObject({ code: 'unavailable' });
    vi.mocked(fetch).mockResolvedValue(json({ axis: 'known', clipped: false, bounds, facts: 'no' }));
    await expect(loadFacts('known', 1)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads notes and skills of the same payload with the exact ids their edit and delete take', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ edges: [], missing: ['facts', 'nonsense'], nodes: [
      { id: 'skill:core', kind: 'skill', label: 'core', type: 'skill', learned: false, essential: true, disabled: false, epoch: null },
      { id: 'memory:user:00112233aabbccdd', kind: 'memory', label: 'user profile', type: 'user', text: 'lives in\u202e Osgiliath\nnow', text_cut: true, epoch: 50 },
      { id: 'skill:tidy notes', kind: 'skill', label: 'tidy notes', type: 'office', text: 'Tidies.', learned: true, pinned: true, pending_review: false, epoch: 90, learned_epoch: 60 },
      { id: 'learning:4', kind: 'memory', label: 'x', type: 'elsewhere', text: 'y', epoch: 1 },
      { id: 'learning:5', kind: 'memory', label: 'preference/tone', type: 'facts', text: 'concise', epoch: 1e13 },
    ] }));
    const map = await loadMemoryMap();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(map.skills).toEqual([
      { name: 'core', category: '', essential: true, disabled: false, seq: 0 },
      { name: 'tidy notes', category: 'office', essential: false, disabled: false, seq: 2, learned: true, id: 'skill:tidy notes', text: 'Tidies.', ts: 90, learnedTs: 60, pinned: true, pending: false },
    ]);
    expect(map.notes).toEqual([{ id: 'memory:user:00112233aabbccdd', store: 'user', label: 'user profile', text: 'lives in Osgiliath now', cut: true, ts: 50, seq: 1 }]);
    expect(map.missing).toEqual(['facts']);
    expect(map.skipped).toBe(2);
  });

  it('reads, writes and removes one learned entry by its exact id, as the admin', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    const path = '/api/dashboard/today/entries/skill%3Atidy%20notes';
    vi.mocked(fetch).mockResolvedValueOnce(json({ entry: { entry_id: 'skill:tidy notes', store: 'skill', value: 'Tidies.', content: '---\nname: tidy notes\n---\n' } }));
    expect(await loadEntry('skill:tidy notes')).toEqual({ text: '---\nname: tidy notes\n---\n', withheld: '' });
    vi.mocked(fetch).mockResolvedValueOnce(json({ entry: { entry_id: 'learning:9', store: 'facts', value: 'v' } }));
    await expect(loadEntry('learning:8')).rejects.toMatchObject({ code: 'unavailable' });        // another entry's answer
    vi.mocked(fetch).mockResolvedValueOnce(json({ entry: { entry_id: 'skill:p', store: 'skill', value: 'd', content: null, content_withheld: 'awaits review' } }));
    expect(await loadEntry('skill:p')).toEqual({ text: null, withheld: 'awaits review' });

    vi.mocked(fetch).mockResolvedValueOnce(json({ ok: true, changed: false }));
    expect(await updateEntry('skill:tidy notes', 'new')).toBe(false);
    const [patched, patch] = vi.mocked(fetch).mock.calls.slice(-1)[0] as [string, RequestInit];
    expect([patched, patch.method, JSON.parse(patch.body as string)]).toEqual([path, 'PATCH', { value: 'new' }]);
    expect(JSON.stringify(patch.headers)).toContain('adm');

    vi.mocked(fetch).mockResolvedValueOnce(json({ ok: true, archived_to: '/a', references: [{ skill: 'tidy notes', left: [{ holder: 'job' }] }, { skill: 'tidy notes', left: [] }] }));
    expect(await removeEntry('skill:tidy notes')).toEqual({ archivedTo: '/a', references: [{ skill: 'tidy notes', left: [{ holder: 'job' }] }] });
    const [removed, del] = vi.mocked(fetch).mock.calls.slice(-1)[0] as [string, RequestInit];
    expect([removed, del.method]).toEqual([path, 'DELETE']);
    expect(JSON.stringify(del.headers)).toContain('adm');

    vi.mocked(fetch).mockResolvedValueOnce(json({ error: "'tidy notes' is pinned: unpin it first", reason: 'skill_pinned' }, 409));
    await expect(removeEntry('skill:tidy notes')).rejects.toMatchObject({ code: 'invalid', detail: expect.stringContaining('unpin it first') });
    // After a 401 on an owner's call the client asks whether the person's own sign-in still holds, and here it does.
    vi.mocked(fetch).mockResolvedValueOnce(json({ detail: 'admin token required' }, 401)).mockResolvedValueOnce(json({ agents: [] }));
    await expect(removeEntry('skill:tidy notes')).rejects.toMatchObject({ code: 'admin' });
    vi.mocked(fetch).mockResolvedValueOnce(json({ error: 'kernel denied: halted' }, 403));
    await expect(updateEntry('skill:tidy notes', 'x')).rejects.toMatchObject({ code: 'denied' });
  });

  it('tells a kernel/contract denial from an authentication failure on 403', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ error: 'kernel denied: halted' }, 403));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'denied', detail: 'kernel denied: halted' });
    vi.mocked(fetch).mockResolvedValue(json({ detail: 'forbidden' }, 403));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'auth' });
    vi.mocked(fetch).mockResolvedValue(json({}, 401));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'auth' });
  });
});

describe('memory graph writes use only the mediated routes', () => {
  it('saves an entity with a body of name/type/properties and no capability header', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ ok: true, entity: { name: 'Andrei', type: 'person', properties: {} } }));
    const saved = await saveEntity('Andrei', 'person', { city: 'Cluj' });
    const [path, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/kg/entities');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ name: 'Andrei', type: 'person', properties: { city: 'Cluj' } });
    expect(JSON.stringify(init.headers).toLowerCase()).not.toContain('capability');
    expect(saved).toMatchObject({ name: 'Andrei', type: 'person' });
  });

  it('a 200 whose body says ok:false is not a save: the edit was not stored', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ ok: false, entity: { name: 'A', type: 'person', properties: { old: 1 } } }));
    await expect(saveEntity('A', 'person', { city: 'Cluj' })).rejects.toMatchObject({ code: 'unavailable' });
    vi.mocked(fetch).mockResolvedValue(json({ ok: false, entity: null }));
    await expect(saveEntity('A', 'person', {})).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('refuses an unsafe type locally, mirroring the server, without a request', async () => {
    await expect(saveEntity('A', 'bad type!', {})).rejects.toMatchObject({ code: 'invalid' });
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    [400, { error: 'invalid entity type' }, 'invalid', 'invalid entity type'],
    [403, { error: 'kernel denied: halted' }, 'denied', 'kernel denied: halted'],
    [403, { error: 'contract denied: unknown_operation' }, 'denied', 'contract denied: unknown_operation'],
    [503, { error: 'graph not available' }, 'unavailable', 'graph not available'],
    [401, { detail: 'nope' }, 'auth', ''],
  ])('maps %s to %s keeping the server message', async (status, body, code, detail) => {
    vi.mocked(fetch).mockResolvedValue(json(body, status as number));
    await expect(saveEntity('A', 'person', {})).rejects.toMatchObject(detail ? { code, detail } : { code });
  });

  it('deletes one encoded path segment and returns the retracted-fact count', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ ok: true, deleted: 'A B ?', facts_retracted: 3 }));
    expect(await removeEntity('A B ?')).toEqual({ factsRetracted: 3, graphDeleted: true });
    const [path, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/kg/entities/' + encodeURIComponent('A B ?'));
    expect(init.method).toBe('DELETE');
  });

  it('deletes as the owner when their token is stored: another user cannot end what the owner said (H447)', async () => {
    vi.mocked(fetch).mockImplementation(async () => json({ ok: true, facts_retracted: 1 }));
    await removeEntity('Dana');
    localStorage.setItem('hud.admin_token', 'adm');
    await removeEntity('Dana');
    const sent = vi.mocked(fetch).mock.calls.map(call => (call[1]!.headers as Record<string, string>)['X-Admin-Token']);
    expect(sent).toEqual([undefined, 'adm']);
  });

  it('does not call a lost reply or a 500 "nothing changed": the result is unknown', async () => {
    vi.mocked(fetch).mockRejectedValue(new TypeError('network'));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'unknown' });
    await expect(saveEntity('A', 'person', {})).rejects.toMatchObject({ code: 'unknown' });
    vi.mocked(fetch).mockResolvedValue(json({ error: 'boom' }, 500));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'unknown' });
    vi.mocked(fetch).mockResolvedValue(json({ error: 'graph not available' }, 503));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('never sends a dot segment, which a URL path cannot carry', async () => {
    for (const name of ['..', '.']) {
      await expect(removeEntity(name)).rejects.toMatchObject({ code: 'unaddressable' });
      await expect(loadEntity(name)).rejects.toMatchObject({ code: 'unaddressable' });
      await expect(saveEntity(name, 'person', {})).rejects.toMatchObject({ code: 'unaddressable' });
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it('carries a name with a slash or a backslash as one percent-encoded segment', async () => {
    for (const name of ['AC/DC', 'x\\y', '/lead', 'trail/']) {
      vi.mocked(fetch).mockClear();
      vi.mocked(fetch).mockResolvedValue(json({ ok: true, deleted: name, graph_deleted: true, facts_retracted: 0 }));
      await removeEntity(name);
      const [path] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
      expect(path).toBe('/api/kg/entities/' + encodeURIComponent(name));
      expect(path.slice('/api/kg/entities/'.length)).not.toMatch(/[/\\]/);
    }
    vi.mocked(fetch).mockClear();
    vi.mocked(fetch).mockResolvedValue(json({ entity: { name: 'AC/DC', type: 'band', properties: { k: 'v' } } }));
    expect(await loadEntity('AC/DC')).toMatchObject({ name: 'AC/DC', type: 'band' });
  });

  it('refuses to edit a name with surrounding whitespace, because the server stores the exact name', async () => {
    for (const name of ['Foo ', ' Foo', 'Foo\u00a0']) {
      await expect(saveEntity(name, 'person', {})).rejects.toMatchObject({ code: 'padded' });
    }
    expect(fetch).not.toHaveBeenCalled();
    expect(isEditable('Foo ')).toBe(false);
    expect(isEditable('Foo')).toBe(true);
    expect(isAddressable('Foo ')).toBe(true);                 // Delete still works by path
  });

  it('leaves out a name that the map code would clean to nothing', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ nodes: [entity('\u202e', 'x', 1), entity('\u0085', 'x', 1), entity('Ok', 'x', 1)], edges: [] }));
    const data = await loadMemoryMap();
    expect(data.entities.map(e => e.name)).toEqual(['Ok']);
    expect(data.skipped).toBe(2);
  });

  it('shows a kernel refusal on delete and a 404 as not found', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ error: 'kernel denied: halted' }, 403));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'denied', detail: 'kernel denied: halted' });
    vi.mocked(fetch).mockResolvedValue(json({ error: 'not found' }, 404));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'notfound' });
  });

  it('switches a skill off through the admin-guarded switch route', async () => {
    localStorage.setItem('hud.admin_token', 'adm');
    vi.mocked(fetch).mockResolvedValue(json({ status: 'ok', changed: ['web-search'] }));
    const result = await switchSkill('web-search', false);
    const [path, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/skills/switch');
    expect(JSON.parse(init.body as string)).toEqual({ skill: 'web-search', enabled: false });
    expect(JSON.stringify(init.headers)).toContain('adm');
    expect(result.changed).toEqual(['web-search']);
    vi.mocked(fetch).mockResolvedValue(json({ error: 'admin required' }, 403));
    await expect(switchSkill('web-search', false)).rejects.toMatchObject({ code: 'admin' });
    vi.mocked(fetch).mockResolvedValue(json({ error: 'core is essential and cannot be switched off', reason: 'essential' }, 409));
    await expect(switchSkill('core', false)).rejects.toMatchObject({ code: 'invalid', detail: expect.stringContaining('essential') });
  });
});


describe('fix round 2: times a calendar cannot hold', () => {
  it('leaves out an entity or fact whose time Date cannot show, and counts it', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({
      nodes: [entity('Ok', 'x', 100), entity('Huge', 'x', 1e13)], edges: [],
    }));
    const map = await loadMemoryMap();
    expect(map.entities.map(e => e.name)).toEqual(['Ok']);
    expect(map.skipped).toBe(1);
    const f = (id: number, over = {}) => ({ id, subject: 'A', predicate: 'p', object: 'B', valid_from: 100, valid_to: null, ingested_at: 100, ...over });
    vi.mocked(fetch).mockResolvedValueOnce(json({
      axis: 'known', clipped: false, facts: [f(1), f(2, { ingested_at: 1e13 }), f(3, { valid_from: -1e13 }), f(4, { valid_to: 1e13 })],
      bounds: { count: 4, first_ingested: 100, last_ingested: 1e13, first_valid: 100, last_change: 1e13 },
    }));
    const page = await loadFacts('known', null);
    expect(page.facts.map(x => x.id)).toEqual([1]);
    expect(page.skipped).toBe(3);
    expect(page.bounds).toMatchObject({ firstIngested: 100, lastIngested: null, lastChange: null });
  });

  it('reports whether the delete reached the live graph', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ ok: true, deleted: 'A', graph_deleted: false, facts_retracted: 2 }));
    expect(await removeEntity('A')).toEqual({ factsRetracted: 2, graphDeleted: false });
    vi.mocked(fetch).mockResolvedValueOnce(json({ ok: true, deleted: 'A', facts_retracted: 0 }));
    expect(await removeEntity('A')).toEqual({ factsRetracted: 0, graphDeleted: true });
  });

  it('says which facts stay because only the owner may end them, and why a delete was refused', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ ok: true, deleted: 'A', facts_retracted: 0, facts_kept: 2 }));
    expect(await removeEntity('A')).toEqual({ factsRetracted: 0, graphDeleted: true, factsKept: 2 });
    vi.mocked(fetch).mockResolvedValueOnce(json({ error: 'Only the owner can delete what the owner said or confirmed.', facts_kept: 2 }, 403));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'denied', detail: 'Only the owner can delete what the owner said or confirmed.' });
  });

  it('says a dot segment cannot be addressed, with its own code', async () => {
    await expect(removeEntity('..')).rejects.toMatchObject({ code: 'unaddressable' });
    await expect(loadEntity('.')).rejects.toMatchObject({ code: 'unaddressable' });
  });
});

describe('mutation hardening: bounds and gates of the client', () => {
  const hugeBody = (bytes: number) => ({ nodes: [], edges: [], pad: 'x'.repeat(bytes) });

  it('maps a 401 on the admin-guarded skill switch to the admin code, not auth', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ detail: 'nope' }, 401));
    await expect(switchSkill('web-search', false)).rejects.toMatchObject({ code: 'admin' });
  });

  it('refuses a reply that declares or streams more than the read limit', async () => {
    const tooLongDeclared = new Response(JSON.stringify({ nodes: [], edges: [] }),
      { status: 200, headers: { 'Content-Type': 'application/json', 'Content-Length': String(5 * 1024 * 1024) } });
    vi.mocked(fetch).mockResolvedValueOnce(tooLongDeclared);
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
    const badLength = new Response(JSON.stringify({ nodes: [], edges: [] }),
      { status: 200, headers: { 'Content-Type': 'application/json', 'Content-Length': 'abc' } });
    vi.mocked(fetch).mockResolvedValueOnce(badLength);
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
    // No Content-Length: the streamed size is what is bounded (4 MiB for the map).
    vi.mocked(fetch).mockResolvedValueOnce(json(hugeBody(4.5 * 1024 * 1024)));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
    vi.mocked(fetch).mockResolvedValueOnce(json(hugeBody(1024)));
    await expect(loadMemoryMap()).resolves.toMatchObject({ entities: [] });
  });

  it('refuses a map with more than 3000 nodes or 4000 edges', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(json({ nodes: Array.from({ length: 3001 }, (_, i) => entity('E' + i)), edges: [] }));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
    vi.mocked(fetch).mockResolvedValueOnce(json({ nodes: [entity('E0')], edges: Array.from({ length: 4001 }, () => edge('E0', 'r', 'E0')) }));
    await expect(loadMemoryMap()).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('refuses a facts page that answers another axis, and a non-finite instant', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ at: 1, axis: 'valid', clipped: false, bounds, facts: [] }));
    await expect(loadFacts('known', 1)).rejects.toMatchObject({ code: 'unavailable' });
    for (const at of [Number.NaN, Number.POSITIVE_INFINITY]) {
      vi.mocked(fetch).mockClear();
      await expect(loadFacts('known', at)).rejects.toMatchObject({ code: 'unavailable' });
      expect(fetch).not.toHaveBeenCalled();
    }
  });

  it('accepts a 64 character type and refuses a 65 character one', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ ok: true, entity: { name: 'A', type: 'T', properties: {} } }));
    await expect(saveEntity('A', 'T' + 'a'.repeat(63), {})).resolves.toMatchObject({ name: 'A' });
    await expect(saveEntity('A', 'T' + 'a'.repeat(64), {})).rejects.toMatchObject({ code: 'invalid' });
  });

  it('refuses an entity reply that names another entity', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ entity: { name: 'Other', type: 'person', properties: {} }, relations: [] }));
    await expect(loadEntity('Andrei')).rejects.toMatchObject({ code: 'unavailable' });
    vi.mocked(fetch).mockResolvedValue(json({ entity: { name: 'Andrei', type: 'person', properties: { a: 1 } }, relations: [] }));
    await expect(loadEntity('Andrei')).resolves.toMatchObject({ properties: { a: 1 } });
  });

  it('maps 409 to invalid and a 5xx other than 503 to unknown on writes', async () => {
    vi.mocked(fetch).mockResolvedValue(json({ error: 'conflict' }, 409));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'invalid', detail: 'conflict' });
    vi.mocked(fetch).mockResolvedValue(json({ error: 'bad gateway' }, 502));
    await expect(removeEntity('A')).rejects.toMatchObject({ code: 'unknown' });
  });
});
