import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { writeDogJpegFixture } from './helpers';

test('keeps polling after one rejected preview and shows the later successful preview', async ({ page }) => {
  let phase: 'first' | 'rejected' | 'finished' = 'first';
  let polls = 0;
  const previewImage = (slot: number) => ({
    id: `pi_partial_failure_${slot}`, style_key: 'rococo_gold', slot_index: slot,
    image_url: `/assets/style-previews/rococo-gold.png?slot=${slot}`, selected: false, render_status: 'ready'
  });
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
      upload_id: 'upl_partial_failure', validation: {
        allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: []
      }
    } });
    if (path.endsWith('/select')) return route.fulfill({ json: {
      preview_image_id: path.split('/').at(-2), status: 'selected'
    } });
    if (path.startsWith('/api/previews')) {
      const creating = request.method() === 'POST';
      if (!creating) polls++;
      return route.fulfill({ json: {
        preview_set_id: 'ps_partial_failure', presentation: 'neutral', expected_image_count: 3,
        status: phase === 'finished' ? 'failed' : 'rendering',
        failed_slot_indexes: phase === 'first' ? [] : [1],
        error_message: phase === 'first' ? null : 'The artwork did not pass our dog-only quality check. Please try again.',
        images: creating ? [] : phase === 'finished' ? [previewImage(0), previewImage(2)] : [previewImage(0)]
      } });
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected test request' } });
  });

  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview', exact: true }).click();
  const firstChoice = page.getByRole('button', { name: 'Select portrait 1', exact: true });
  await expect(firstChoice).toBeEnabled();
  await firstChoice.click();
  await expect(page.locator('.preview-card.placeholder')).toHaveCount(2);

  phase = 'rejected';
  await expect(page.locator('.partial-status')).toHaveText(
    'Some previews could not be finished. We are still working on the remaining previews.'
  );
  await expect(page.getByRole('heading', { name: 'Finishing the remaining previews...' })).toBeVisible();
  await expect(page.locator('.preview-card.placeholder')).toHaveCount(1);
  await expect(page.getByRole('button', { name: /Get HD Digital/ })).toBeEnabled();
  const pollsAfterFailure = polls;
  await expect.poll(() => polls).toBeGreaterThan(pollsAfterFailure);

  phase = 'finished';
  const thirdChoice = page.getByRole('button', { name: 'Select portrait 3', exact: true });
  await expect(thirdChoice).toBeEnabled();
  await expect(page.locator('.preview-card img')).toHaveCount(2);
  await expect(page.getByRole('button', { name: 'Select portrait 2', exact: true })).toHaveCount(0);
  await expect(page.locator('.preview-card.placeholder')).toHaveCount(0);
  await expect(page.locator('.inline-preview-progress')).toHaveCount(0);
  await expect(page.locator('.partial-status')).toHaveText(
    '2 of 3 previews are ready. You can use the ones shown or render again.'
  );
  await expect(firstChoice).toHaveAttribute('aria-pressed', 'true');
  await thirdChoice.click();
  await expect(thirdChoice).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: /Get HD Digital/ })).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Share free preview', exact: true })).toBeEnabled();
});
