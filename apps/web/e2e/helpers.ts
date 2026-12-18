import { APIRequestContext, BrowserContext, expect, Locator, Page, test } from '@playwright/test';
import { copyFileSync } from 'node:fs';
import { join } from 'node:path';

const DEFAULT_E2E_BASE_URL = 'http://127.0.0.1:4210';

export function localOrigin(): string {
  return new URL(process.env['E2E_BASE_URL'] ?? DEFAULT_E2E_BASE_URL).origin;
}

export function localUrl(path: string): string {
  return new URL(path, localOrigin()).toString();
}

function requireLoopback(url: URL): void {
  if (!['http:', 'https:'].includes(url.protocol) || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)) {
    throw new Error('This browser test requires a local application and local storage.');
  }
}

export async function blockExternalRequests(context: BrowserContext): Promise<void> {
  const origin = localOrigin();
  requireLoopback(new URL(origin));
  await context.route(url => url.origin !== origin, route => route.abort());
}

// Also mark visits to a real backend so they stay out of customer metrics.
export async function restrictToLocalApp({ context }: { context: BrowserContext }): Promise<void> {
  await blockExternalRequests(context);
  await context.addCookies([{ name: 'gdp_test_browser', value: '1', url: localOrigin() }]);
}

export function stylePreviewPath(fileName: string): string {
  return join(__dirname, '..', 'src/assets/style-previews', fileName);
}

export function writeDogJpegFixture(): string {
  const filePath = test.info().outputPath('dog-upload.jpg');
  copyFileSync(stylePreviewPath('regal-court.jpg'), filePath);
  return filePath;
}

export function uniqueEmail(prefix = 'checkout'): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2)}@example.com`;
}

export async function expectImagesLoaded(images: Locator, count: number, timeout = 180_000): Promise<void> {
  await expect(images).toHaveCount(count, { timeout });
  for (let index = 0; index < count; index += 1) {
    await expect(images.nth(index)).toBeVisible();
    await expect
      .poll(
        () =>
          images.nth(index).evaluate((image) => {
            const element = image as HTMLImageElement;
            return element.complete && element.naturalWidth > 0 && element.naturalHeight > 0;
          }),
        { timeout: 60_000 }
      )
      .toBe(true);
  }
}

export async function expectUrlReturnsImage(request: APIRequestContext, url: string): Promise<void> {
  // APIRequestContext bypasses browser routes. Do not follow a redirect out of the local stack.
  requireLoopback(new URL(url, localOrigin()));
  const response = await request.get(url, { maxRedirects: 0 });
  expect(response.status()).toBe(200);
  expect(response.headers()['content-type']).toMatch(/^image\//);
  expect((await response.body()).length).toBeGreaterThan(1000);
}

export async function uploadDogPhoto(page: Page, filePath = writeDogJpegFixture()) {
  const uploadResponse = page.waitForResponse(
    (response) => response.url().includes('/api/uploads/dog-photo') && response.request().method() === 'POST',
    { timeout: 90_000 }
  );
  await page.locator('input[type="file"]').setInputFiles(filePath);
  const response = await uploadResponse;
  expect(response.status()).toBe(200);
  return response;
}

export async function fakeCheckoutOrder(page: Page): Promise<string> {
  await expect(page.getByRole('heading', { name: 'Fake Stripe Checkout' })).toBeVisible({ timeout: 45_000 });
  const orderId = (await page.locator('main code').first().innerText()).trim();
  expect(orderId).toMatch(/^ord_[\w-]+$/);
  expect(new URL(page.url()).pathname).toBe(`/api/checkout/dev/${orderId}`);
  return orderId;
}

export async function verifyHdDownload(page: Page, orderId: string): Promise<void> {
  // Local signed files open inline, so verify the navigation and the decoded JPEG.
  const download = page.getByRole('link', { name: 'Download HD portrait' });
  const [response] = await Promise.all([
    page.waitForResponse(res => res.request().isNavigationRequest() &&
      new URL(res.url()).pathname.startsWith(`/api/files/finals/${orderId}/`)),
    download.click()
  ]);
  expect(response.status()).toBe(200);
  expect(response.headers()['content-type']).toMatch(/^image\/jpeg/);
  expect((await response.body()).length).toBeGreaterThan(1000);
  await expect(page.locator('img')).toHaveJSProperty('naturalWidth', 1024);
  await expect(page.locator('img')).toHaveJSProperty('naturalHeight', 1536);
}
