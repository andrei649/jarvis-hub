import { expect, test, type Page } from '@playwright/test';
const defaults={accent:'cyan',look:'obsidian',density:'normal',motion:'system',scanline:'on',dotgrid:'off'};
const headers={'X-User-Token':'h130-isolated-test-token'};

/* Since the Ledger cutover the palette is the search and command sheet (PHASE_B_PLAN.md §3.7,
   §8.2 row 35): it opens from the masthead's Find button and keeps the old palette's appearance
   rows word for word, listed once something is typed. The values asserted are unchanged. */
const SHEET = 'Search or run a command';
/** Opens the sheet from Find and types a row's own words; returns that row. */
async function sheetRow(page: Page, label: string) {
  await page.getByRole('button',{name:/^Search or run a command/}).click();
  const sheet=page.getByRole('dialog',{name:SHEET});
  await expect(sheet).toBeVisible();
  await sheet.getByRole('combobox').fill(label);
  const row=sheet.getByRole('option').filter({has:page.getByText(label,{exact:true})});
  await expect(row).toHaveCount(1);
  return row;
}

for (const prefix of ['', '/one']) {
  test(`appearance follows the owner across browsers at ${prefix || '/'}`, async ({page,browser,baseURL,request}) => {
    await request.put(prefix+'/api/preferences/appearance',{data:defaults});
    // A choice made before the first read lands is sent against no revision: the hub answers 409
    // and the client reads again and resends it (appearance.ts), so the first PUT below would not
    // be the save this test pins. Wait for that read, as an owner choosing after load does; a cold
    // fixture hub answers it after the sheet is already open.
    const hydrated=page.waitForResponse(r=>r.url().endsWith('/api/preferences/appearance') && r.request().method()==='GET');
    await page.goto(prefix+'/v2/chat?demo=1');
    expect((await hydrated).ok()).toBe(true);
    await expect(page.locator('.hud-root')).toHaveAttribute('data-accent','cyan');
    const violet=await sheetRow(page,'Accent · Violet');
    const saved=page.waitForResponse(r=>r.url().endsWith('/api/preferences/appearance') && r.request().method()==='PUT');
    await violet.click();
    expect((await saved).status()).toBe(200);
    await expect(page.getByRole('dialog',{name:SHEET})).toHaveCount(0);
    await expect(page.locator('.hud-root')).toHaveAttribute('data-accent','violet');
    const fresh=await browser.newContext({baseURL,extraHTTPHeaders:headers,reducedMotion:'reduce'});
    const second=await fresh.newPage();
    try {
      await second.goto(prefix+'/v2/chat?demo=1');
      await expect(second.locator('.hud-root')).toHaveAttribute('data-accent','violet');
      await expect(second.locator('.hud-root')).toHaveAttribute('data-motion','calm');
      await second.evaluate(()=>localStorage.clear());
      await second.reload();
      await expect(second.locator('.hud-root')).toHaveAttribute('data-accent','violet');
      await fresh.setOffline(true);
      await (await sheetRow(second,'Look · Graphite')).click();
      await expect(second.getByText('Appearance saved on this browser only. Sync failed.')).toBeVisible();
      await expect(second.locator('.hud-root')).toHaveAttribute('data-look','graphite');
      await fresh.setOffline(false);
      // The browser online event retries the durable explicit edit automatically.
      await expect(second.getByText('Appearance saved on this browser only. Sync failed.')).toHaveCount(0);
      await expect.poll(async()=> (await (await request.get(prefix+'/api/preferences/appearance')).json()).preferences.look).toBe('graphite');
      await page.reload();
      await expect(page.locator('.hud-root')).toHaveAttribute('data-look','graphite');
    } finally {await fresh.close();}
  });
}

test('two offline tabs retain different edits after both tabs close, without Web Locks', async ({page,context,request}) => {
  await context.addInitScript(()=>Object.defineProperty(navigator,'locks',{value:undefined,configurable:true}));
  await request.put('/api/preferences/appearance',{data:defaults});
  const second=await context.newPage();
  await page.goto('/v2/chat?demo=1');await second.goto('/v2/chat?demo=1');
  await expect(page.locator('.hud-root')).toHaveAttribute('data-accent','cyan');
  await context.setOffline(true);
  await (await sheetRow(page,'Accent · Violet')).click();
  await expect(page.getByText('Appearance saved on this browser only. Sync failed.')).toBeVisible();
  await (await sheetRow(second,'Look · Graphite')).click();
  await expect(second.getByText('Appearance saved on this browser only. Sync failed.')).toBeVisible();
  await page.close();await second.close();await context.setOffline(false);
  const restored=await context.newPage();await restored.goto('/v2/chat?demo=1');
  await expect(restored.locator('.hud-root')).toHaveAttribute('data-accent','violet');
  await expect(restored.locator('.hud-root')).toHaveAttribute('data-look','graphite');
  await expect.poll(async()=> (await (await request.get('/api/preferences/appearance')).json()).preferences).toMatchObject({accent:'violet',look:'graphite'});
});

/* H134 — the owner's theme and layout from the first frame. The sampler runs before the page and notes
   what every frame shows; the program of the page is held back until the first look was read. */
const THEME = '/api/preferences/appearance/theme';
async function saveTheme(request: import('@playwright/test').APIRequestContext, prefix: string, colours: object) {
  const kept = (await (await request.get(prefix + THEME)).json()).theme;
  const saved = await request.put(prefix + THEME, {data: {replaces: kept?.id ?? null,
    theme: {name: 'Harbour', base: 'ledger', shape: 'round', fonts: {ui: 'space-grotesk'}, colours}}});
  expect(saved.status(), await saved.text()).toBe(200);
}
const LOOK = () => {
  const root = document.documentElement, style = getComputedStyle(root);
  return [root.dataset.look, root.dataset.scheme, root.dataset.layout, style.backgroundColor, style.getPropertyValue('--n-r-control').trim(),
    document.querySelector('meta[name="theme-color"]')?.getAttribute('content')].join(' ');
};
async function sampled(page: Page) {
  await page.addInitScript(`(() => { const look = ${LOOK.toString()}; const seen = window.__seen = [];
    const frame = () => { if (document.documentElement && document.body) { const now = look(); if (seen.at(-1) !== now) seen.push(now); } requestAnimationFrame(frame); };
    requestAnimationFrame(frame); })()`);
}
const looks = (page: Page) => page.evaluate(() => (window as unknown as {__seen: string[]}).__seen);

for (const prefix of ['', '/one']) {
  test(`a fresh browser paints the owner theme and layout from the first frame at ${prefix || '/'}`, async ({browser, baseURL, request}) => {
    await request.put(prefix + '/api/preferences/appearance', {data: {...defaults, look: 'atlas', scheme: 'light', layout: 'wide'}});
    await saveTheme(request, prefix, {light: {bg: '#e8f0fa'}, dark: {bg: '#101820'}});
    const fresh = await browser.newContext({baseURL, extraHTTPHeaders: headers});
    try {
      const page = await fresh.newPage();
      await sampled(page);
      let release = () => {};
      const held = new Promise<void>((done) => { release = done; });
      await page.route('**/v2/assets/*.js', async (route) => { await held; await route.continue(); });
      await page.goto(prefix + '/v2/chat?demo=1', {waitUntil: 'commit'});
      const first = 'ledger light wide rgb(232, 240, 250) 999px #e8f0fa';
      await expect.poll(() => looks(page)).toEqual([first]);      // drawn, with none of the page's program
      expect(await page.locator('.hud-root').count()).toBe(0);
      const answered = page.waitForResponse((r) => r.url().endsWith('/api/preferences/appearance'));
      release();
      await answered;
      await expect(page.locator('.hud-root')).toHaveAttribute('data-look', 'ledger');
      await page.waitForTimeout(400);
      expect(await looks(page)).toEqual([first]);

      // Another device changes the theme and the layout: this browser's own copy is now the older one.
      await saveTheme(request, prefix, {light: {bg: '#faf0e8'}});
      await request.put(prefix + '/api/preferences/appearance', {data: {layout: 'centred'}});
      await page.reload();
      await expect(page.locator('.hud-root')).toBeVisible();
      await page.waitForTimeout(400);
      expect(await looks(page)).toEqual(['ledger light centred rgb(250, 240, 232) 999px #faf0e8']);
    } finally { await fresh.close(); }
  });
}

for (const colorScheme of ['dark', 'light'] as const) {
  test(`"same as system" is answered before the first frame on a ${colorScheme} system`, async ({browser, baseURL, request}) => {
    await request.put('/api/preferences/appearance', {data: {...defaults, look: 'atlas', scheme: 'system', layout: 'standard'}});
    await saveTheme(request, '', {light: {bg: '#e8f0fa'}, dark: {bg: '#101820'}});
    const fresh = await browser.newContext({baseURL, extraHTTPHeaders: headers, colorScheme});
    try {
      const page = await fresh.newPage();
      await sampled(page);
      await page.goto('/v2/chat?demo=1');
      await expect(page.locator('.hud-root')).toBeVisible();
      await page.waitForTimeout(400);
      expect(await looks(page)).toEqual([colorScheme === 'dark'
        ? 'ledger dark standard rgb(16, 24, 32) 999px #101820' : 'ledger light standard rgb(232, 240, 250) 999px #e8f0fa']);
    } finally { await fresh.close(); }
  });
}

test('an owner makes a theme on the page, is told what is hard to read, and sees it at once', async ({page, request}) => {
  await request.put('/api/preferences/appearance', {data: {...defaults, look: 'ledger', scheme: 'dark', layout: 'standard', font: 'system-mono'}});
  const kept = (await (await request.get(THEME)).json()).theme;
  if (kept) await request.delete(`${THEME}?id=${kept.id}`);
  await page.goto('/v2/console/appearance?demo=1');
  await page.getByRole('button', {name: 'Make a theme'}).click();
  const form = page.locator('[data-own-theme-editor]');
  await form.getByRole('textbox', {name: 'Name'}).fill('Harbour');
  await form.getByLabel('Page', {exact: true}).fill('#c8ccd0');
  await form.getByRole('button', {name: 'Save and use'}).click();
  await expect(form.getByRole('alert')).toContainText('Dark · Words on Page: contrast');
  await expect(page.locator('html')).not.toHaveAttribute('data-own-theme', /./);
  await form.getByLabel('Page', {exact: true}).fill('#101820');
  await form.getByLabel('Controls and menus').selectOption('space-grotesk');
  await form.getByRole('button', {name: 'Save and use'}).click();
  await expect(form.getByText('Saved. Your theme is in use.')).toBeVisible();
  await expect(page.getByRole('button', {name: 'Harbour'})).toHaveAttribute('aria-pressed', 'true');
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor)).toBe('rgb(16, 24, 32)');
  // the typeface chosen for every theme stays above this one's, now and in the next page
  const face = () => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--n-font-ui'));
  expect(await face()).toContain('ui-monospace');
  await page.reload();
  await expect(page.getByRole('button', {name: 'Harbour'})).toHaveAttribute('aria-pressed', 'true');
  expect(await face()).toContain('ui-monospace');
  await page.getByRole('button', {name: 'Ledger', exact: true}).click();
  await expect(page.locator('html')).not.toHaveAttribute('data-own-theme', /./);
});

test('each layout draws the same page at its own width, Home with its day, conversation and docket', async ({browser, baseURL, request}) => {
  await request.put('/api/preferences/appearance', {data: {...defaults, look: 'ledger', layout: 'standard', font: 'theme'}});
  const large = await browser.newContext({baseURL, extraHTTPHeaders: headers, viewport: {width: 1920, height: 1080}});
  try {
    const page = await large.newPage();
    const width = (selector: string) => page.locator(selector).first().evaluate((e) => Math.round(e.getBoundingClientRect().width));
    const at = async (layout: string, path: string, shown: string) => {
      await request.put('/api/preferences/appearance', {data: {layout}});
      await page.goto(path);
      await expect(page.locator(shown).first()).toBeVisible();
      await expect(page.locator('html')).toHaveAttribute('data-layout', layout);
    };
    const pages: Record<string, number> = {};
    for (const layout of ['standard', 'wide', 'centred']) {
      await at(layout, '/v2/console/appearance?demo=1', '.n-areapage__main');
      pages[layout] = await width('.n-areapage__main');
      expect(await width('.n-areapage__contents')).toBeGreaterThan(150);   // the list of pages stays beside the page
    }
    expect(pages.wide).toBeGreaterThan(pages.standard);
    expect(pages.centred).toBeLessThan(1100);
    await at('centred', '/v2/?demo=1', '.n-spread__cell--talk');
    for (const part of ['.n-spread__cell--talk', '.n-spread__cell--docket', '.n-dayband']) await expect(page.locator(part)).toBeVisible();
    await at('standard', '/v2/?demo=1', '.n-spread__cell--day');
  } finally { await large.close(); }
});

test('a theme made for VS Code is installed from a file, stays from the first frame on, changes no state colour, and is removed', async ({page, request}) => {
  await request.put('/api/preferences/appearance', {data: {...defaults, look: 'atlas', scheme: 'light', layout: 'standard'}});
  const signs = () => page.evaluate(() => ['ok', 'warn', 'bad', 'info', 'cloud', 'accent', 'stop'].map((role) =>
    getComputedStyle(document.documentElement).getPropertyValue(`--n-${role}`).trim()));
  await request.put('/api/preferences/appearance', {data: {look: 'ledger', scheme: 'dark'}});
  await page.goto('/v2/console/appearance?demo=1');
  await expect(page.locator('html')).toHaveAttribute('data-look', 'ledger');
  const ledger = await signs();
  await request.put('/api/preferences/appearance', {data: {look: 'atlas', scheme: 'light'}});
  await sampled(page);
  await page.reload();

  const part = page.locator('[data-theme-install]');
  await part.locator('input[type="file"]').setInputFiles({name: 'fjord.json', mimeType: 'application/json', buffer: Buffer.from(`{ // Fjord
    "name": "Fjord", "type": "dark", "colors": {"editor.background": "#101820", "editor.foreground": "#5a6672",
    "sideBar.background": "#0c1218", "errorForeground": "#00ff00", "button.background": "#ffffff",},}`)});
  await expect(part.getByText('From a file. It names no licence.')).toBeVisible();
  await expect(part.locator('[data-theme-found] .n-theme-scope')).toHaveCSS('background-color', 'rgb(16, 24, 32)');
  await part.getByText(/of its colours w(as|ere) adjusted for Nerva/).click();
  await expect(part.getByText('Words: #5a6672')).toBeVisible();
  await part.getByRole('button', {name: 'Install', exact: true}).click();
  await expect(part.getByText('Installed. The page stays as it is until you use it.')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-look', 'atlas');
  await part.getByRole('button', {name: 'Use it'}).click();
  const fjord = page.getByRole('button', {name: 'Fjord', exact: true});
  await expect(fjord).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('html')).toHaveAttribute('data-scheme', 'dark');      // the owner's scheme is light, the theme has only dark
  expect(await signs()).toEqual(ledger);

  await page.reload();
  await expect(fjord).toHaveAttribute('aria-pressed', 'true');
  await page.waitForTimeout(400);
  const seen = await looks(page);
  expect(seen).toHaveLength(1);
  expect(seen[0]).toContain('ledger dark standard rgb(16, 24, 32)');

  await part.getByRole('button', {name: 'Remove Fjord'}).click();
  await part.getByRole('button', {name: 'Remove it'}).click();
  await expect(fjord).toHaveCount(0);
  await expect(page.locator('html')).not.toHaveAttribute('data-own-theme', /./);
  await expect(page.locator('html')).toHaveAttribute('data-look', 'atlas');
  await expect(page.locator('html')).toHaveAttribute('data-scheme', 'light');
  expect(JSON.stringify(await (await request.get('/api/preferences/appearance/themes')).json())).not.toContain('Fjord');
});

/* H617 — the look back to Nerva's own in one step, from the keyboard, on every browser of the owner. */
for (const prefix of ['', '/one']) {
  test(`one reset puts palette and typography back on every browser and keeps the language at ${prefix || '/'}`, async ({page, browser, baseURL, request}) => {
    await request.put(prefix + '/api/preferences/appearance', {data: {...defaults, look: 'graphite', scheme: 'light', font: 'system-mono',
      density: 'compact', layout: 'wide', accent: 'violet', scanline: 'off', lang: 'ro', own_theme: 'off'}});
    const drawn = (on: Page) => on.evaluate(() => {
      const root = document.documentElement, style = getComputedStyle(root);
      return {look: root.dataset.look, scheme: root.dataset.scheme, font: root.dataset.font, density: root.dataset.density, layout: root.dataset.layout,
        ground: style.backgroundColor, face: style.getPropertyValue('--n-font-ui').trim(), lang: root.lang};
    });
    const shipped = {look: 'ledger', scheme: 'dark', font: 'theme', density: 'normal', layout: 'standard', lang: 'ro'};
    await page.goto(prefix + '/v2/chat?demo=1');
    await expect(page.locator('html')).toHaveAttribute('data-look', 'graphite');
    await expect(page.locator('.hud-root')).toBeVisible();      // the hub wrote the look; the keys need the program
    const before = await drawn(page);
    expect(before.face).toContain('monospace');

    await page.keyboard.press('Control+k');
    await page.getByRole('dialog').getByRole('combobox').fill('Resetează aspectul');
    await page.keyboard.press('Enter');
    const cancel = page.getByRole('button', {name: 'Anulează', exact: true});
    await expect(cancel).toBeFocused();
    expect((await (await request.get(prefix + '/api/preferences/appearance')).json()).preferences.look).toBe('graphite');
    const saved = page.waitForResponse((r) => r.url().endsWith('/api/preferences/appearance') && r.request().method() === 'PUT');
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Enter');
    expect((await saved).status()).toBe(200);
    await expect(page.getByText('Resetat. Nerva arată ca la început.')).toBeFocused();
    const after = await drawn(page);
    expect(after).toMatchObject(shipped);
    expect(after.ground).not.toBe(before.ground);
    expect(after.face).not.toBe(before.face);

    const fresh = await browser.newContext({baseURL, extraHTTPHeaders: headers});
    try {
      const second = await fresh.newPage();
      await second.goto(prefix + '/v2/chat?demo=1');
      await expect(second.locator('.hud-root')).toBeVisible();
      expect(await drawn(second)).toEqual(after);
    } finally {
      await fresh.close();
      await request.put(prefix + '/api/preferences/appearance', {data: {lang: 'en'}});
    }
  });
}
