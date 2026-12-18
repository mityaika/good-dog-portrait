import { expect, Page } from '@playwright/test';
import { test } from './mock-api.fixture';
import { writeDogJpegFixture } from './helpers';

type WakeLockMode = 'supported' | 'unsupported' | 'denied' | 'deferred';

declare global {
  interface Window {
    wakeLockTest: {
      requests: number;
      releases: number;
      active: number;
      grant: () => void;
      systemRelease: () => Promise<void>;
    };
  }
}

const previewImage = (slot: number) => ({
  id: `pi_wake_${slot}`, style_key: 'rococo_gold', slot_index: slot,
  image_url: '/assets/style-previews/rococo-gold.png', selected: false, render_status: 'ready'
});

async function setup(page: Page, mode: WakeLockMode = 'supported') {
  await page.addInitScript((mode: WakeLockMode) => {
    const state = window.wakeLockTest = {
      requests: 0, releases: 0, active: 0,
      grant: () => {}, systemRelease: async () => {}
    };
    const grant = () => {
      const lock = Object.assign(new EventTarget(), {
        released: false,
        type: 'screen',
        async release() {
          if (!this.released) {
            this.released = true;
            state.active--;
            state.releases++;
            lock.dispatchEvent(new Event('release'));
          }
        }
      });
      state.active++;
      state.systemRelease = () => lock.release();
      return lock;
    };
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: mode === 'unsupported' ? undefined : {
        request: async (type: string) => {
          if (type !== 'screen') throw new Error('Expected a screen wake lock');
          state.requests++;
          if (mode === 'denied') throw new DOMException('Power saving', 'NotAllowedError');
          if (mode === 'deferred') {
            return new Promise(resolve => { state.grant = () => resolve(grant()); });
          }
          return grant();
        }
      }
    });
  }, mode);

  const response = {
    status: 'rendering', images: [] as ReturnType<typeof previewImage>[], pollError: false
  };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/config/public') return route.fulfill({ json: {
      support_email: 'support@example.com', hd_price_label: '$9.99',
      app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait',
      public_site_url: '', public_api_url: '/api'
    } });
    if (path === '/api/styles') return route.fulfill({ json: [{
      key: 'rococo_gold', name: 'Rococo Gold', description: 'Dog portrait'
    }] });
    if (path === '/api/uploads/dog-photo') return route.fulfill({ json: {
      upload_id: 'upl_wake', validation: {
        allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: []
      }
    } });
    if (path.startsWith('/api/previews')) {
      if (response.pollError) return route.fulfill({ status: 500, json: { detail: 'Preview failed' } });
      return route.fulfill({ json: {
        preview_set_id: 'ps_wake', presentation: 'neutral', expected_image_count: 3,
        status: response.status, images: response.images, error_message: 'Preview failed'
      } });
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected test request' } });
  });
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await expect(page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview', exact: true })).toBeEnabled();
  expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(0);
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview', exact: true }).click();
  return response;
}

async function expectActive(page: Page, count: number) {
  await expect.poll(() => page.evaluate(() => window.wakeLockTest.active)).toBe(count);
}

async function setVisibility(page: Page, visibility: DocumentVisibilityState) {
  await page.evaluate(visibility => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: visibility });
    document.dispatchEvent(new Event('visibilitychange'));
  }, visibility);
}

test('keeps the screen awake through partial results and releases it when all previews finish', async ({ page }) => {
  const response = await setup(page);
  await expectActive(page, 1);
  response.images = [previewImage(0)];
  await expect(page.locator('.preview-card img')).toHaveCount(1);
  await expectActive(page, 1);
  expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(1);

  response.images = [previewImage(0), previewImage(1), previewImage(2)];
  response.status = 'ready';
  await expect(page.locator('.preview-card img')).toHaveCount(3);
  await expectActive(page, 0);
  expect(await page.evaluate(() => window.wakeLockTest.releases)).toBe(1);
  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(1);
});

for (const outcome of ['failed', 'partial'] as const) {
  test(`releases the wake lock on ${outcome} failure`, async ({ page }) => {
    const response = await setup(page);
    await expectActive(page, 1);
    response.status = 'failed';
    response.images = outcome === 'partial' ? [previewImage(0)] : [];
    await expectActive(page, 0);
    expect(await page.evaluate(() => window.wakeLockTest.releases)).toBe(1);
  });
}

test('keeps the wake lock during a temporary polling failure and releases after recovery', async ({ page }) => {
  const response = await setup(page);
  response.pollError = true;
  await expect(page.getByText("The connection was interrupted. We're checking your preview's status.")).toBeVisible();
  await expectActive(page, 1);
  response.pollError = false;
  response.status = 'ready';
  response.images = [previewImage(0), previewImage(1), previewImage(2)];
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.preview-card img')).toHaveCount(3);
  await expectActive(page, 0);
});

test('releases while hidden, reacquires on return, and releases when leaving the studio', async ({ page }) => {
  await setup(page);
  await expectActive(page, 1);
  // Model the browser releasing the lock as it backgrounds the page.
  await page.evaluate(() => window.wakeLockTest.systemRelease());
  await setVisibility(page, 'hidden');
  await expectActive(page, 0);
  await setVisibility(page, 'visible');
  await expectActive(page, 1);
  expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(2);
  await page.getByRole('link', { name: 'Privacy', exact: true }).click();
  await expect(page).toHaveURL(/\/privacy$/);
  await expectActive(page, 0);
  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(2);
});

for (const mode of ['unsupported', 'denied'] as const) {
  test(`finishes previews when wake locks are ${mode}`, async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    const response = await setup(page, mode);
    response.images = [previewImage(0), previewImage(1), previewImage(2)];
    response.status = 'ready';
    await expect(page.locator('.preview-card img')).toHaveCount(3);
    await expectActive(page, 0);
    expect(errors).toEqual([]);
    expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(mode === 'denied' ? 1 : 0);
  });
}

for (const ending of ['finished', 'left'] as const) {
  test(`releases a late wake lock grant after generation ${ending}`, async ({ page }) => {
    const response = await setup(page, 'deferred');
    await expect.poll(() => page.evaluate(() => window.wakeLockTest.requests)).toBe(1);
    // Visibility events during the pending request must not create duplicate locks.
    await setVisibility(page, 'hidden');
    await setVisibility(page, 'visible');
    expect(await page.evaluate(() => window.wakeLockTest.requests)).toBe(1);
    if (ending === 'left') {
      await page.getByRole('link', { name: 'Privacy', exact: true }).click();
      await expect(page).toHaveURL(/\/privacy$/);
    } else {
      response.images = [previewImage(0), previewImage(1), previewImage(2)];
      response.status = 'ready';
      await expect(page.locator('.preview-card img')).toHaveCount(3);
    }
    await page.evaluate(() => window.wakeLockTest.grant());
    await expect.poll(() => page.evaluate(() => window.wakeLockTest.releases)).toBe(1);
    await expectActive(page, 0);
  });
}
