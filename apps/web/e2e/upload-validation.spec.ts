import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { stylePreviewPath, writeDogJpegFixture } from './helpers';

test.describe('upload validation', () => {
  test('the upload button requests one photo and enables previews after upload', async ({ page, hasTouch }) => {
    await page.goto('/');
    const picker = page.waitForEvent('filechooser');
    const button = page.getByRole('button', { name: 'Choose dog photo', exact: true });
    if (hasTouch) await button.tap();
    else await button.click();
    const chooser = await picker;
    const input = chooser.element();

    // Android can route the whole request to Files if it cannot resolve an extension like .mpo.
    expect((await input.getAttribute('accept'))?.split(',').sort()).toEqual([
      'image/heic', 'image/heif', 'image/jpeg', 'image/mpo', 'image/png', 'image/webp'
    ]);
    expect(await input.getAttribute('capture')).toBeNull();
    expect(chooser.isMultiple()).toBe(false);

    await chooser.setFiles(writeDogJpegFixture());
    await expect(page.getByRole('img', { name: 'Selected dog photo preview' })).toBeVisible();
    await expect(page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' })).toBeEnabled();
  });

  for (const scenario of [
    { name: 'connection failure', status: 0,
      message: 'Your photo could not finish uploading. Check your connection, then choose the photo again to retry.' },
    { name: 'proxy file-size rejection', status: 413,
      message: 'This photo file is too large to upload. Choose a smaller JPG, PNG, or WEBP file and try again.' },
    { name: 'temporary server failure', status: 503,
      message: 'We could not check your photo right now. Please wait a moment, then choose the photo again to retry.' },
    { name: 'empty validation reasons', status: 422,
      message: 'We could not upload this photo. Choose a JPG, PNG, or WEBP photo and try again.' },
    { name: 'phone photo exceeds pixel limit', status: 422,
      reasons: ['This photo is too large to process at full detail. Choose a photo up to 50 megapixels.'],
      message: 'This photo is too large to process at full detail. Choose a photo up to 50 megapixels.' }
  ]) {
    test(`${scenario.name} shows recovery instructions and allows the same file to be retried`, async ({ page }) => {
      let attempts = 0;
      let renders = 0;
      await page.route('**/api/previews', route => { renders++; return route.abort(); });
      await page.route('**/api/uploads/dog-photo', async route => {
        attempts++;
        if (attempts === 1) {
          if (scenario.status === 0) return route.abort('failed');
          return route.fulfill({ status: scenario.status, json: {
            detail: { validation: { allowed: false, reasons: scenario.reasons ?? [] } }
          } });
        }
        return route.fulfill({ json: {
          upload_id: 'upl_phone_retry',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 90, face_visible: true, reasons: [] }
        } });
      });
      await page.goto('/');
      const file = writeDogJpegFixture();
      const input = page.locator('input[type="file"]');
      const render = page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' });
      await input.setInputFiles(file);
      await expect(page.locator('.studio-status')).toHaveText(scenario.message);
      await expect(input).toBeEnabled();
      await expect(render).toBeDisabled();
      await input.setInputFiles(file);
      await expect(render).toBeEnabled();
      await expect(page.locator('.studio-status')).toHaveCount(0);
      expect(attempts).toBe(2);
      expect(renders).toBe(0);
    });
  }

  test('keeps the rejected photo and reason while browsing styles until a replacement is accepted', async ({ page }) => {
    let renders = 0;
    await page.route('**/api/previews', route => { renders++; return route.abort(); });
    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          support_email: 'support@example.com',
          hd_price_label: '$9.99',
          app_name: 'Good Dog Portrait',
          brand_name: 'Good Dog Portrait',
          public_site_url: 'http://127.0.0.1:4210',
          public_api_url: 'http://127.0.0.1:4210/api'
        })
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      expect(route.request().method()).toBe('POST');
      await route.fulfill({
        status: 422,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            upload_id: 'upl_rejected_person_e2e',
            validation: {
              allowed: false,
              dog_count: 1,
              human_count: 1,
              quality_score: 66,
              face_visible: true,
              reasons: ['Choose a clear photo of one dog with the face visible. Avoid people covering your dog.']
            }
          }
        })
      });
    }, { times: 1 });

    await page.goto('/');
    const render = page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' });
    await expect(render).toBeDisabled();

    const input = page.locator('input[type="file"]');
    await input.setInputFiles(writeDogJpegFixture());

    const reason = page.getByText('Choose a clear photo of one dog with the face visible. Avoid people covering your dog.');
    await expect(reason).toBeVisible();
    await page.getByRole('button', { name: 'Next style' }).click();
    await expect(page.getByRole('heading', { name: 'Rococo Gold' })).toBeVisible();
    await expect(reason).toBeVisible();
    await page.getByRole('radio', { name: 'Choose Renaissance Noble style' }).click();
    await expect(page.getByRole('heading', { name: 'Renaissance Noble' })).toBeVisible();
    await expect(reason).toBeVisible();
    await expect(page.locator('.dropzone strong')).toContainText('dog-upload.jpg');
    await expect(page.getByRole('img', { name: 'Selected dog photo preview' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Change photo', exact: true })).toBeEnabled();
    await expect(render).toBeDisabled();
    await expect(page.getByRole('radio', { name: /Neutral No gendered clothing cues/ })).toBeDisabled();

    await input.setInputFiles(stylePreviewPath('baroque-red.jpg'));
    await expect(render).toBeEnabled();
    await expect(reason).toHaveCount(0);
    expect(renders).toBe(0);
  });
});
