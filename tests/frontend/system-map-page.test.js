import fs from 'node:fs';
import path from 'node:path';
import { afterEach, expect, it } from 'vitest';
import { JSDOM } from 'jsdom';

const agents = path.resolve(import.meta.dirname, '../../agents');
const topology = JSON.parse(fs.readFileSync(path.join(agents, 'core/system_map/topology.json'), 'utf8'));
let dom;
afterEach(() => dom.window.close());

/* The page GET /map serves, over the feed GET /api/system-map answers. The hub writes nervaAppUrl
   into the page; `answers` are the replies of the feed in turn (null = the hub does not answer). */
function openMap(answers) {
  const ticks = [];
  dom = new JSDOM(fs.readFileSync(path.join(agents, 'web/system_map.html'), 'utf8'), {
    runScripts: 'dangerously', url: 'http://localhost:8080/map',
    beforeParse(window) {
      window.nervaAppUrl = route => route;
      window.setInterval = run => { ticks.push(run); return 0; };
      window.fetch = async route => {
        const nodes = route === '/api/system-map' ? answers.shift() : null;
        if (!nodes) throw new Error('unreachable');
        return { ok: true, json: async () => ({ topology_version: topology.version, generated_at: 0,
          initialized: true, nodes, edges: {}, topology }) };
      };
    },
  });
  return () => ticks[0]();
}
const settled = () => new Promise(resolve => setTimeout(resolve, 0));
const card = label => [...dom.window.document.querySelectorAll('#cards .card')]
  .find(c => c.querySelector('b').textContent === label);
const rows = label => Object.fromEntries([...card(label).querySelectorAll('.kv')]
  .map(kv => [...kv.children].map(span => span.textContent)));

it('shows on the card of a chosen node the source its status was read from', async () => {
  const next = openMap([
    { local: { status: 'attention', stats: { available: false }, evidence: 'hybrid_router.local' },
      orch: { status: 'ok', stats: { agents: 18 }, evidence: 'orchestrator' },
      memory: { status: 'unknown', stats: {}, evidence: null } },
    null,
  ]);
  await settled();
  // From the box on the drawing to its card, and from the card to the source.
  const box = dom.window.document.getElementById('node-local');
  expect(box.getAttribute('class')).toBe('node attention');
  expect(card(box.querySelector('text').textContent).querySelector('.st').textContent).toBe('attention');
  expect(rows('Local LLM')).toEqual({ available: 'false', evidence: 'hybrid_router.local' });
  expect(rows('Orchestrator').evidence).toBe('orchestrator');
  expect(rows('Memory')).not.toHaveProperty('evidence');

  // With the hub gone no old source stays on screen beside a status that is no longer read.
  await next();
  expect(card('Local LLM').querySelector('.st').textContent).toBe('unknown');
  expect(rows('Local LLM')).toEqual({});
});
