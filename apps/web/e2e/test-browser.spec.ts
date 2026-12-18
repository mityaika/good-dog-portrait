import { expect, test } from '@playwright/test';

test('nginx prevents caching and transformation for test traffic', async ({ request }) => {
  test.skip(process.env['E2E_NGINX'] !== '1', 'Requires the local nginx container.');
  for (const path of ['/test-browser', '/test-browser?source=bookmark']) {
    const response = await request.get(path);
    expect(response.status()).toBe(200);
    expect(response.headers()['cache-control']).toBe('private, no-store, no-transform');
  }
  for (const path of ['/', '/gallery', '/privacy']) {
    const marked = await request.get(path, { headers: { Cookie: 'gdp_test_browser=1' } });
    expect(marked.headers()['cache-control']).toBe('private, no-store, no-transform');
    const normal = await request.get(path);
    expect(normal.headers()['cache-control'] ?? '').not.toContain('no-transform');
  }
});

test('signed-out browser preference survives navigation and analytics stays disabled', async ({ page, context }) => {
  const analyticsRequests: string[] = [];
  page.on('request', request => {
    if (/logrocket|logr-in|cloudflareinsights/.test(request.url())) analyticsRequests.push(request.url());
  });
  // No production data or third-party analytics is sent by this test.
  await context.route('**/*', route => new URL(route.request().url()).origin === new URL(test.info().project.use.baseURL!).origin
    ? route.continue() : route.abort());
  await context.route('**/api/**', route => route.fulfill({ json:
    route.request().url().endsWith('/styles') ? [] : {
      support_email: 'support@example.com', hd_price_label: '$9.99',
      app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait',
      public_site_url: '', public_api_url: '/api'
    }
  }));
  await page.goto('/test-browser');
  await expect(page.getByText('This browser is unmarked. Session recording stays off in this demo.')).toBeVisible();
  expect(analyticsRequests).toEqual([]);
  await page.getByRole('button', { name: 'Exclude this browser', exact: true }).click();
  await expect(page.getByText('This browser is marked for test traffic.', { exact: true })).toBeVisible();
  const marker = (await context.cookies()).find(cookie => cookie.name === 'gdp_test_browser');
  expect(marker?.value).toBe('1');
  expect(marker?.sameSite).toBe('Lax');
  expect(marker!.expires).toBeGreaterThan(Date.now() / 1000 + 300 * 86400);
  await page.goto('/');
  await expect(page.getByRole('status').filter({ hasText: 'Test browser:' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('status').filter({ hasText: 'Test browser:' })).toBeVisible();
  expect(analyticsRequests).toEqual([]);

  const otherTab = await context.newPage();
  await otherTab.goto('/');
  await expect(otherTab.getByText(/Test browser: visits/)).toBeVisible();
  await page.goto('/test-browser');
  await page.getByRole('button', { name: 'Include this browser again' }).click();
  await expect(page.getByText('This browser is unmarked. Session recording stays off in this demo.')).toBeVisible();
  await expect(otherTab.getByText(/Test browser: visits/)).toHaveCount(0);
  // Returning to the studio should never start recording, even after clearing the marker.
  await page.getByRole('link', { name: 'Studio', exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(analyticsRequests).toEqual([]);
  await expect(page.getByText(/Test browser: visits/)).toHaveCount(0);
});
