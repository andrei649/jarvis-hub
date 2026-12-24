// The global settings page (/admin): the owner sets the names chat exports use for them, and
// sees what Howard's last import read (GET /api/ingestion/provenance, `last_import`).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadHud } from './harness.js';

const WARNING = '3 WhatsApp messages were read and none is yours: no name is set for you.';
const settings = { memory: [{ key: 'export_owner_names', value: '', label: 'Your names', kind: 'text' }] };

describe('/admin — the owner\'s names in chat exports', () => {
  let env;
  afterEach(() => env && env.cleanup());

  async function page(lastImport, onUpdate = vi.fn()) {
    const fetch = vi.fn((url) => Promise.resolve({
      ok: true, json: async () => (url === '/api/ingestion/provenance' ? { last_import: lastImport } : {}),
    }));
    env = loadHud({ files: ['i18n', 'data', 'components', 'admin'], expose: ['GlobalConfigPage'], fetch, lang: 'ro' });
    const { container } = env.render(env.React.createElement(env.hud.GlobalConfigPage,
      { settings, dirty: {}, onUpdate, onSave: vi.fn() }));
    await env.flush();
    return container;
  }

  it('shows the setting, the counts, the warning and the senders to copy a name from', async () => {
    const c = await page({ total_messages: 3, my_messages: 0, warnings: [WARNING], senders: [{ name: 'Mara Pop', messages: 2 }] });
    expect(c.textContent).toContain('Numele tale în exporturile WhatsApp / Facebook');
    expect(c.textContent).toContain('3 mesaje citite, 0 ale tale');
    expect(c.textContent).toContain(WARNING);
    expect(c.textContent).toContain('Mara Pop (2)');
  });

  it('says so when nothing was imported yet', async () => {
    expect((await page(null)).textContent).toContain('Niciun import încă');
  });
});
