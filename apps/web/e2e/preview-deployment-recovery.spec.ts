import { expect, Page } from '@playwright/test';
import { test } from './mock-api.fixture';
import { writeDogJpegFixture } from './helpers';

function image(slot: number) {
  return { id: `pi_recovery_${slot}`, slot_index: slot, style_key: 'rococo_gold', selected: false,
    render_status: 'ready', image_url: `/assets/style-previews/rococo-gold.png?slot=${slot}` };
}

async function setup(page: Page) {
  const state = { creates: 0, polls: 0, selections: [] as string[], status: 'rendering',
    images: [] as ReturnType<typeof image>[], failures: [] as (number | 'network' | 'hang')[] };
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/config/public') return route.fulfill({ json: {
      support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait',
      brand_name: 'Good Dog Portrait', public_site_url: '', public_api_url: '/api'
    } });
    if (path === '/api/styles') return route.fulfill({ json: [{
      key: 'rococo_gold', name: 'Rococo Gold', description: 'Dog portrait'
    }] });
    if (path === '/api/uploads/dog-photo') return route.fulfill({ json: {
      upload_id: 'upl_recovery', validation: {
        allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: []
      }
    } });
    if (path.endsWith('/select')) {
      state.selections.push(path.split('/').at(-2)!);
      return route.fulfill({ json: { preview_image_id: state.selections.at(-1), status: 'selected' } });
    }
    if (path.startsWith('/api/previews')) {
      if (request.method() === 'POST') state.creates++;
      else {
        state.polls++;
        const failure = state.failures.shift();
        if (failure === 'network') return route.abort('connectionreset');
        if (failure === 'hang') return;
        if (failure) return route.fulfill({ status: failure, json: { detail: 'Temporarily unavailable' } });
      }
      return route.fulfill({ json: { preview_set_id: 'ps_recovery', status: state.status,
        expected_image_count: 3, presentation: 'neutral', images: state.images,
        error_message: state.status === 'failed' ? 'The artwork did not pass our dog-only quality check.' : null } });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview', exact: true }).click();
  await expect.poll(() => state.creates).toBe(1);
  return state;
}

for (const profile of [
  { name: 'desktop', viewport: { width: 1440, height: 1100 }, isMobile: false, hasTouch: false },
  { name: 'mobile', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }
]) {
  test.describe(profile.name, () => {
    test.use(profile);

    test('automatically recovers server and network failures, then selects the first ready portrait', async ({ page }) => {
      const state = await setup(page);
      state.failures = [503, 'network'];
      await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
      await expect.poll(() => state.polls).toBeGreaterThanOrEqual(2);
      expect(state.creates).toBe(1);
      state.images = [image(0)];
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      const button = page.locator('.preview-card .image-button').first();
      await expect(button).toBeEnabled();
      await expect.poll(() => button.evaluate(element => {
        const rect = element.getBoundingClientRect();
        const header = document.querySelector('.topbar')!.getBoundingClientRect().bottom;
        return rect.top >= header && rect.bottom <= innerHeight && rect.right <= innerWidth;
      })).toBe(true);
      const rect = (await button.boundingBox())!;
      if (profile.hasTouch) await page.touchscreen.tap(rect.x + rect.width / 2, rect.y + rect.height / 2);
      else await page.mouse.click(rect.x + rect.width / 2, rect.y + rect.height / 2);
      await expect.poll(() => state.selections.length).toBe(1);
      expect(state.status).toBe('rendering');
      state.images = [image(0), image(1), image(2)];
      state.status = 'ready';
      await expect(page.locator('.preview-card img')).toHaveCount(3);
      await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toHaveCount(0);
      expect(state.creates).toBe(1);
    });

    test('preserves existing portraits and selection through 504, 429 and 408 polling errors', async ({ page }) => {
      const state = await setup(page);
      state.images = [image(0), image(1)];
      const second = page.locator('.preview-card .image-button').nth(1);
      await expect(second).toBeEnabled();
      await second.click();
      await expect.poll(() => state.selections.at(-1)).toBe('pi_recovery_1');
      for (const failure of [504, 429, 408]) {
        state.failures = [failure];
        await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
        await expect(page.locator('.preview-card img')).toHaveCount(2);
        await expect(second).toHaveAttribute('aria-pressed', 'true');
        await page.evaluate(() => window.dispatchEvent(new Event('online')));
        await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toHaveCount(0);
      }
      state.images.push(image(2));
      state.status = 'ready';
      await expect(page.locator('.preview-card img')).toHaveCount(3);
      await expect(second).toHaveAttribute('aria-pressed', 'true');
      expect(state.creates).toBe(1);
    });

    test('times out a hung polling request and resumes when the page becomes visible', async ({ page }) => {
      const state = await setup(page);
      await page.clock.install();
      state.failures = ['hang'];
      await page.clock.runFor(2_100);
      await expect.poll(() => state.polls).toBe(1);
      await page.clock.fastForward(16_000);
      await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
      state.status = 'ready';
      state.images = [image(0), image(1), image(2)];
      await page.evaluate(() => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await page.clock.runFor(50);
      await expect(page.locator('.preview-card img')).toHaveCount(3);
      expect(state.creates).toBe(1);
    });

    for (const terminal of ['404', 'quality'] as const) {
      test(`keeps ${terminal} failures terminal`, async ({ page }) => {
        const state = await setup(page);
        if (terminal === '404') state.failures = [404];
        else state.status = 'failed';
        if (terminal === '404') {
          await expect(page.getByRole('button', { name: 'Check preview status' })).toBeVisible();
          await expect(page.locator('.render-button')).toBeDisabled();
        } else {
          await expect(page.getByRole('heading', { name: 'Your preview needs another try.' })).toBeVisible();
        }
        const polls = state.polls;
        await page.clock.install();
        await page.evaluate(() => window.dispatchEvent(new Event('online')));
        await page.clock.fastForward(20_000);
        expect(state.polls).toBe(polls);
        expect(state.creates).toBe(1);
      });
    }

    test('keeps the overall wait bounded during a prolonged outage', async ({ page }) => {
      const state = await setup(page);
      state.failures = [503, 503];
      await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
      await page.clock.install();
      await page.clock.fastForward(16 * 60_000);
      await expect(page.getByText('Your preview is still pending. Check its status to continue waiting.')).toBeVisible();
      await expect(page.locator('.render-button')).toBeDisabled();
      const polls = state.polls;
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      await page.clock.fastForward(30_000);
      expect(state.polls).toBe(polls);
      expect(state.creates).toBe(1);
      await page.getByRole('button', { name: 'Check preview status' }).click();
      await page.clock.runFor(50);
      await expect.poll(() => state.polls).toBeGreaterThan(polls);
    });

    test('cancels retries when leaving the studio', async ({ page }) => {
      const state = await setup(page);
      state.failures = [503, 503];
      await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
      await page.getByRole('link', { name: 'Privacy', exact: true }).click();
      // Wait for Angular to unload the studio before advancing its retry clock.
      await expect(page.getByRole('heading', { name: 'Privacy Policy', exact: true })).toBeVisible();
      const polls = state.polls;
      await page.clock.install();
      await page.clock.fastForward(30_000);
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      expect(state.polls).toBe(polls);
    });
  });
}
