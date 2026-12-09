import { expect, test } from '@playwright/test';

test('Sessions reviews a private Hermes selection locally and drops it on reload', async ({page, baseURL}) => {
  const marker = 'private-review-only';
  const leaks: string[] = [];
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if ([url.href, request.postData(), JSON.stringify(request.headers())].some(value => value?.includes(marker))) {
      leaks.push(request.method());
    }
    if (url.origin === new URL(baseURL!).origin && url.pathname.startsWith('/v2/')) return route.continue();
    return route.fulfill({json: url.pathname === '/sessions/page' ? {sessions: [], next_cursor: null} : {}});
  });
  await page.setViewportSize({width: 390, height: 900});
  await page.goto('/v2/console/sessions');
  const open = page.getByRole('button', {name:'Move chats from Hermes'});
  await open.click();
  const report = {mode:'review', scope:'page', page:1, total_pages:1, total_sessions:1, shown:1,
    review_sha256:'a'.repeat(64), projects:[{id:'board-trial', title:marker, review_sha256:'b'.repeat(64)}],
    sessions:[{id:'sample', title:marker, status:'selectable', conflict:null, existing_project_id:'board-trial',
      text_turns:201, parts:3, imported_parts:1, omitted_rows:1, rows_with_tool_metadata_removed:0, redacted_turns:0}]};
  await page.getByLabel('Local review file').setInputFiles({
    name:'review.json', mimeType:'application/json', buffer:Buffer.from(JSON.stringify(report)),
  });
  await expect(page.getByRole('checkbox', {name:new RegExp(marker)})).toHaveCount(0);
  await page.getByLabel('Workshop project', {exact:true}).selectOption('board-trial');
  await expect(page.getByRole('checkbox', {name:new RegExp(marker)})).toHaveAccessibleName(/3 parts · 1 imported · 2 remaining/);
  await page.getByRole('checkbox', {name:new RegExp(marker)}).check();
  const command = page.getByLabel('Next command');
  await expect(command).toHaveValue(/apply .*--session=sample --project=board-trial --confirm b{64}$/);
  expect(await command.evaluate(el => el.getBoundingClientRect().right <= innerWidth)).toBe(true);
  const repair = {mode:'repair_review', external_id:marker, missing_project_id:'gone',
    session_ids:['session_' + '1'.repeat(32)], continuation_ids:['session_' + '2'.repeat(32)],
    review_sha256:'c'.repeat(64), projects:report.projects};
  await page.getByLabel('Local review file').setInputFiles({
    name:'repair.json', mimeType:'application/json', buffer:Buffer.from(JSON.stringify(repair)),
  });
  const placement = page.getByLabel('Repair placement');
  await expect(placement).toHaveValue('');
  await expect(command).toHaveCount(0);
  await placement.selectOption('board-trial');
  await expect(command).toHaveValue(/repair-project .*--session=private-review-only --project=board-trial --confirm b{64}$/);
  await placement.selectOption({label:'Keep outside projects'});
  await expect(command).toHaveValue(/--detach --confirm c{64}$/);
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(marker);
  await page.reload();
  await open.click();
  await expect(command).toHaveCount(0);
  await expect(page.getByText(new RegExp(marker))).toHaveCount(0);
  expect(leaks).toEqual([]);
});
