import { expect, Page } from '@playwright/test';
import { test } from './mock-api.fixture';
import { writeDogJpegFixture } from './helpers';

const accepted = (id: string) => ({ upload_id: id, validation: {
  allowed: true, dog_count: 1, human_count: 0, face_visible: true, quality_score: 90, reasons: []
} });
const job = (status = 'rendering', images: any[] = []) => ({ preview_set_id: 'ps_first', status,
  expected_image_count: 3, images });
const image = { id: 'pi_first', style_key: 'renaissance_noble', slot_index: 0, selected: false,
  render_status: 'ready', image_url: '/assets/style-previews/regal-court.jpg' };
const create = (page: Page) => page.locator('.render-button');

declare global {
  interface Window { funnelEvents: string[] }
}

async function observeEvents(page: Page) {
  await page.addInitScript(() => {
    window.funnelEvents = [];
    window.addEventListener('portrait:funnel', event => {
      window.funnelEvents.push((event as CustomEvent<string>).detail);
    });
  });
}

const displayCount = (page: Page) => page.evaluate(() =>
  window.funnelEvents.filter(name => name === 'preview_displayed').length);

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}

for (const size of [{ width: 360, height: 640 }, { width: 390, height: 844 },
  { width: 1366, height: 768 }, { width: 1920, height: 1080 }, { width: 320, height: 640 }]) {
  test(`studio hero and three preview steps at ${size.width}`, { tag: '@fixed-viewport' }, async ({ page }, info) => {
    await page.setViewportSize(size);
    await page.goto('/');
    const hero = page.locator('.studio-hero');
    await expect(hero.getByRole('heading', { name: 'Turn your dog into wall art.' })).toBeInViewport({ ratio: 1 });
    await expect(hero.locator('.lead')).toHaveText('Upload one photo, preview portrait options, then download or print your favorite.');
    await expect(page.locator('.studio-hero + .studio-flow h2')).toHaveText([
      'Upload one dog photo', 'Choose the look', 'Make previews'
    ]);
    if (size.width >= 1024) {
      const copy = (await hero.locator('.studio-copy').boundingBox())!;
      const picture = (await hero.locator('.hero-picture').boundingBox())!;
      const rightMargin = size.width - picture.x - picture.width;
      expect(Math.abs(copy.x - rightMargin)).toBeLessThan(2);
    }
    await expect(page.locator('input[type=file]')).toHaveCount(1);
    await expect(create(page)).toBeDisabled();
    await expect(page.getByRole('radiogroup', { name: 'Portrait style' })).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await page.screenshot({ path: info.outputPath('landing.png') });
    const upload = page.getByRole('button', { name: 'Choose dog photo', exact: true });
    await upload.evaluate(button => button.scrollIntoView({ block: 'center' }));
    await expect(upload).toBeInViewport({ ratio: 1 });
    await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
    await expect(create(page)).toBeEnabled();
    await expect(page.locator('.upload-preview')).toBeVisible();
    await expect(hero).toBeVisible();
    await expect(page.locator('.render-summary-line')).toContainText('Renaissance Noble');
    await expect(page.locator('.render-summary-line')).toContainText('dog-upload.jpg');
    await page.screenshot({ path: info.outputPath('accepted.png') });
    await expectNoHorizontalOverflow(page);
    await page.getByRole('radio', { name: 'Choose Rococo Gold style' }).click();
    await expect(page.locator('.render-summary-line')).toContainText('Rococo Gold');
    await create(page).evaluate(button => button.scrollIntoView({ block: 'center' }));
    await expect(create(page)).toBeInViewport({ ratio: 1 });
  });
}

test('picker cancellation preserves selection, stale validation cannot overwrite replacement, same file retries', async ({ page }) => {
  let finishA!: () => Promise<void>;
  let uploads = 0;
  await page.route('**/api/uploads/dog-photo', route => {
    if (++uploads === 1) return new Promise<void>(resolve => {
      finishA = async () => { await route.fulfill({ json: accepted('upl_A') }); resolve(); };
    });
    return route.fulfill({ json: accepted('upl_B') });
  });
  await observeEvents(page);
  await page.route('**/api/previews', route => route.fulfill({ json: job('ready', [image]) }));
  await page.goto('/');
  const input = page.locator('input[type=file]');
  const file = writeDogJpegFixture();
  await input.setInputFiles(file);
  await expect(page.getByRole('status').filter({ hasText: 'Checking your photo' })).toBeVisible();
  await expect.poll(() => uploads).toBe(1);
  await input.setInputFiles(file);
  await expect(create(page)).toBeEnabled();
  await finishA();
  await input.setInputFiles([]);
  await expect(create(page)).toBeEnabled();
  const request = page.waitForRequest('**/api/previews');
  await create(page).click();
  expect((await request).postDataJSON().upload_id).toBe('upl_B');
  await expect.poll(() => page.evaluate(() => window.funnelEvents.filter(name => name.startsWith('photo_'))))
    .toEqual(['photo_selected', 'photo_selected', 'photo_accepted']);
});

test('lost submission response, double tap, reload, polling failure and result delivery recover one job', async ({ page }, info) => {
  let posts = 0;
  let ready = false;
  let pollFails = true;
  let delivered = false;
  await page.route('**/api/previews', route => { posts++; return route.abort('failed'); });
  await page.route('**/api/previews/requests/*', route => route.fulfill({ json: job() }));
  await page.route('**/api/previews/ps_first', route => {
    if (pollFails) return route.fulfill({ status: 503, json: {} });
    return route.fulfill({ json: ready ? job('ready', [{ ...image, image_url: '/result.jpg' }]) : job() });
  });
  await page.route('**/result.jpg', route => delivered ? route.fulfill({ path: writeDogJpegFixture(), contentType: 'image/jpeg' }) : route.abort());
  await observeEvents(page);
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await expect(create(page)).toBeEnabled();
  await create(page).evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
  await expect(page.locator('.generation-state')).toContainText('Creating your preview');
  await expect(page.getByRole('button', { name: 'Change photo', exact: true })).toBeDisabled();
  await expect(page.locator('.generation-state')).toContainText('connection was interrupted');
  await page.screenshot({ path: info.outputPath('progress.png') });
  expect(posts).toBe(1);
  expect(await page.evaluate(() => sessionStorage.getItem('gdp.pendingPreview'))).not.toContain('dog-upload.jpg');
  await page.reload();
  await expect(page.locator('.generation-state')).toBeVisible();
  await expect(page.locator('.render-summary-line')).toContainText('Photo ready');
  await expect(page.locator('.render-summary-line')).not.toContainText('No photo yet');
  expect(posts).toBe(1);
  await expect(page.getByRole('button', { name: 'Check preview status', exact: true })).toBeVisible();
  pollFails = false;
  ready = true;
  await page.getByRole('button', { name: 'Check preview status', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Reload preview', exact: true })).toBeVisible();
  expect(posts).toBe(1);
  delivered = true;
  await page.getByRole('button', { name: 'Reload preview', exact: true }).click();
  await expect(page.locator('.selected-preview-frame img')).toBeVisible();
  await page.locator('.selected-preview-frame').scrollIntoViewIfNeeded();
  await expect.poll(() => displayCount(page)).toBe(1);
  await page.screenshot({ path: info.outputPath('complete.png') });
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  expect(posts).toBe(1);
  expect(await displayCount(page)).toBe(1);
});

test('unknown submission is resent only deliberately with the same key', async ({ page }) => {
  const requests: any[] = [];
  await page.route('**/api/previews', route => { requests.push(route.request().postDataJSON());
    return requests.length === 1 ? route.abort() : route.fulfill({ json: job('ready', [image]) }); });
  await page.route('**/api/previews/requests/*', route => route.fulfill({ status: 404, json: {} }));
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await create(page).click();
  const retry = page.getByRole('button', { name: 'Retry connection', exact: true });
  await expect(retry).toBeVisible();
  expect(requests).toHaveLength(1);

  // A fresh visit has no saved scroll position. The carousel can arrive after the status check.
  await page.route('**/api/styles', async route => {
    await retry.waitFor();
    await route.fallback();
  }, { times: 1 });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Renaissance Noble' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Check preview status', exact: true })).toBeInViewport({ ratio: 1 });
  await expect(retry).toBeInViewport({ ratio: 1 });
  await expect(create(page)).toBeDisabled();
  expect(requests).toHaveLength(1);
  await retry.click();
  await expect(page.locator('.selected-preview-frame img')).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[0]).toEqual(requests[1]);
});

test('confirmed failure preserves choices and explicit retry creates a new logical request', async ({ page }) => {
  const ids: string[] = [];
  await page.route('**/api/previews', route => {
    ids.push(route.request().postDataJSON().request_id);
    return route.fulfill({ json: job('failed') });
  });
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await create(page).click();
  await expect(page.locator('.generation-state')).toContainText('Your photo is still here');
  await expect(page.locator('.upload-preview')).toBeVisible();
  await page.getByRole('button', { name: 'Try again', exact: true }).click();
  await expect.poll(() => ids.length).toBe(2);
  expect(ids[0]).not.toBe(ids[1]);
});

test('keyboard controls and enlarged text remain reachable without horizontal overflow', { tag: '@fixed-viewport' }, async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto('/');
  await page.evaluate(() => { document.documentElement.style.fontSize = '200%'; });
  const action = page.getByRole('button', { name: 'Choose dog photo', exact: true });
  await action.focus();
  const picker = page.waitForEvent('filechooser');
  await page.keyboard.press('Enter');
  await (await picker).setFiles(writeDogJpegFixture());
  await expect(create(page)).toBeEnabled();
  await create(page).focus();
  await expect(create(page)).toBeFocused();
  await expectNoHorizontalOverflow(page);
});

test('loaded offscreen and hidden-document images do not count as displayed', { tag: '@fixed-viewport' }, async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 640 });
  await page.route('**/api/previews', route => route.fulfill({ json: job('ready', [image]) }));
  await observeEvents(page);
  await page.goto('/');
  // Keep the image offscreen until the controlled visibility transitions below.
  await page.evaluate(() => { Element.prototype.scrollIntoView = () => {}; });
  await page.addStyleTag({ content: '.selected-preview-frame { margin-top: 110vh; }' });
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await expect(create(page)).toBeEnabled();
  await create(page).evaluate((button: HTMLButtonElement) => button.click());
  await page.evaluate(() => window.scrollTo(0, 0));
  const portrait = page.locator('.selected-preview-frame img');
  await expect.poll(() => portrait.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
  await expect(portrait).not.toBeInViewport({ ratio: 0.5 });
  const count = () => displayCount(page);
  expect(await count()).toBe(0);
  await page.evaluate(() => Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }));
  await portrait.scrollIntoViewIfNeeded();
  await expect(portrait).toBeInViewport({ ratio: 0.5 });
  expect(await count()).toBe(0);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect.poll(count).toBe(1);
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(await count()).toBe(1);
});
