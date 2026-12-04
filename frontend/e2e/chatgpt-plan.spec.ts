import { expect, test } from '@playwright/test';

test.beforeEach(({}, testInfo) => {
  test.skip(testInfo.project.name !== 'chatgpt-plan', 'requires the isolated signed-provider hub');
});

test('owner connects, chooses a visible ChatGPT model, reloads and disconnects in the packaged HUD', async ({ page, context, request, baseURL }) => {
  const origin = baseURL!;
  const callback = `${origin}/api/oauth/chatgpt/callback`;
  let authorizationRequests = 0;
  await context.addInitScript(() => localStorage.setItem('hud.admin_token', 'synthetic-plan-owner'));
  await context.route('https://auth.openai.com/api/accounts/authorize**', async route => {
    authorizationRequests++;
    const authorize = new URL(route.request().url());
    expect(authorize.origin + authorize.pathname).toBe('https://auth.openai.com/api/accounts/authorize');
    expect(authorize.searchParams.get('redirect_uri')).toBe(callback);
    expect(authorize.searchParams.get('code_challenge_method')).toBe('S256');
    const state = authorize.searchParams.get('state');
    expect(state).toBeTruthy();
    const returned = new URL(callback);
    returned.searchParams.set('state', state!);
    returned.searchParams.set('code', 'signed-synthetic-owner-code');
    returned.searchParams.set('client_id', 'oaiapp_synthetic');
    await route.fulfill({ status: 302, headers: { Location: returned.toString() }, body: '' });
  });

  await page.goto(`${origin}/v2/console/integrations`);
  const card = page.getByRole('listitem', { name: 'ChatGPT plan account connection' });
  await expect(card).toBeVisible();
  await expect(card.getByText('not connected', { exact: true })).toBeVisible();
  await expect(card.getByLabel(/API key/)).toHaveCount(0);
  await card.getByRole('button', { name: 'Continue with ChatGPT' }).click();
  const link = card.getByRole('link', { name: 'Open ChatGPT sign-in' });
  await expect(link).toHaveAttribute('target', '_blank');
  await expect(link).toHaveAttribute('rel', /noopener noreferrer/);
  await expect(link).toHaveAttribute('href', /^https:\/\/auth\.openai\.com\/api\/accounts\/authorize\?/);

  const [returnTab] = await Promise.all([page.waitForEvent('popup'), link.click()]);
  await expect(returnTab).toHaveURL(`${origin}/v2/console/integrations`);
  const returnCard = returnTab.getByRole('listitem', { name: 'ChatGPT plan account connection' });
  await expect(returnCard.getByText('connected', { exact: true })).toBeVisible();
  expect(authorizationRequests).toBe(1);
  const providerCalls = (await (await request.get(`${origin}/_test/state`)).json()).provider_calls;
  await returnTab.reload();
  await expect(returnTab).toHaveURL(`${origin}/v2/console/integrations`);
  await expect(returnCard.getByText('connected', { exact: true })).toBeVisible();
  await expect(returnTab.getByText(/This sign-in link has already been used/)).toHaveCount(0);
  expect(authorizationRequests).toBe(1);
  expect((await (await request.get(`${origin}/_test/state`)).json()).provider_calls).toEqual(providerCalls);

  await card.getByRole('button', { name: 'Refresh connection' }).click();
  await expect(card.getByText('connected', { exact: true })).toBeVisible();
  expect((await (await request.get(`${origin}/_test/state`)).json()).provider_calls).toEqual(providerCalls);
  await card.getByRole('button', { name: 'Show available models' }).click();
  const models = card.getByRole('list', { name: 'available models' });
  await expect(models.getByRole('listitem').locator('span')).toHaveText(['Second (second)', 'First (first)']);
  await models.getByRole('listitem').filter({ hasText: 'First (first)' }).getByRole('button').click();
  const choice = card.getByRole('dialog', { name: 'Use ChatGPT plan for chat' });
  await expect(choice.getByText('Model: first', { exact: true })).toBeVisible();
  const [selection] = await Promise.all([
    page.waitForResponse(response => response.url().endsWith('/api/admin/chatgpt-plan/select')),
    choice.getByRole('button', { name: 'Confirm chat model' }).click(),
  ]);
  expect(selection.status()).toBe(200);
  await expect(card.getByText('Selected for chat: first', { exact: true })).toBeVisible();
  await page.reload();
  await expect(card.getByText('Selected for chat: first', { exact: true })).toBeVisible();

  await card.getByRole('button', { name: 'Disconnect' }).click();
  await expect(card.getByText('not connected', { exact: true })).toBeVisible();
  await expect(card.getByRole('status')).toContainText('removed from this hub locally');
  await expect(models).toHaveCount(0);
  const state = await (await request.get(`${origin}/_test/state`)).json();
  expect(state.provider_calls).toEqual([
    ['POST', 'auth.openai.com', '/api/accounts/oauth/token'],
    ['GET', 'auth.openai.com', '/.well-known/jwks.json'],
    ['GET', 'api.openai.com', '/v1/models'],
    ['GET', 'api.openai.com', '/v1/models'],
  ]);
  expect(state.generation_requests).toEqual([]);
});
