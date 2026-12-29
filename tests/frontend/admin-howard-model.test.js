// HowardModelRow (admin.js, llm.howard_model): the /admin page lists the models Ollama has on
// this machine, marks a saved one that is not installed, and saves with the rest of the page.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadHud } from './harness.js';

const json = (body) => Promise.resolve({ ok: true, json: async () => body });
const catalog = (state, ids) => ({
  providers: [{ name: 'ollama', catalog_state: state }],
  models: [...ids.map((id) => ({ id, provider: 'ollama', available: true })),
    { id: 'x:cloud', provider: 'ollama', available: true, cloud: true },
    { id: 'nomic-embed-text:latest', provider: 'ollama', available: true, embedding: true },
    { id: 'lm-model', provider: 'lm-studio', available: true }],
});

describe('HowardModelRow', () => {
  let env;
  afterEach(() => env && env.cleanup());

  async function row(listing, value) {
    const fetch = vi.fn((url) => json(url === '/api/models/local' ? listing : {}));
    env = loadHud({ files: ['i18n', 'data', 'components', 'admin'], expose: ['renderRow'], fetch, lang: 'ro' });
    const onUpdate = vi.fn();
    const { container } = env.render(env.React.createElement('div', null, env.hud.renderRow(
      { key: 'howard_model', kind: 'text', label: 'Howard', value }, 'howard_model', onUpdate)));
    await env.flush();
    return { container, onUpdate, fetch };
  }

  it('marks a model that is not installed and hands the pick to the page, which saves it', async () => {
    const { container, onUpdate, fetch } = await row(catalog('known', ['qwen3:8b', 'phi4:14b']), 'howard-lora-qwen-14b');
    const select = container.querySelector('select');
    expect([...select.querySelectorAll('option')].map((o) => o.textContent))
      .toEqual(['howard-lora-qwen-14b · neinstalat', 'qwen3:8b', 'phi4:14b']);
    env.selectOption(select, 'phi4:14b');
    expect(onUpdate).toHaveBeenCalledWith('howard_model', 'phi4:14b');
    // The default model of the other agents is not switched by this row.
    expect(fetch.mock.calls.some(([url]) => url === '/api/models/local/switch')).toBe(false);
  });

  it('takes a saved name without its tag for the installed model', async () => {
    const { container } = await row(catalog('known', ['jarvis-agentic:latest']), 'jarvis-agentic');
    expect(container.querySelector('select').value).toBe('jarvis-agentic:latest');
    expect(container.textContent).not.toContain('neinstalat');
  });

  it('says that Ollama gave no list and lets the name be typed', async () => {
    const { container, onUpdate } = await row(catalog('offline', []), 'qwen3:8b');
    expect(container.textContent).toContain('Ollama nu răspunde');
    env.type(container.querySelector('input'), 'phi4:14b');
    expect(onUpdate).toHaveBeenCalledWith('howard_model', 'phi4:14b');
  });
});
