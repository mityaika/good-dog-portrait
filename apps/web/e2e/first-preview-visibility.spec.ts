import { expect, test, Locator, Page } from '@playwright/test';
import { writeDogJpegFixture } from './helpers';

const fixedProfiles = [
  { name: 'desktop', viewport: { width: 1440, height: 1100 }, isMobile: false, hasTouch: false },
  { name: 'laptop', viewport: { width: 1366, height: 768 }, isMobile: false, hasTouch: false },
  { name: 'mobile', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
  { name: 'small-mobile', viewport: { width: 375, height: 667 }, isMobile: true, hasTouch: true }
];

async function expectOnScreen(page: Page, locator: Locator) {
  // toBeVisible alone accepts elements below the fold. Check the whole element,
  // including occlusion by the sticky header, before any action can auto-scroll.
  await expect.poll(() => locator.evaluate(element => {
    const rect = element.getBoundingClientRect();
    const headerBottom = document.querySelector('.topbar')!.getBoundingClientRect().bottom;
    return rect.top >= headerBottom && rect.bottom <= window.innerHeight
      && rect.left >= 0 && rect.right <= window.innerWidth;
  }), { timeout: 5000 }).toBe(true);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

async function setup(page: Page) {
  let images: Record<string, unknown>[] = [];
  let status = 'rendering';
  let renders = 0;
  let polls = 0;
  const selections: string[] = [];
  const image = (slot: number, renderStatus = 'ready') => ({
    id: `pi_visibility_${slot}`, style_key: 'rococo_gold', slot_index: slot,
    image_url: `/assets/style-previews/rococo-gold.png?slot=${slot}`,
    selected: false, render_status: renderStatus
  });
  const response = () => ({ preview_set_id: `ps_visibility_${renders}`, status,
    presentation: 'neutral', expected_image_count: 3, images });
  await page.route('**/*', route => new URL(route.request().url()).origin === new URL(test.info().project.use.baseURL!).origin
    ? route.continue() : route.abort());
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/config/public') return route.fulfill({ json: {
      support_email: 'support@example.com', hd_price_label: '$9.99',
      app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait',
      public_site_url: '', public_api_url: '/api'
    } });
    if (path === '/api/styles') return route.fulfill({ json: [{
      key: 'rococo_gold', name: 'Rococo Gold', description: 'Dog portrait'
    }] });
    if (path === '/api/uploads/dog-photo') return route.fulfill({ json: {
      upload_id: 'upl_visibility', validation: {
        allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: []
      }
    } });
    if (path === '/api/previews' && request.method() === 'POST') {
      renders++;
      images = [];
      status = 'rendering';
      return route.fulfill({ json: response() });
    }
    if (path.endsWith('/select')) {
      const id = path.split('/').at(-2)!;
      selections.push(id);
      return route.fulfill({ json: { preview_image_id: id, status: 'selected' } });
    }
    if (path.startsWith('/api/previews/')) {
      polls++;
      return route.fulfill({ json: response() });
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected test request' } });
  });
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview', exact: true }).click();
  await expect(page.locator('.generation-state')).toBeVisible();
  return {
    selections, polls: () => polls, renders: () => renders,
    show(count: number, complete = false, partial = false) {
      images = Array.from({ length: count }, (_, slot) => image(slot, partial ? 'partial' : 'ready'));
      status = complete ? 'ready' : 'rendering';
    }
  };
}

for (const profile of [null, ...fixedProfiles]) {
  test.describe(profile?.name ?? 'device', { tag: profile ? '@fixed-viewport' : '@device' }, () => {
    if (profile) {
      test.use({
        viewport: profile.viewport, isMobile: profile.isMobile, hasTouch: profile.hasTouch,
        deviceScaleFactor: 1, contextOptions: { reducedMotion: profile.name === 'small-mobile' ? 'reduce' : 'no-preference' }
      });
    }

    test('reveals the first ready portrait and accepts selection before the batch finishes', async ({ page, hasTouch }, testInfo) => {
      const flow = await setup(page);
      flow.show(1);
      const portrait = page.locator('.selected-preview-frame img');
      const choices = page.locator('.preview-card .image-button');
      await expect(choices).toHaveCount(1);
      await expect.poll(() => portrait.evaluate(image => (image as HTMLImageElement).complete
        && (image as HTMLImageElement).naturalWidth > 0)).toBe(true);
      await expectOnScreen(page, portrait);
      await expectOnScreen(page, choices.first());
      await expect(choices.first()).toBeEnabled();
      await expect(page.getByRole('heading', { name: 'First preview is ready. Painting the rest...' })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath('first-ready.png') });

      const rect = (await choices.first().boundingBox())!;
      if (hasTouch) await page.touchscreen.tap(rect.x + rect.width / 2, rect.y + rect.height / 2);
      else await page.mouse.click(rect.x + rect.width / 2, rect.y + rect.height / 2);
      await expect.poll(() => flow.selections).toEqual(['pi_visibility_0']);
      await expect(page.locator('.preview-card.selected')).toHaveCount(1);

      // Neither another poll nor another arriving image should drag the user back.
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
      const polls = flow.polls();
      flow.show(2);
      await expect(choices).toHaveCount(2);
      await expect.poll(() => flow.polls()).toBeGreaterThan(polls);
      expect(await page.evaluate(() => scrollY)).toBe(0);
      await expect(choices.first()).toHaveAttribute('aria-pressed', 'true');

      await choices.nth(1).click();
      await expect.poll(() => flow.selections).toEqual(['pi_visibility_0', 'pi_visibility_1']);
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
      flow.show(3, true);
      await expect(choices).toHaveCount(3);
      await expect(page.locator('.inline-preview-progress')).toHaveCount(0);
      await expect(choices.nth(1)).toHaveAttribute('aria-pressed', 'true');
      expect(await page.evaluate(() => scrollY)).toBe(0);

      // A new render should reveal its own first portrait once again.
      await page.locator('.preview-heading').getByRole('button', { name: 'Create again', exact: true }).click();
      await expect(page.locator('.generation-state')).toBeVisible();
      expect(flow.renders()).toBe(2);
      flow.show(1);
      await expect(choices).toHaveCount(1);
      await expectOnScreen(page, portrait);
      await expectOnScreen(page, choices.first());
    });

    test('keeps a partial image disabled, then reveals it when ready', async ({ page }) => {
      const flow = await setup(page);
      flow.show(1, false, true);
      const choice = page.locator('.preview-card .image-button').first();
      await expect(choice).toBeDisabled();
      await expect(page.getByRole('button', { name: /Get HD Digital/ })).toBeDisabled();
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
      flow.show(1);
      await expect(choice).toBeEnabled();
      await expectOnScreen(page, page.locator('.selected-preview-frame img'));
      await expectOnScreen(page, choice);
      await expect(page.getByRole('button', { name: /Get HD Digital/ })).toBeEnabled();
    });
  });
}
