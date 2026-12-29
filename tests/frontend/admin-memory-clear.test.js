// MemoryClear (admin.js): a refused clear is shown as the refusal, not as the button's own words (H190).
import { afterEach, expect, it, vi } from 'vitest';
import { loadHud } from './harness.js';

let env;
afterEach(() => { env && env.cleanup(); vi.restoreAllMocks(); });

it('shows why the hub refused to clear the session memory', async () => {
  const fetch = vi.fn((url) => Promise.resolve(url === '/api/admin/memory/clear'
    ? { ok: false, json: async () => ({ error: 'kernel denied: halted', reason: 'kernel_denied' }) }
    : { ok: true, json: async () => ({}) }));
  env = loadHud({ files: ['i18n', 'data', 'components', 'admin'], expose: ['MemoryClear'], fetch, lang: 'en' });
  env.window.confirm = () => true;
  const onToast = vi.fn();
  const { container } = env.render(env.React.createElement(env.hud.MemoryClear, { onToast }));
  container.querySelector('button').click();
  await env.flush();
  expect(onToast).toHaveBeenCalledWith('kernel denied: halted');
});
